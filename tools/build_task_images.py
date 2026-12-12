#!/usr/bin/env python3
"""Load the shared BlenderArena images and build the selected Harbor task images."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def image_ids(tags):
    process = subprocess.run(
        ["docker", "image", "inspect", *tags, "--format", "{{.Id}}"],
        capture_output=True, text=True, check=False,
    )
    return process.stdout.splitlines() if process.returncode == 0 else []


def load_runtime():
    manifest = json.loads((ROOT / "images/runtime.json").read_text())
    images = manifest["images"]
    tags = [row["tag"] for row in images]
    expected = [row["id"] for row in images]
    if image_ids(tags) == expected:
        return
    archive = ROOT / manifest["archive"]
    if not archive.is_file():
        raise FileNotFoundError(
            f"Shared runtime images {tags} are not loaded locally and {archive} was not found. "
            "Pull and tag them from your container registry (see README.md) or download the runtime archive."
        )
    subprocess.run(["docker", "load", "--input", str(archive)], check=True)
    if image_ids(tags) != expected:
        raise RuntimeError("The loaded shared images differ from images/runtime.json")


def build(row):
    directory = ROOT / "tasks" / row["domain"] / row["track"] / row["task_slug"] / "environment"
    tag = row["prebuilt_task_image"]
    process = subprocess.run(
        ["docker", "build", "--network=none", "--tag", tag, str(directory)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, check=False,
    )
    if process.returncode:
        return row["task_name"], process.stdout
    print(f"{row['task_name']} → {tag}", flush=True)
    return row["task_name"], None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", help="Task name or folder. Omit to build all tasks")
    parser.add_argument("--jobs", type=int, default=2, help="Number of simultaneous builds")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    with (ROOT / "metadata/image-requirements.csv").open(newline="") as stream:
        tasks = list(csv.DictReader(stream))
    if args.case:
        aliases = {row[key]: row["task_slug"]
                   for row in tasks for key in ("task_name", "task_slug", "case_key")}
        unknown = set(args.case) - aliases.keys()
        if unknown:
            parser.error("Unknown task: " + ", ".join(sorted(unknown)))
        selected = {aliases[name] for name in args.case}
        tasks = [row for row in tasks if row["task_slug"] in selected]
    load_runtime()
    failed = 0
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        for name, error in executor.map(build, tasks):
            if error:
                print(f"{name}\n{error}", file=sys.stderr)
                failed += 1
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
