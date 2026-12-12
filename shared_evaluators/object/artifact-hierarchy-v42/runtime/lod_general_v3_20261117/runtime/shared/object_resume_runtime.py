"""Local replay and shared admission for nested environments in the new run."""
import asyncio
import os
from pathlib import Path

from harbor.agents.nop import NopAgent


class ReplaySubmission(NopAgent):
    async def run(self, instruction, environment, context):
        source = Path(os.environ['OBJECT_PRIORITY_REPLAY_DIRECTORY'])
        await environment.exec(command='mkdir -p /app/output', timeout_sec=30)
        await environment.upload_dir(source_dir=source, target_dir='/app/output')
        (self.logs_dir / 'REPLAY.txt').write_text('Original saved submission replayed; solver model calls: 0\n')


def admit_nested_environments(parent_class):
    class AdmittedPriorityDocker(parent_class):
        async def start(self, force_build):
            from harbor.environments.docker.docker import _sanitize_docker_compose_project_name
            self._nested_case_lease = None
            self._nested_prefix = _sanitize_docker_compose_project_name(self.session_id) + '-'
            parent = os.environ.get('OBJECT_PRIORITY_CASE_PREFIX')
            if parent and not self.session_id.startswith(parent):
                while self._nested_case_lease is None:
                    policy = self._host_control.config
                    if policy['max_active_cases'] >= 55:
                        raise ValueError('Shared ceiling must remain below 55')
                    available = int(next(s for s in Path('/proc/meminfo').read_text().splitlines()
                                         if s.startswith('MemAvailable:')).split()[1]) / 1048576
                    if (available < policy['minimum_available_memory_gib']
                            or os.getloadavg()[0] > os.cpu_count() * policy['maximum_load_per_cpu']):
                        await asyncio.sleep(3)
                        continue
                    task = asyncio.create_task(asyncio.to_thread(self._host_control.acquire_case,
                        os.environ['OBJECT_PRIORITY_ROOT'] + ':nested-verifier', self._nested_prefix))
                    try:
                        self._nested_case_lease = await asyncio.shield(task)
                    except asyncio.CancelledError:
                        lease = await task
                        if lease:
                            await asyncio.shield(asyncio.to_thread(self._host_control.release_case, lease))
                        raise
                    if self._nested_case_lease is None:
                        await asyncio.sleep(3)
            try:
                await super().start(force_build=force_build)
            except BaseException:
                await self._release_nested_if_idle()
                raise

        async def _release_nested_if_idle(self):
            from runtime_control import case_snapshot
            if getattr(self, '_nested_case_lease', None):
                containers = await asyncio.to_thread(case_snapshot)
                if not any(r['name'].startswith(self._nested_prefix) for r in containers):
                    await asyncio.shield(asyncio.to_thread(self._host_control.release_case, self._nested_case_lease))
                    self._nested_case_lease = None

        async def stop(self, delete):
            try:
                await super().stop(delete=delete)
            finally:
                await self._release_nested_if_idle()
    return AdmittedPriorityDocker
