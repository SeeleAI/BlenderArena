"""Isolated VLM verifier for the ten pending Object cases.

The solver is a no-op in this preparation run. The visual evaluator receives
only a per-verifier loopback token; the upstream credential stays in the
trusted gateway sidecar.
"""
from __future__ import annotations

import json
import os
import shlex

from harbor.verifier.verifier import Verifier
from object_priority_runtime import gateway


class PendingVLMVerifier(Verifier):
    async def verify(self):
        metadata_path = self.task.paths.tests_dir / "harbor_case.json"
        if metadata_path.is_file():
            delivery_paths = json.loads(metadata_path.read_text()).get("delivery_paths", [])
            if delivery_paths:
                command = " || ".join("test -f " + shlex.quote(path) for path in delivery_paths)
                checked = await self.environment.exec(command=command, timeout_sec=30)
                if checked.return_code == 1:
                    return await super().verify()
                if checked.return_code != 0:
                    raise RuntimeError("Could not inspect the transferred deliverables")
        async with gateway(self.environment, "vlm", self.trial_paths.verifier_dir) as token:
            self.override_env.update(
                HARBOR_PRIORITY_VLM_ISOLATED="1",
                BLENDERARENA_VLM_API_KEY=token,
                BLENDERARENA_VLM_MODEL=os.environ.get('HARBOR_VLM_MODEL', 'gpt-6.1-sol'),
                OPENAI_RESPONSES_ENDPOINT="http://127.0.0.1:8765/v1/responses",
            )
            return await super().verify()
