"""Bound visual streams while pipelining independent evidence preparation."""
import asyncio
from contextlib import asynccontextmanager
import fcntl
import os
from pathlib import Path
import time

from nc_common import read, write


def live_predecessors(rows):
    count = 0
    for row in rows:
        try:
            parts = Path(f"/proc/{row['pid']}/stat").read_text().split(') ', 1)[1].split()
            count += parts[0] != 'Z' and parts[19] == row['process_start']
        except (OSError, IndexError, ValueError):
            pass
    return count


@asynccontextmanager
async def review_slot(logs):
    binding = read(Path(__file__).with_name('PIPELINE_BINDINGS.json'))
    policy = read(os.environ['HARBOR_HOST_POLICY'])
    directory = Path(policy['state_directory']) / 'object-nc-visual-review'
    directory.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    owned = None
    try:
        while owned is None:
            # Every predecessor is paused. Its live worker reserves one visual
            # stream even during preparation, so this reserve only decreases.
            legacy = live_predecessors(binding['paused_predecessor_workers'])
            available = max(0, binding['max_combined_visual_streams'] - legacy)
            for index in range(available):
                stream = (directory / f'gpt-sol-high-{index}.lock').open('a+')
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    owned = stream
                    break
                except BlockingIOError:
                    stream.close()
            write(logs / 'VISUAL_STREAM_ADMISSION.json', {
                'admitted': owned is not None, 'max_combined_streams': binding['max_combined_visual_streams'],
                'reserved_legacy_streams': legacy, 'new_stream_slots': available,
                'waiting_seconds': time.monotonic() - started,
                'existing_cases_unchanged': True, 'model': os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol'), 'effort': 'high'})
            if owned is None:
                await asyncio.sleep(2)
        yield
    finally:
        if owned is not None:
            fcntl.flock(owned, fcntl.LOCK_UN)
            owned.close()
