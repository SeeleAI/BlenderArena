# Evaluator Routes

Evaluator code follows the paper taxonomy: track runtimes live in `D*/T*`, domain-shared runtimes live in `D*/common`, and cross-domain runtimes live in `common/`. Character and host runtimes are in `common/`; task-local Harbor tests and fixtures remain under `tasks/D*/T*/*`.

| Domain | Track | Evaluator route |
| --- | --- | --- |
| D1 · 3D Modeling & Reconstruction | [T1.1 · Brief-Driven Asset Modeling](D1/T1.1/README.md) | Fixed-camera NC verifier. |
| D1 · 3D Modeling & Reconstruction | [T1.2 · Single-View 3D Reconstruction](D1/T1.2/README.md) | Provider package and scene VLM verifier profiles; includes the pinned Scene image runtime source. |
| D1 · 3D Modeling & Reconstruction | [T1.3 · Multi-View 3D Reconstruction](D1/T1.3/README.md) | Provider package verifier. |
| D1 · 3D Modeling & Reconstruction | [T1.4 · Instruction-Driven Shape Editing](D1/T1.4/README.md) | Mesh-edit and provider package verifier profiles. |
| D2 · Mesh Repair & Optimization | [T2.1 · 3D Scan Cleanup & Restoration](D2/T2.1/README.md) | Scan Repair V3 verifier. |
| D2 · Mesh Repair & Optimization | [T2.2 · Topological Integrity Repair](D2/T2.2/README.md) | Task-local Harbor tests; no external verifier import. |
| D2 · Mesh Repair & Optimization | [T2.3 · Topology-Preserving Surface Repair](D2/T2.3/README.md) | Cross-track character verifier from evaluators/common/character/. |
| D2 · Mesh Repair & Optimization | [T2.4 · Retopology & LOD](D2/T2.4/README.md) | Continuation and LOD verifier profiles, including artifact-hierarchy v42. |
| D3 · Surface, UV & LookDev | [T3.1 · UV Unwrapping & Atlas Packing](D3/T3.1/README.md) | External provider verifier and task-local Harbor test profiles. |
| D3 · Surface, UV & LookDev | [T3.2 · PBR Material & Shading](D3/T3.2/README.md) | Authored PBR, PBR, external provider, and task-local Harbor profiles. |
| D4 · Spatial Assembly & Layout | [T4.1 · Part-to-Whole Rigid Assembly](D4/T4.1/README.md) | Task-local Harbor tests; no external verifier import. |
| D4 · Spatial Assembly & Layout | [T4.2 · Relational Scene Layout Editing](D4/T4.2/README.md) | Task-local Harbor tests; no external verifier import. |
| D5 · Character Rigging & Skinning | [T5.1 · Skeleton Articulation](D5/T5.1/README.md) | Cross-track character verifier from evaluators/common/character/. |
| D5 · Character Rigging & Skinning | [T5.2 · Skinning & Weights](D5/T5.2/README.md) | Cross-track character verifier from evaluators/common/character/. |
| D5 · Character Rigging & Skinning | [T5.3 · End-to-End Deformable Rigging](D5/T5.3/README.md) | Cross-track character verifier from evaluators/common/character/. |
| D6 · Animation & Motion Integration | [T6.1 · Cross-Skeleton Retargeting](D6/T6.1/README.md) | Cross-track character verifier from evaluators/common/character/. |
| D6 · Animation & Motion Integration | [T6.2 · Motion Repair & Transfer](D6/T6.2/README.md) | Cross-track character verifier from evaluators/common/character/. |
| D6 · Animation & Motion Integration | [T6.3 · Playable Socket Integration](D6/T6.3/README.md) | Cross-track character verifier from evaluators/common/character/. |
| D7 · Pipeline Standardization & QA | [T7.1 · Asset Standardization & Exchange](D7/T7.1/README.md) | External provider verifier from evaluators/common/external/. |
| D7 · Pipeline Standardization & QA | [T7.2 · Visual & Deformation QA Diagnosis](D7/T7.2/README.md) | Task-local Harbor tests; no external verifier import. |

Verifier imports, evaluator versions, case identities, and runtime references are recorded in [`metadata/task-index.json`](../metadata/task-index.json). The route notes above summarize those bindings.
