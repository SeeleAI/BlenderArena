#!/usr/bin/env python3
"""Build an isolated reference/candidate/mask image bundle for a VLM judge.

The Blender renderer runs in the public Harbor base image.  The private case
directory is mounted read-only for that one process and is never copied to the
bundle or to the later VLM task image.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BENCHMARK = ROOT.parent
IMAGE = "blenderarena-release-base:5.1.2"
VIEWS = ("front", "back", "left", "right", "top", "bottom")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def copy_reference(public: Path, destination: Path) -> dict[str, str]:
    source = public / "reference_views"
    if not source.is_dir():
        raise FileNotFoundError(source)
    target = destination / "reference_views"
    target.mkdir(parents=True, exist_ok=True)
    hashes: dict[str, str] = {}
    for view in VIEWS:
        path = source / f"{view}.png"
        if not path.is_file():
            raise FileNotFoundError(path)
        out = target / path.name
        shutil.copy2(path, out)
        hashes[str(out.relative_to(destination))] = sha256(out)
    return hashes


def validate_pngs(bundle: Path) -> None:
    allowed = {"reference_views", "candidate_views", "mask_views", "defect_views"}
    for path in bundle.rglob("*"):
        if path.is_dir():
            continue
        relative = path.relative_to(bundle)
        if not relative.parts or relative.parts[0] not in allowed or path.suffix.lower() != ".png":
            raise RuntimeError(f"unexpected bundle file: {relative}")
        if path.name not in {f"{view}.png" for view in VIEWS}:
            raise RuntimeError(f"unexpected view file: {relative}")
        if relative.parts[0] == "defect_views":
            if len(relative.parts) != 4 or relative.parts[2] not in {"reference_views", "candidate_views"}:
                raise RuntimeError(f"unexpected defect bundle path: {relative}")
        elif len(relative.parts) != 2:
            raise RuntimeError(f"unexpected top-level bundle path: {relative}")
    for group in ("reference_views", "candidate_views", "mask_views"):
        directory = bundle / group
        expected = {f"{view}.png" for view in VIEWS}
        actual = {path.name for path in directory.glob("*.png")}
        if actual != expected:
            raise RuntimeError(f"bundle group {group} must contain exactly six views: {actual}")
    defect_root = bundle / "defect_views"
    defect_ids = sorted(path.name for path in defect_root.iterdir() if path.is_dir()) if defect_root.is_dir() else []
    if not defect_ids:
        raise RuntimeError("bundle contains no defect_views directories")
    for defect_id in defect_ids:
        if not defect_id or defect_id in {".", ".."} or "/" in defect_id or "\\" in defect_id:
            raise RuntimeError(f"unsafe defect id in bundle: {defect_id!r}")
        for group in ("reference_views", "candidate_views"):
            directory = defect_root / defect_id / group
            expected = {f"{view}.png" for view in VIEWS}
            actual = {path.name for path in directory.glob("*.png")}
            if actual != expected:
                raise RuntimeError(
                    f"defect bundle group {defect_id}/{group} must contain exactly six views: {actual}"
                )


def write_bundle_metadata(bundle: Path, case_id: str) -> dict:
    """Write non-sensitive bundle hashes after rendering has been validated."""
    metadata = {
        "format": "blenderarena-vlm-bundle-v1",
        "task": "L3-3D-03",
        "case_id": case_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "blender_version": "5.1.2",
        "views": list(VIEWS),
        "resolution": [640, 640],
        "reference_views": {f"reference_views/{view}.png": sha256(bundle / "reference_views" / f"{view}.png") for view in VIEWS},
        "candidate_views": {f"candidate_views/{view}.png": sha256(bundle / "candidate_views" / f"{view}.png") for view in VIEWS},
        "mask_views": {f"mask_views/{view}.png": sha256(bundle / "mask_views" / f"{view}.png") for view in VIEWS},
        "defect_count": len([path for path in (bundle / "defect_views").iterdir() if path.is_dir()]),
        "defects": {},
        "mask_policy": {
            "type": "attention_hint_overlay",
            "red_regions": "coarse construction-derived regions",
            "scope": "Attention regions may include boundaries, occluded faces, or neighboring surfaces and do not define the complete defect extent",
            "full_view_required": True,
            "mask_outside_review_required": True,
        },
        "private_input_discarded": True,
        "ranking_eligible": False,
    }
    for defect_dir in sorted(path for path in (bundle / "defect_views").iterdir() if path.is_dir()):
        metadata["defects"][defect_dir.name] = {
            group: {f"{group}/{view}.png": sha256(defect_dir / group / f"{view}.png") for view in VIEWS}
            for group in ("reference_views", "candidate_views")
        }
    (bundle / "bundle_metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
    return metadata


def render_with_blender(candidate: Path, private: Path, output: Path, image: str) -> None:
    script = Path(__file__).with_name("vlm_render_bundle_blender.py").resolve()
    mounts = []
    summary = private / "construction_summary.json"
    if summary.is_file() and "random5to10-surface-v9" in json.loads(summary.read_text()).get("builder_format", ""):
        mounts = ["-v", f"{script}:/work/legacy_renderer.py:ro"]
        script = script.with_name("vlm_render_bundle_v9_aligned_blender.py")
    command = [
        "docker", "run", "--rm", "--network", "none",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "-v", f"{candidate}:/work/candidate.blend:ro",
        "-v", f"{private}:/work/private:ro",
        "-v", f"{(output / 'reference_views').resolve()}:/work/reference_views:ro",
        "-v", f"{output}:/work/output",
        "-v", f"{script}:/work/vlm_render_bundle_blender.py:ro",
        *mounts,
        "--entrypoint", "blender", image,
        "--background", "--factory-startup", "--disable-autoexec", "--python-exit-code", "1",
        "--python", "/work/vlm_render_bundle_blender.py", "--",
        "--candidate", "/work/candidate.blend",
        "--private", "/work/private",
        "--reference", "/work/reference_views",
        "--output", "/work/output",
    ]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=900, check=False)
    if completed.returncode != 0:
        raise RuntimeError(
            "Blender bundle render failed "
            f"(exit {completed.returncode}):\n{completed.stdout[-4000:]}\n{completed.stderr[-4000:]}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, default=BENCHMARK)
    parser.add_argument("--image", default=IMAGE)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    source = args.source_root.resolve()
    candidate = args.candidate.resolve()
    output = args.output.resolve()
    public = source / "L3" / "L3-3D-03" / "public" / args.case_id
    private = source / "L3" / "L3-3D-03" / "private" / args.case_id
    if not candidate.is_file():
        raise SystemExit(f"candidate is missing: {candidate}")
    if not public.is_dir() or not private.is_dir():
        raise SystemExit(f"case public/private fixture is missing: {args.case_id}")
    if output.exists():
        if not args.force:
            raise SystemExit(f"output exists; pass --force to replace: {output}")
        shutil.rmtree(output)
    output.mkdir(parents=True)
    reference_hashes = copy_reference(public, output)
    render_with_blender(candidate, private, output, args.image)
    for directory in (output / "candidate_views", output / "mask_views"):
        expected = {f"{view}.png" for view in VIEWS}
        actual = {path.name for path in directory.glob("*.png")}
        if actual != expected:
            raise RuntimeError(f"renderer did not produce exactly six images in {directory}: {actual}")
    validate_pngs(output)
    candidate_hashes = {
        f"candidate_views/{view}.png": sha256(output / "candidate_views" / f"{view}.png")
        for view in VIEWS
    }
    mask_hashes = {
        f"mask_views/{view}.png": sha256(output / "mask_views" / f"{view}.png")
        for view in VIEWS
    }
    defect_hashes: dict[str, dict[str, dict[str, str]]] = {}
    defect_root = output / "defect_views"
    for defect_dir in sorted(path for path in defect_root.iterdir() if path.is_dir()):
        defect_hashes[defect_dir.name] = {}
        for group in ("reference_views", "candidate_views"):
            defect_hashes[defect_dir.name][group] = {
                f"{group}/{view}.png": sha256(defect_dir / group / f"{view}.png")
                for view in VIEWS
            }
    metadata = {
        "format": "blenderarena-vlm-bundle-v1",
        "task": "L3-3D-03",
        "case_id": args.case_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "blender_version": "5.1.2",
        "views": list(VIEWS),
        "resolution": [640, 640],
        "reference_views": reference_hashes,
        "candidate_views": candidate_hashes,
        "mask_views": mask_hashes,
        "defect_count": len(defect_hashes),
        "defects": defect_hashes,
        "mask_policy": {
            "type": "attention_hint_overlay",
            "red_regions": "coarse construction-derived regions",
            "scope": "Attention regions may include boundaries, occluded faces, or neighboring surfaces and do not define the complete defect extent",
            "full_view_required": True,
            "mask_outside_review_required": True,
        },
        "private_input_discarded": True,
        "ranking_eligible": False,
    }
    (output / "bundle_metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n")
    file_count = 19 + sum(12 for _ in defect_hashes)
    print(json.dumps({"output": str(output), "case_id": args.case_id,
                      "defect_count": len(defect_hashes), "files": file_count}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
