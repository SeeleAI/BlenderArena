"""Bind previously admitted Object verifier adapters to the unified allocator."""
import os
from pathlib import Path
import sys
import json
import shlex
ROOT=Path(__file__).resolve().parent
for name in ('chat','external','modeling','shared'):
    sys.path.insert(0,str(ROOT/'runtime'/name))
from object_priority_runtime import AdditionVerifier as OriginalAdditionVerifier
from pending_preflight_verifier import PendingVLMVerifier as OriginalPendingVLMVerifier

def bind():
    os.environ['OBJECT_PRIORITY_ROOT']=str(ROOT)
    os.environ['OBJECT_PRIORITY_RUNTIME']='external'

class AdditionVerifier(OriginalAdditionVerifier):
    async def verify(self):
        bind()
        return await super().verify()

class PendingVLMVerifier(OriginalPendingVLMVerifier):
    async def verify(self):
        bind()
        # The unified public boundary permits only output -> /app/output.
        # Preserve the six original result/LOD*.blend contracts using a real
        # result directory and a separately declared, complete artifact. Harbor
        # transfers it into this independent verifier at its original path.
        # Move it into the author's original candidate root before the frozen
        # public-input validation and evaluator run. Public and evaluator bytes
        # are unchanged; conflicting duplicate submissions remain an error.
        manifest = json.loads(Path(os.environ['HARBOR_FORMAL_MANIFEST']).read_text())
        entry = next(e for e in manifest['cases'] if e['path'] == str(self.task.paths.task_dir))
        if entry['question_id'].startswith('GEO-LOD-'):
            source = entry['workdir'] + '/result'
            code = '''import hashlib,json,shutil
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
        raise ValueError('Conflicting output/result and workspace result submissions')
    shutil.copy2(path,output)
    files.append({'path':relative.as_posix(),'sha256':digest,'bytes':path.stat().st_size})
shutil.rmtree(source)
source.mkdir()
Path('/logs/verifier/WORKSPACE_RESULT_TRANSFER.json').write_text(json.dumps({'passed':True,'source':str(source),'target':str(target),'files':files,'separate_verifier':True},indent=2)+'\\n')
'''.replace('SOURCE', repr(source))
            checked = await self.environment.exec(command='python3 -B -c ' + shlex.quote(code), timeout_sec=90)
            if checked.return_code:
                raise RuntimeError('Complete workspace result artifact could not be transferred')
        return await super().verify()
