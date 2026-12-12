# Evaluator Provenance

This release organizes 202 Harbor tasks across 7 Domains and 20 Tracks. Per-task evaluator versions and entry points are cataloged in [metadata/tasks.csv](../metadata/tasks.csv) and [metadata/task-index.json](../metadata/task-index.json). `metadata/tasks.csv` documents each task and evaluator version for human inspection, while `metadata/task-index.json` is read by `tools/bind_harbor.py` to resolve task names, task directories, and verifiers.

Evaluator runtime bindings are centrally managed in [tools/config/evaluator-runtime.json](../tools/config/evaluator-runtime.json), which records the pinned Harbor version (`0.25.0`) and the implementation profile for each shared verifier.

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
| Scene (D4.2 / Scene) | 14 task packages with Scene VLM verifier fixes | 14 |
| UVR-08 Robot | Separate XYZ node compatibility fix | 1 |
| Remaining Tasks | Per-task local evaluators and fixtures | 62 |

The 154 non-reference-mandatory tasks used in the paired Vision/MCP ablation study are listed in [metadata/ablation-tasks.csv](../metadata/ablation-tasks.csv).
