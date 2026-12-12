"""Bind the unchanged packaged LOD verifier to this sealed runtime root."""
from pathlib import Path
import importlib.util
import os
import time
import sys
ROOT = Path(__file__).resolve().parent
for name in ('chat', 'external', 'modeling', 'shared'):
    sys.path.insert(0, str(ROOT / 'runtime' / name))
spec = importlib.util.spec_from_file_location('lod_general_v3_packaged_adapter', ROOT / 'runtime/shared/lod_general_verifier.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
class GeneralLODVerifier(module.GeneralLODVerifier):
    async def verify(self):
        self.override_env["HARBOR_LOD_REVIEW_DEADLINE_EPOCH"] = str(time.time()+1500)
        os.environ['OBJECT_PRIORITY_ROOT'] = str(ROOT)
        os.environ['OBJECT_PRIORITY_RUNTIME'] = 'external'
        return await super().verify()
