"""Validation only: copy frozen assets to the real requested workspace path."""
import os,shlex
from pathlib import Path
from harbor.agents.nop import NopAgent


class WorkspaceControlAgent(NopAgent):
    async def run(self,instruction,environment,context):
        source=Path(os.environ['OBJECT_PRIORITY_CONTROL_DIRECTORY'])
        workspace=Path(os.environ['OBJECT_PRIORITY_CONTROL_WORKSPACE'])
        for path in sorted(source.rglob('*')):
            if path.is_symlink():raise ValueError('Unexpected control symlink')
            if not path.is_file():continue
            relative=path.relative_to(source)
            target=(workspace/relative if relative.parts[0]=='result' else Path('/app/output')/relative).as_posix()
            await environment.exec(command='mkdir -p '+shlex.quote(str(Path(target).parent)),timeout_sec=30)
            await environment.upload_file(path,target)
