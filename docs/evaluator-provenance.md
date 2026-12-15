# Evaluator Provenance

This release organizes 202 Harbor tasks across 7 Domains and 20 Tracks. Per-task evaluator versions and entry points are cataloged in [metadata/tasks.csv](../metadata/tasks.csv) and [metadata/task-index.json](../metadata/task-index.json). `metadata/tasks.csv` documents each task and evaluator version for human inspection, while `metadata/task-index.json` is read by `tools/bind_harbor.py` to resolve task names, task directories, verifier imports, and evaluator runtime paths.

The physical evaluator tree follows the paper taxonomy: `evaluators/D*/T*` holds track-specific runtimes, `evaluators/D*/common/` holds code shared within a domain, and `evaluators/common/` holds code shared across domains, including character and host runtimes. [The route overview](../evaluators/README.md) links to concise notes for all 20 tracks. Native Harbor routes keep their tests and fixtures in the HF task directories.

The Scene source runtime for D1/T1.2 remains beside its track route, including the pinned image runtime bundle and third-party notices.

Evaluator runtime bindings are centrally managed in [tools/config/evaluator-runtime.json](../tools/config/evaluator-runtime.json), which records the evaluator root, pinned Harbor version (`0.25.0`), and implementation profile for each verifier import.

## Published Evaluator Scope

| Task Scope | Included Evaluator Version / Revision | Tasks |
| --- | --- | ---: |
| Assembly | `assembly_v21_continuous_geometry_review` | 11 |
| Artifact Hierarchy | `artifact-hierarchy-v42` (pinned LOD and PBR runtimes) | 7 |
| LOD | `lod-use-scale-v3.0` | 4 |
| NC (Asset Creation) | `nc-fixed-camera-v39` (with NC-03 variant positioning fix) | 11 |
| Scan Repair | `scan-repair-v3-sol3-20261117.3` | 10 |
| Character (D5 & D6) | `shared-character-deform-v3` and unified case-manifest verifier | 72 |
| Visual & Deformation QA (T7.2) | `t72-visibility-repair-20261204`, `l009-visual-report-visible-f1-v4` | 10 |
| Scene VLM verifier (D1.2) | `scene41-ss-v3-rubric-v1` (six task packages) | 6 |
| UVR-08 Robot | Separate XYZ node compatibility fix | 1 |
| Remaining Tasks | Per-task local evaluators and fixtures | 62 |

The 154 non-reference-mandatory tasks used in the paired Vision/MCP ablation study are listed in [metadata/ablation-tasks.csv](../metadata/ablation-tasks.csv).

The complete evaluator tree is sealed by [`evaluators/SHA256SUMS.json`](../evaluators/SHA256SUMS.json). Track-level manifests retain their own source-runtime SHA-256 entries where those files are part of the distribution.
