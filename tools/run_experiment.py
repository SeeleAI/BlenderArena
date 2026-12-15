#!/usr/bin/env python3
"""Run a task panel as separate Harbor trials and summarize its results."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import re
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"


def read_json(path):
    return json.loads(path.read_text())


def write_csv(path, rows, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def task_config_for(directory, row):
    if not directory:
        return None
    relative = Path(row["domain"]) / row["track"] / row["task_slug"]
    candidates = [directory / relative.parent / (relative.name + suffix)
                  for suffix in (".yaml", ".yml", ".json")]
    matches = [path for path in candidates if path.is_file()]
    if len(matches) > 1:
        raise ValueError(f"Multiple per-Task config files found for {row['task_name']}")
    return matches[0] if matches else None


def select_tasks(records, domains, tracks, cases):
    aliases = {
        name: row
        for row in records
        for name in (row["task_name"], row["task_slug"], row["case_key"])
    }
    unknown_cases = set(cases) - aliases.keys()
    if unknown_cases:
        raise ValueError("Unknown Task: " + ", ".join(sorted(unknown_cases)))
    known_domains = {row["domain"] for row in records}
    known_tracks = {row["track"] for row in records}
    unknown_domains = set(domains) - known_domains
    unknown_tracks = set(tracks) - known_tracks
    if unknown_domains:
        raise ValueError("Unknown Domain: " + ", ".join(sorted(unknown_domains)))
    if unknown_tracks:
        raise ValueError("Unknown Track: " + ", ".join(sorted(unknown_tracks)))

    chosen_cases = {aliases[name]["case_key"] for name in cases}
    return [
        row for row in records
        if (not domains or row["domain"] in domains)
        and (not tracks or row["track"] in tracks)
        and (not chosen_cases or row["case_key"] in chosen_cases)
    ]


def run_task(row, experiment_dir, group, credential_file, harbor_args, task_config_dir):
    relative = Path(row["domain"]) / row["track"] / row["task_slug"]
    binding_dir = experiment_dir / "bindings" / relative
    trials_dir = experiment_dir / "tasks" / relative / "trials"
    log_path = experiment_dir / "logs" / relative.parent / (relative.name + ".log")
    binding_dir.mkdir(parents=True)
    trials_dir.mkdir(parents=True)

    command = [
        sys.executable, "-B", str(TOOLS / "bind_harbor.py"),
        "--case", row["task_name"],
        "--output", str(binding_dir),
    ]
    if credential_file:
        command.extend(["--credential-file", str(credential_file)])
    command.append("--run")
    command.extend(harbor_args)
    task_config = task_config_for(task_config_dir, row)
    if task_config:
        command.extend(["--config", str(task_config)])
    command.extend(["--trials-dir", str(trials_dir)])

    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(result.stdout + result.stderr)
    trial_dirs = sorted(path for path in trials_dir.iterdir() if path.is_dir())
    trial_dir = trial_dirs[-1] if trial_dirs else trials_dir
    return {
        "domain": row["domain"],
        "track": row["track"],
        "task_name": row["task_name"],
        "case_key": row["case_key"],
        "binding_dir": str(binding_dir.relative_to(experiment_dir)),
        "trials_dir": str(trials_dir.relative_to(experiment_dir)),
        "trial": str(trial_dir.relative_to(experiment_dir)),
        "group": group,
        "task_config": str(task_config) if task_config else "",
        "exit_code": result.returncode,
        "log": str(log_path.relative_to(experiment_dir)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiment-dir", required=True, type=Path)
    parser.add_argument("--group", help="Result group name. Defaults to the experiment directory name.")
    parser.add_argument("--domain", action="append", default=[], help="Domain code such as D2")
    parser.add_argument("--track", action="append", default=[], help="Track code such as T2.2")
    parser.add_argument("--case", action="append", default=[], help="Task name, directory slug, or case key")
    parser.add_argument("--jobs", type=int, default=1, help="Concurrent Harbor trials")
    parser.add_argument("--skip-build", action="store_true", help="Use task images already built locally")
    parser.add_argument("--credential-file", type=Path, help="External evaluator provider credentials")
    parser.add_argument("--task-config-dir", type=Path,
                        help="Optional Domain/Track/Task-specific Harbor YAML or JSON overrides")
    parser.add_argument("--run", nargs=argparse.REMAINDER, required=True,
                        help="Harbor trials-start arguments, for example --agent codex --model MODEL")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    harbor_args = args.run[1:] if args.run[:1] == ["--"] else args.run
    if not harbor_args:
        parser.error("Pass Harbor agent/configuration arguments after --run")

    manifest = read_json(ROOT / "metadata/task-index.json")
    try:
        tasks = select_tasks(manifest["task_records"], args.domain, args.track, args.case)
    except ValueError as exc:
        parser.error(str(exc))
    if not tasks:
        parser.error("The selected Domain/Track/Task filters match no tasks")

    group = args.group or args.experiment_dir.name
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", group):
        parser.error("--group may contain only letters, numbers, dot, underscore, and hyphen")

    experiment_dir = args.experiment_dir.expanduser().resolve()
    if experiment_dir.exists() and any(experiment_dir.iterdir()):
        parser.error(f"Experiment directory is not empty: {experiment_dir}")
    experiment_dir.mkdir(parents=True, exist_ok=True)

    if not args.skip_build:
        build_command = [sys.executable, "-B", str(TOOLS / "build_task_images.py"), "--jobs", str(args.jobs)]
        for row in tasks:
            build_command.extend(["--case", row["task_slug"]])
        built = subprocess.run(build_command, cwd=ROOT, capture_output=True, text=True, check=False)
        (experiment_dir / "logs/build.log").parent.mkdir(parents=True, exist_ok=True)
        (experiment_dir / "logs/build.log").write_text(built.stdout + built.stderr)
        if built.returncode:
            print(f"Task image build failed. See {experiment_dir / 'logs/build.log'}", file=sys.stderr)
            return built.returncode

    credential_file = args.credential_file.expanduser().resolve() if args.credential_file else None
    task_config_dir = args.task_config_dir.expanduser().resolve() if args.task_config_dir else None
    if task_config_dir and not task_config_dir.is_dir():
        parser.error(f"Per-Task config directory does not exist: {task_config_dir}")
    if task_config_dir:
        try:
            for row in tasks:
                task_config_for(task_config_dir, row)
        except ValueError as exc:
            parser.error(str(exc))
    run_args = []
    for row in tasks:
        run_args.append((row, experiment_dir, group, credential_file, harbor_args, task_config_dir))
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        run_rows = list(executor.map(lambda item: run_task(*item), run_args))

    runs_path = experiment_dir / "EXPERIMENT_RUNS.csv"
    write_csv(runs_path, run_rows, list(run_rows[0]))
    manifest_rows = [{"task_name": row["task_name"], "group": group, "trial": row["trial"]}
                     for row in run_rows]
    write_csv(experiment_dir / "TRIALS_MANIFEST.csv", manifest_rows,
              ["task_name", "group", "trial"])

    record_rows = []
    record_errors = []
    for row in run_rows:
        record_path = experiment_dir / "results/records" / row["domain"] / row["track"] / (row["case_key"] + ".json")
        trial_path = experiment_dir / row["trial"]
        record_command = [
            sys.executable, "-B", str(TOOLS / "score_results.py"), "record",
            "--case", row["task_name"], "--group", group,
            "--trial", str(trial_path), "--output", str(record_path),
        ]
        recorded = subprocess.run(record_command, cwd=ROOT, capture_output=True, text=True, check=False)
        if recorded.returncode:
            record_errors.append({"task_name": row["task_name"], "error": recorded.stderr or recorded.stdout})
        else:
            record_rows.append(record_path)

    summary_command = [
        sys.executable, "-B", str(TOOLS / "score_results.py"), "summarize",
        "--trials-manifest", str(experiment_dir / "TRIALS_MANIFEST.csv"),
        "--group", group, "--selection", "all",
        "--output", str(experiment_dir / "results/summary"),
    ]
    summarized = subprocess.run(summary_command, cwd=ROOT, capture_output=True, text=True, check=False)
    report = {
        "group": group,
        "selected_tasks": len(tasks),
        "completed_harbor_commands": sum(row["exit_code"] == 0 for row in run_rows),
        "harbor_command_errors": sum(row["exit_code"] != 0 for row in run_rows),
        "result_records_written": len(record_rows),
        "result_record_errors": record_errors,
        "summary_written": summarized.returncode == 0,
    }
    (experiment_dir / "EXPERIMENT_RESULT.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    if summarized.returncode:
        print(summarized.stderr or summarized.stdout, file=sys.stderr)
    print(f"Experiment outputs: {experiment_dir}")
    return int(summarized.returncode != 0 or bool(record_errors) or report["harbor_command_errors"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
