"""Portable workspace-result adapter; judge transport remains in audited runtime."""
import json,shlex
from pending_preflight_verifier import PendingVLMVerifier


class GeneralLODVerifier(PendingVLMVerifier):
    async def verify(self):
        meta=json.loads((self.task.paths.task_dir/'tests/harbor_case.json').read_text())
        if meta['question_id'].startswith('GEO-LOD-'):
            source=meta['public_container_path']+'/result'
            code='''import hashlib,json,shutil
from pathlib import Path
source=Path(SOURCE)
target=Path('/app/output/result')
target.mkdir(parents=True,exist_ok=True)
files=[]
for path in sorted(source.rglob('*')):
    if path.is_symlink():raise ValueError('Unexpected submission symlink')
    if not path.is_file():continue
    relative=path.relative_to(source)
    output=target/relative
    output.parent.mkdir(parents=True,exist_ok=True)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    if output.exists() and hashlib.sha256(output.read_bytes()).hexdigest()!=digest:
        raise ValueError('Conflicting result submissions')
    shutil.copy2(path,output)
    files.append({'path':relative.as_posix(),'sha256':digest,'bytes':path.stat().st_size})
shutil.rmtree(source)
source.mkdir()
Path('/logs/verifier/WORKSPACE_RESULT_TRANSFER.json').write_text(json.dumps({'passed':True,'files':files,'separate_verifier':True},indent=2)+'\\n')
'''.replace('SOURCE',repr(source))
            checked=await self.environment.exec(command='python3 -B -c '+shlex.quote(code),timeout_sec=90)
            if checked.return_code:raise RuntimeError('Workspace result transfer failed')
        return await super().verify()
