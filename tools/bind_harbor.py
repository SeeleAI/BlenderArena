#!/usr/bin/env python3
"""Bind a BlenderArena task to its published Harbor evaluator."""

import argparse
import importlib
import inspect
import json
import os
import secrets
import subprocess
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(path.read_text())


def runtime_binding(row):
    runtime = read(ROOT / "tools/config/evaluator-runtime.json")
    verifier = row["verifier_import_path"]
    profile = runtime["verifiers"].get(verifier, {"transport": "none"}) if verifier else {"transport": "none"}
    return {
        "release": runtime["release"], "harbor": runtime["harbor"],
        "task_name": row["task_name"], "verifier_import_path": verifier,
        "transport": profile["transport"], "implementation": profile.get("implementation"),
    }


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    Path(stream.name).replace(path)


def evaluator_layout():
    config = read(ROOT / "tools/config/evaluator-runtime.json")
    evaluator_root = (ROOT / config["evaluator_root"]).resolve()
    common_root = (ROOT / config["cross_domain_common"]).resolve()
    if not evaluator_root.is_relative_to(ROOT) or not common_root.is_relative_to(evaluator_root):
        raise ValueError("Evaluator runtime roots must stay inside evaluators/")
    return evaluator_root, common_root


def binding(row):
    evaluator_root, common_root = evaluator_layout()
    task = ROOT / row["task_directory"]
    ref_paths = [ROOT / rel for rel in row["shared_runtime_refs"]]
    for path in ref_paths:
        if not path.resolve().is_relative_to(evaluator_root):
            raise ValueError(f"Evaluator runtime path escapes evaluators/: {path}")
    verifier = row["verifier_import_path"]
    trial_config = {"task": {"path": str(task)}}
    manifest = {"cases": [{"name": row["case_key"], "path": str(task)}]}
    if verifier:
        if not ref_paths:
            raise ValueError(f"Verifier {verifier} has no evaluator runtime reference")
        paths = [evaluator_root / "common/host", common_root, *ref_paths]
        trial_config["verifier"] = {"import_path": verifier}
        if verifier == "character_runtime.verifier:CharacterVerifier":
            template = evaluator_root / "common/character/INDEX.template.json"
            manifest = read(ref_paths[0] / "MANIFEST.json")
            entry = next(r for r in read(template)["cases"] if r["case_key"] == row["case_key"])
            manifest["cases"] = [entry]
        elif verifier.startswith("scene_verifier_v2:"):
            paths += [ref_paths[0] / "frozen-code"]
        elif verifier.startswith("nc_verifier:"):
            manifest = read(ref_paths[0].parents[1] / "MANIFEST.template.json")
        elif (ref_paths[0] / "MANIFEST.template.json").is_file():
            manifest = read(ref_paths[0] / "MANIFEST.template.json")
        elif (ref_paths[0] / "MANIFEST.json").is_file():
            manifest = read(ref_paths[0] / "MANIFEST.json")
        candidates = [r for r in manifest["cases"] if r.get("name") == row["case_key"]]
        if len(candidates) != 1:
            raise ValueError(f"Expected one verifier binding for {row['case_key']}")
        manifest["cases"] = [{**candidates[0], "path": str(task)}]
    else:
        paths = []
    return trial_config, paths, manifest


def check_import(trial, paths):
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(path) for path in paths]
    from harbor.models.trial.config import TrialConfig
    from harbor.verifier.verifier import Verifier

    if paths:
        from runner.environment import UnifiedDockerEnvironment

    config = TrialConfig.model_validate(trial)
    from harbor.models.task.task import Task

    Task(config.task.path)
    name = trial.get("verifier", {}).get("import_path")
    if not name:
        return inspect.getfile(Verifier)
    module, cls = name.split(":", 1)
    verifier = getattr(importlib.import_module(module), cls)
    if not issubclass(verifier, Verifier):
        raise ValueError(f"{name} is not a Harbor Verifier")
    path = Path(inspect.getfile(verifier)).resolve()
    if not path.is_relative_to(ROOT):
        raise ValueError(f"Verifier resolved outside this dataset: {path}")
    return str(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, help="Task name, folder name, or original task ID")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check-import", action="store_true")
    parser.add_argument("--credential-file", type=Path, help="Host-side provider credentials used with --run")
    parser.add_argument("--run", nargs=argparse.REMAINDER, help="Run Harbor, passing the remaining arguments to trials start")
    args = parser.parse_args()
    if not args.output and not args.check_import:
        parser.error("Choose --output, --check-import, or both")
    if args.run is not None and not args.output:
        parser.error("--run requires --output")
    if args.credential_file and args.run is None:
        parser.error("--credential-file is used with --run")
    rows = read(ROOT / "metadata/task-index.json")["task_records"]
    matches = [r for r in rows if args.case in (r["task_name"], r["task_slug"], r["case_key"])]
    if len(matches) != 1:
        parser.error(f"Unknown or ambiguous task: {args.case}")
    row = matches[0]
    try:
        runtime = runtime_binding(row)
    except (KeyError, OSError, ValueError) as exc:
        parser.error(f"Unable to bind the published evaluator runtime: {exc}")
    trial, paths, manifest = binding(row)
    if args.check_import:
        print(check_import(trial, paths))
    if args.output:
        target = args.output.resolve()
        environment = {"PYTHONDONTWRITEBYTECODE": "1"}
        entrypoint = "from harbor.cli.main import app; app()"
        if paths:
            evaluator_root, _ = evaluator_layout()
            host_policy = read(evaluator_root / "common/host/configs/host-runtime.json")
            host_policy["state_directory"] = str(Path(host_policy["state_directory"]).expanduser())
            write(target / "host-policy.json", host_policy)
            environment.update({
                "PYTHONPATH": os.pathsep.join(str(path) for path in paths),
                "HARBOR_FORMAL_MANIFEST": str(target / "MANIFEST.json"),
                "HARBOR_HOST_POLICY": str(target / "host-policy.json"),
                "HARBOR_DNS_AUDIT_DIR": str(target / "network-audit"),
            })
            credential_path = None
            if args.run is not None:
                credential_path = args.credential_file or os.environ.get("HARBOR_FORMAL_CREDENTIAL_FILE")
            if credential_path:
                sys.path.insert(0, str(paths[0]))
                from runner.common import credentials

                credential_path = Path(credential_path).expanduser().absolute()
                try:
                    provider_url = credentials(credential_path)["base_url"]
                    cred_raw = json.loads(credential_path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    parser.error(str(exc))
                environment["HARBOR_FORMAL_CREDENTIAL_FILE"] = str(credential_path)
                environment["HARBOR_EVALUATOR_BASE_URL"] = provider_url
                # Older evaluators read this from the host coordinator.
                # Harbor does not use it to configure installed agents.
                environment["HARBOR_MODEL_BASE_URL"] = provider_url
                for key in ("base_url", "upstream_base_url"):
                    if key in manifest:
                        manifest[key] = provider_url
                if runtime["transport"] == "verifier-sidecar":
                    trial["verifier"]["extra_allowed_hosts"] = [urlsplit(provider_url).hostname]
                runtime["evaluator_base_url"] = provider_url
                if isinstance(cred_raw.get("model"), str) and cred_raw["model"].strip():
                    manifest["vlm_model"] = cred_raw["model"].strip()
            resolved_vlm_model = (
                manifest.get("vlm_model")
                or os.environ.get("HARBOR_VLM_MODEL")
                or os.environ.get("BLENDERARENA_VLM_MODEL")
                or "gpt-6.1-sol"
            )
            environment["HARBOR_VLM_MODEL"] = resolved_vlm_model
            if manifest.get("score_authority") == "scan_repair_v3_deterministic_sol3" and resolved_vlm_model != "gpt-6.1-sol":
                manifest["score_authority"] = "scan_repair_v3_deterministic_judge3"
            runtime["configured_vlm_model"] = resolved_vlm_model
            for case in manifest["cases"]:
                if "vlm_model" in case:
                    case["vlm_model"] = resolved_vlm_model
            environment["BLENDERARENA_VLM_MODEL"] = resolved_vlm_model
            environment["HARBOR_VLM_EFFORT"] = manifest.get("vlm_effort", "high")
            entrypoint = "import network_dns; network_dns.install(verifier_only=True); " + entrypoint
        write(target / "MANIFEST.json", manifest)
        write(target / "trial_fragment.json", trial)
        write(target / "EVALUATOR_RUNTIME.json", runtime)
        # Record paths and profile, and keep credentials and loopback tokens out
        # of the files written alongside experiment results.
        write(target / "environment.json", {key: value for key, value in environment.items()
              if key != "HARBOR_FORMAL_CREDENTIAL_FILE"})
        if args.run is not None:
            process_environment = {**os.environ, **environment}
            if paths:
                existing = os.environ.get("PYTHONPATH")
                if existing:
                    process_environment["PYTHONPATH"] += os.pathsep + existing
                process_environment["HARBOR_FORMAL_LOCAL_TOKEN"] = secrets.token_urlsafe(32)
            args_to_harbor = ["trials", "start", "--config", str(target / "trial_fragment.json"), *args.run]
            result = subprocess.run([sys.executable, "-B", "-c", entrypoint, *args_to_harbor],
                                    env=process_environment, check=False)
            raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
