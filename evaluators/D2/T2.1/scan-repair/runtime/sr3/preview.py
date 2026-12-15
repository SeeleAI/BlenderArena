"""Render only trusted family references before any candidate assessment."""
import json
from pathlib import Path
import subprocess
import sys
from .core import HERE,load,sha,write

release=HERE.parents[1]
for family in ['01','02','03','04','05','07','08']:
    dest=release/'profile_previews'/family;dest.mkdir(parents=True,exist_ok=True)
    reference=Path('/benchmark/harbor/object/tasks')/('object-scan-repair-clean-'+family+'-mid/tests/fixture/package/gt/reference.npz')
    write(dest/'task_profile.json',load(release/'profiles'/(family+'.json')))
    write(dest/'render_jobs.json',{'reference_container':str(reference),'reference_sha256':sha(reference),'items':[]})
    with (dest/'render.log').open('w') as log:
        r=subprocess.run([sys.executable,str(HERE/'container_render.py'),'--batch',str(dest),'--reference-only'],stdout=log,stderr=subprocess.STDOUT,timeout=120)
    if r.returncode:raise RuntimeError('reference_preview_failed:'+family)
    print('REFERENCE_READY',family,flush=True)
