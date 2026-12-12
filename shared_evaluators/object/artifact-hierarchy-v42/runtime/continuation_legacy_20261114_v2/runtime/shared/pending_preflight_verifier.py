"""Isolated VLM verifier for the ten pending Object cases.

The solver is a no-op in this preparation run. The visual evaluator receives
only a per-verifier loopback token; the upstream credential stays in the
trusted gateway sidecar.
"""
from __future__ import annotations

from harbor.verifier.verifier import Verifier
from object_priority_runtime import gateway


class PendingVLMVerifier(Verifier):
    async def verify(self):
        async with gateway(self.environment, "vlm", self.trial_paths.verifier_dir) as token:
            self.override_env.update(
                HARBOR_PRIORITY_VLM_ISOLATED="1",
                BLENDERARENA_VLM_API_KEY=token,
                BLENDERARENA_VLM_MODEL="gpt-6.1-sol",
                OPENAI_RESPONSES_ENDPOINT="http://127.0.0.1:8765/v1/responses",
            )
            return await super().verify()
