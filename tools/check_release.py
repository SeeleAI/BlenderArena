"""Verify the published evaluator files and optionally the two Docker image IDs."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def verify(images=False, tasks=False):
    errors = []
    checked = 0
    runtime_config = json.loads((ROOT / "tools/config/evaluator-runtime.json").read_bytes())
    evaluators = (ROOT / runtime_config["evaluator_root"]).resolve()
    common = (ROOT / runtime_config["cross_domain_common"]).resolve()
    if not evaluators.is_relative_to(ROOT) or not common.is_relative_to(evaluators):
        raise SystemExit("Evaluator runtime roots must stay inside evaluators/")
    manifest = json.loads((ROOT / "images/runtime.json").read_bytes())
    pins = {row["tag"]: row["id"] for row in manifest["images"]}

    # This complete tree manifest covers every distributed evaluator file.
    # Nested source manifests retain profile-level provenance checks.
    tree_manifest_path = evaluators / "SHA256SUMS.json"
    tree_manifest = json.loads(tree_manifest_path.read_bytes())
    expected_files = tree_manifest.get("files", {})
    evaluator_symlinks = [path for path in evaluators.rglob("*") if path.is_symlink()]
    errors.extend(f"Unexpected evaluator symlink {path.relative_to(ROOT)}" for path in evaluator_symlinks)
    actual_files = {
        path.relative_to(evaluators).as_posix()
        for path in evaluators.rglob("*")
        if path.is_file() and path != tree_manifest_path
    }
    if set(expected_files) != actual_files:
        missing = sorted(set(expected_files) - actual_files)
        unlisted = sorted(actual_files - set(expected_files))
        if missing:
            errors.append("Evaluator checksum manifest lists missing files: " + ", ".join(missing))
        if unlisted:
            errors.append("Evaluator checksum manifest omits files: " + ", ".join(unlisted))
    for name, expected in expected_files.items():
        file = evaluators / name
        if not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != expected:
            errors.append(str(file.relative_to(ROOT)))
        checked += 1

    for path in sorted(evaluators.rglob("SHA256SUMS.json")):
        if path == tree_manifest_path:
            continue
        for name, expected in json.loads(path.read_bytes())["files"].items():
            file = path.parent / name
            if not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != expected:
                errors.append(str(file.relative_to(ROOT)))
            checked += 1
    for path in evaluators.rglob("MANIFEST*.json"):
        data = json.loads(path.read_bytes())
        for name, expected in data.get("source_runtime_sha256", {}).items():
            file = path.parent / name
            if (not file.resolve().is_relative_to(evaluators) or not file.is_file()
                    or hashlib.sha256(file.read_bytes()).hexdigest() != expected):
                errors.append(str(file.relative_to(ROOT)))
            checked += 1
    for path in evaluators.rglob("VLM_IMAGE.json"):
        data = json.loads(path.read_bytes())
        runtime = "judge_runtime.py" if path.parent.name == "runtime" else "judge_runtime_codex.py"
        expected = hashlib.sha256((path.parent / "frozen-code" / runtime).read_bytes()).hexdigest()
        if pins.get(data["image"]) != data["image_id"] or expected != data["runtime_sha256"]:
            errors.append(str(path.relative_to(ROOT)))
        checked += 1
    if tasks:
        from bind_harbor import binding

        expected_trees = json.loads((ROOT / "metadata/task-digests.json").read_bytes())
        rows = json.loads((ROOT / "metadata/task-index.json").read_bytes())["task_records"]
        if set(expected_trees) != {row["task_directory"] for row in rows}:
            errors.append("Task index and checksum manifest disagree")
        for row in rows:
            name = row["task_directory"]
            directory = ROOT / name
            files = {}
            for file in directory.rglob("*"):
                if "__pycache__" in file.parts or file.suffix == ".pyc":
                    continue
                if file.is_symlink():
                    errors.append(f"Unexpected symlink {file}")
                elif file.is_file():
                    with file.open("rb") as stream:
                        files[file.relative_to(directory).as_posix()] = hashlib.file_digest(
                            stream, "sha256"
                        ).hexdigest()
            actual = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
            if expected_trees.get(name) != actual:
                errors.append(f"{name} differs from the published task")
            entry = binding(row)[2]["cases"][0]
            frozen = entry.get("staged_task_sha256", entry.get("task_sha256"))
            if isinstance(frozen, dict) and frozen != files:
                errors.append(f"{name} differs from the verifier binding")
            if isinstance(entry.get("public_sha256"), dict):
                prefix = "environment/" + entry.get("public_directory", "public") + "/"
                public = {k[len(prefix):]: v for k, v in files.items() if k.startswith(prefix)}
                if entry["public_sha256"] != public:
                    errors.append(f"{name} public inputs differ from the verifier binding")
            checked += 1
    if images:
        for tag, expected in pins.items():
            actual = subprocess.check_output(
                ["docker", "image", "inspect", tag, "--format", "{{.Id}}"], text=True
            ).strip()
            if actual != expected:
                errors.append(f"{tag} expected {expected}, got {actual}")
            checked += 1
    if errors:
        raise SystemExit("Integrity check failed for\n" + "\n".join(errors))
    print(f"Passed {checked} integrity checks.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--images", action="store_true", help="Also verify locally tagged Docker images")
    parser.add_argument("--tasks", action="store_true", help="Read and verify all downloaded tasks")
    args = parser.parse_args()
    verify(args.images, args.tasks)
