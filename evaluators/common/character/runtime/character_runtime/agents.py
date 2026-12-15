"""Pinned genuine CLI adapters with per-trial, separate credential gateways."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import shlex
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from harbor.agents.installed.claude_code import ClaudeCode
from harbor.agents.installed.codex import Codex
from provider_lab.common import load_credentials, write_json


class ComparisonMixin:
    client = None

    async def install(self, environment):
        check = await environment.exec(command="codex --version && claude --version", timeout_sec=30)
        if check.return_code or "codex-cli 0.166.0" not in check.stdout or "2.1.316" not in check.stdout:
            raise RuntimeError("pinned Codex/Claude Code versions differ")
        write_json(self.logs_dir / "CLI_VERSIONS.json", {"stdout": check.stdout, "passed": True})

    async def run(self, instruction, environment, context):
        manifest = json.loads(Path(os.environ["HARBOR_CLI_MANIFEST"]).read_text())
        entry = next((e for e in manifest["cases"] if e["name"] == environment.environment_name), None)
        if entry is None:
            raise ValueError("task missing from frozen comparison selection")
        model = self._resolved_model_name()
        if model not in manifest["models"] or self.client not in manifest["clients"]:
            raise ValueError("CLI/model differs from comparison matrix")
        if self.client == "codex" and self._resolve_auth_json_path() is not None:
            raise ValueError("global authentication is forbidden")
        expected = self.logs_dir / "EXPECTED_PUBLIC.json"
        write_json(expected, entry["public_sha256"])
        await environment.upload_file(expected, "/tmp/cli-expected-public.json")
        check = await environment.exec(command="python3 /opt/cli-public-check.py " +
            shlex.quote("/app/public/" + entry["case_id"]) + " /tmp/cli-expected-public.json", timeout_sec=90)
        write_json(self.logs_dir / "INPUT_VALIDATION.json", {"passed": check.return_code == 0,
            "before_inference": True, "case": entry["case_id"], "public_sha256": entry["public_sha256"]})
        if check.return_code:
            raise RuntimeError("public image hash/isolation validation failed before inference")
        credential = load_credentials(Path(os.environ["HARBOR_CLI_CREDENTIAL_FILE"]))
        if credential["base_url"] != manifest["upstream_base_url"]:
            raise ValueError("provider URL changed after staging")
        container = await environment._run_docker_compose_command(["ps", "-q", "main"])
        container_id = container.stdout.strip()
        if not container_id or not all(c in "0123456789abcdef" for c in container_id):
            raise RuntimeError("cannot identify the isolated solver container")
        host = urlsplit(credential["base_url"]).hostname
        ips = sorted({r[4][0] for r in socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)})
        gateway_name = "cli-compare-gateway-" + secrets.token_hex(7)
        provider = self.logs_dir / "provider"
        provider.mkdir(parents=True, exist_ok=True)
        bridge = Path(os.environ["HARBOR_CLI_BRIDGE_ROOT"])
        command = ["docker", "run", "--rm", "--pull=never", "--name", gateway_name,
            "--network=container:" + container_id, "--cpus=1", "--memory=2g", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--read-only", "--tmpfs", "/tmp:rw,size=128m",
            "--user", f"{os.getuid()}:{os.getgid()}", "-e", "LITELLM_LOCAL_MODEL_COST_MAP=true",
            "-e", "LITELLM_TELEMETRY=false", "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "TIKTOKEN_CACHE_DIR=/tmp/tiktoken",
            "--mount", f"type=bind,src={bridge},dst=/bridge,readonly",
            '-e', 'PYTHONPATH=/packages',
            '--mount', f'type=bind,src={Path(__file__).resolve().parents[3] / "provider_lab"},dst=/packages/provider_lab,readonly',
            "--mount", f"type=bind,src={provider.resolve()},dst=/evidence", "-i",
            manifest["bridge_image_id"], "python3", "/bridge/character_runtime/gateway_entry.py"]
        # --add-host cannot be used with --network=container. The namespace
        # already has Harbor's DNS mapping; resolve once on the host and use
        # a loopback-side resolver inside the trusted gateway if needed.
        settings = {**credential, "model": model, "client": self.client,
                    "local_token": os.environ["HARBOR_CLI_LOCAL_TOKEN"], "resolved_host": host, "resolved_ips": ips,
                    "role": "solver", "protocol": "responses" if model.startswith("gpt-") else "chat",
                    "solver_deadline_epoch": time.time() + 7199}
        write_json(self.logs_dir / "GATEWAY_ISOLATION.json", {"passed": True, "gateway_name": gateway_name,
            "solver_container_id": container_id, "bridge_image_id": manifest["bridge_image_id"],
            "shares_network_only": True, "shares_processes": False, "shares_solver_files": False,
            "upstream_key_in_solver": False, "per_case_upstream_serialization": False,
            "model": model, "client": self.client, "provider_host": host})
        stream = (provider / "gateway.log").open("ab")
        process = None
        try:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=stream, stderr=subprocess.STDOUT,
                                       start_new_session=True)
            process.stdin.write((json.dumps(settings) + "\n").encode())
            process.stdin.flush()
            process.stdin.close()
            code = "import urllib.request,time\nfor _ in range(90):\n try:\n  urllib.request.urlopen('http://127.0.0.1:8765/health',timeout=1);break\n except Exception:time.sleep(.5)\nelse:raise RuntimeError('comparison gateway did not start')"
            ready = await environment.exec(command="python3 -c " + shlex.quote(code), timeout_sec=50)
            if ready.return_code:
                raise RuntimeError("comparison gateway did not become ready; inspect gateway.log")
            return await super().run(instruction, environment, context)
        finally:
            await asyncio.to_thread(subprocess.run, ["docker", "stop", "--time", "3", gateway_name],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=False)
            if process:
                try:
                    await asyncio.to_thread(process.wait, timeout=10)
                except subprocess.TimeoutExpired:
                    process.terminate()
            stream.close()


class ComparisonCodex(ComparisonMixin, Codex):
    client = "codex"


class ComparisonClaudeCode(ComparisonMixin, ClaudeCode):
    client = "claude-code"
