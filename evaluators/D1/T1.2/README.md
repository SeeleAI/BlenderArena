# T1.2: Single-View 3D Reconstruction

Domain: `D1` · 3D Modeling & Reconstruction
Tasks: 12 · Route: Provider package and scene VLM verifier profiles; includes the pinned Scene image runtime source.

## Verifier profiles

- `provider_packages.verifier:PackageVerifier` · `provider-luna-v2-en` (6 tasks)
  - Runtime: [`evaluators/D1/common/modeling`](../../D1/common/modeling)
- `scene_verifier_v2:SceneVerifier` · `scene41-ss-v3-rubric-v1` (6 tasks)
  - Runtime: [`evaluators/D1/T1.2/scene-vlm`](../../D1/T1.2/scene-vlm)

Pinned Scene image source: [`evaluators/D1/T1.2/runtime`](runtime/).

Task data, tests, and fixtures stay in the corresponding HF task folders under `tasks/D1/T1.2/`. This directory contains evaluator routing and runtime code only.
