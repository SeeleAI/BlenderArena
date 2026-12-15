"""Start an isolated X server explicitly; avoid xvfb-run PID-1 signal waits."""
import os
from pathlib import Path
import subprocess
import sys
import time

server=subprocess.Popen(['Xvfb',':99','-screen','0','1280x1024x24','-nolisten','tcp','-ac'],stdout=sys.stdout,stderr=sys.stderr)
try:
    for _ in range(80):
        if server.poll() is not None:raise RuntimeError('Xvfb_exited')
        if Path('/tmp/.X11-unix/X99').exists():break
        time.sleep(.125)
    else:raise RuntimeError('Xvfb_start_timeout')
    env=dict(os.environ,DISPLAY=':99',XDG_CACHE_HOME='/tmp/xdg-cache',PYTHONUNBUFFERED='1')
    script=Path(__file__).with_name('render_evidence.py')
    result=subprocess.run(['blender','-b','--threads','2','--factory-startup','--disable-autoexec','--python-exit-code','37','--python',str(script),'--',*sys.argv[1:]],env=env)
    raise SystemExit(result.returncode)
finally:
    server.terminate()
    try:server.wait(timeout=5)
    except subprocess.TimeoutExpired:server.kill();server.wait()
