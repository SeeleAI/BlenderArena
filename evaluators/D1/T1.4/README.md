# T1.4: Instruction-Driven Shape Editing

Domain: `D1` · 3D Modeling & Reconstruction
Tasks: 8 · Route: Mesh-edit and provider package verifier profiles.

## Verifier profiles

- `mesh_verifier:MeshVerifier` · `production-mesh-v1.2` (3 tasks)
  - Runtime: [`evaluators/D1/T1.4/mesh-edit`](../../D1/T1.4/mesh-edit)
- `provider_packages.verifier:PackageVerifier` · `provider-luna-v2-en` (5 tasks)
  - Runtime: [`evaluators/D1/common/modeling`](../../D1/common/modeling)

Task data, tests, and fixtures stay in the corresponding HF task folders under `tasks/D1/T1.4/`. This directory contains evaluator routing and runtime code only.
