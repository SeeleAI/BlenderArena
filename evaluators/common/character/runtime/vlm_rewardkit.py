#!/usr/bin/env python3
"""Run the PNG-only Rewardkit/Codex auxiliary verifier as a Harbor trial."""
from __future__ import annotations
import argparse, asyncio, hashlib, json, os, shutil, subprocess, sys, time, uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

IMAGE = 'blenderarena-release-evaluator:5.1.2-v1.0'
VIEWS = ('front','back','left','right','top','bottom')

def wj(p,obj):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+'\n')
def sha(p):
    with Path(p).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def _copy_png(src: Path, dst: Path, hashes: dict[str, str]) -> None:
    from PIL import Image
    if src.is_symlink() or src.suffix.lower() != '.png' or not src.is_file():
        raise ValueError(f'unsafe image input: {src}')
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as img:
        if img.width != img.height or not 256 <= img.width <= 2048:
            raise ValueError(f'unexpected image size: {src} ({img.size})')
        clean=Image.new('RGB',img.size)
        clean.paste(img.convert('RGB'))
        clean.save(dst, format='PNG')
    hashes[str(dst.relative_to(dst.parents[1]))] = sha(dst)


def _write_common_task_files(task: Path, image: str, host: str, base_url: str,
                             *, detail: bool, defect_id: str | None) -> None:
    env=task/'environment';tests=task/'tests'
    (env/'Dockerfile').write_text('FROM '+image+'\nCOPY public/ /app/\nWORKDIR /app\n')
    (env/'.dockerignore').write_text('__pycache__/\n*.pyc\n')
    (task/'instruction.md').write_text('This isolated auxiliary evaluation accepts PNGs only; the solver is a no-op.\n')
    if detail:
        rubric='''[judge]
judge = "codex"
model = "gpt-6.1-sol"
reasoning_effort = "high"
timeout = 7199
isolated = false
guard = "flag"

'''
        descriptions = {
            'front': 'front', 'back': 'back', 'left': 'left',
            'right': 'right', 'top': 'top', 'bottom': 'bottom',
        }
        for view in VIEWS:
            rubric += f'''[[criterion]]
name = "{view}"
type = "binary"
description = """Compare the supplied reference and candidate views. Return a structured binary judgment only."""

'''
    else:
        rubric='''[judge]
judge = "codex"
model = "gpt-6.1-sol"
reasoning_effort = "high"
timeout = 7199
isolated = false
guard = "flag"

[[criterion]]
name = "visual_repair_pass"
type = "binary"
description = """Compare the supplied reference and candidate views. Return a structured binary judgment only."""
'''
    (tests/'quality.toml').write_text(rubric)
    (tests/'test.sh').write_text('#!/bin/bash\nset -euo pipefail\nexec /opt/rewardkit/bin/python /opt/vlm/runtime.py\n')
    (tests/'test.sh').chmod(0o755)
    env_lines = ''
    if detail:
        env_lines = ('VLM_DETAIL_MODE = "per_defect_view"\n'
                     f'VLM_DEFECT_ID = {json.dumps(defect_id)}\n')
    config=f'''schema_version = "1.4"
[metadata]
purpose = "isolated_png_only_auxiliary_vlm"
ranking_eligible = false
[agent]
timeout_sec = 30
network_mode = "no-network"
[environment]
cpus = 2
memory_mb = 8192
storage_mb = 8192
build_timeout_sec = 900
network_mode = "no-network"
workdir = "/app"
[verifier]
environment_mode = "separate"
timeout_sec = 14400
network_mode = "allowlist"
allowed_hosts = [{json.dumps(host)}]
[verifier.env]
OPENAI_API_KEY = "${{OPENAI_API_KEY}}"
HARBOR_MODEL_BASE_URL = {json.dumps(base_url)}
HARBOR_RECONNECT_WAIT_LIMIT_SEC = "900"
{env_lines}SSL_CERT_FILE = "/etc/ssl/certs/ca-certificates.crt"
REQUESTS_CA_BUNDLE = "/etc/ssl/certs/ca-certificates.crt"
[verifier.environment]
network_mode = "allowlist"
allowed_hosts = [{json.dumps(host)}]
'''
    (task/'task.toml').write_text(config)
    subprocess.run(['docker','run','--rm','--network','none',
        '-v',str(tests.resolve())+':/tests:ro','-v',str((env/'public').resolve())+':/app:ro',
        '--entrypoint','/opt/rewardkit/bin/python',image,'-c',
        'from rewardkit.runner import discover; r=discover("/tests"); assert len(r)==1;print("rubric schema ok")'],
        check=True,capture_output=True,text=True,timeout=60)


def make_task(bundle: Path, task: Path, base_url: str, *, detail: bool = False,
              defect_id: str | None = None):
    assert not task.exists(),str(task)
    image = IMAGE
    host=urlparse(base_url).hostname
    if not host:raise ValueError('invalid current provider URL')
    env=task/'environment';tests=task/'tests';(env/'public').mkdir(parents=True);tests.mkdir()
    hashes={}
    groups = ('full_reference_views','full_candidate_views','reference_views','candidate_views') if detail else ('reference_views','candidate_views')
    if detail:
        if not defect_id:
            raise ValueError('detail task requires defect_id')
        source_groups = {
            'full_reference_views': bundle/'reference_views',
            'full_candidate_views': bundle/'candidate_views',
            'reference_views': bundle/'defect_views'/defect_id/'reference_views',
            'candidate_views': bundle/'defect_views'/defect_id/'candidate_views',
        }
    else:
        source_groups = {group: bundle/group for group in groups}
    for group in groups:
        for view in VIEWS:
            src=source_groups[group]/(view+'.png')
            dst=env/'public'/group/(view+'.png')
            _copy_png(src,dst,hashes)
    expected_count = 24 if detail else 12
    if len(list((env/'public').rglob('*.png'))) != expected_count:
        raise RuntimeError(f'wrong isolated PNG count: expected {expected_count}')
    _write_common_task_files(task,image,host,base_url,detail=detail,defect_id=defect_id)
    return hashes

