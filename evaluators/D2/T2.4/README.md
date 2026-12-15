# T2.4: Retopology & LOD

Domain: `D2` · Mesh Repair & Optimization
Tasks: 8 · Route: Continuation and LOD verifier profiles, including artifact-hierarchy v42.

## Verifier profiles

- `continuation_verifier:PendingVLMVerifier` · `lod-general-v3` (1 task)
  - Runtime: [`evaluators/D2/T2.4/continuation`](../../D2/T2.4/continuation)
  - Runtime: [`evaluators/D2/common`](../../D2/common)
- `lod_general_verifier:GeneralLODVerifier` · `artifact-hierarchy-v42` (3 tasks)
  - Runtime: [`evaluators/D2/T2.4/profiles/artifact-hierarchy-v42/lod`](../../D2/T2.4/profiles/artifact-hierarchy-v42/lod)
  - Runtime: [`evaluators/D2/common`](../../D2/common)
- `lod_general_verifier:GeneralLODVerifier` · `lod-use-scale-v3.0` (4 tasks)
  - Runtime: [`evaluators/D2/T2.4/lod`](../../D2/T2.4/lod)
  - Runtime: [`evaluators/D2/common`](../../D2/common)

Task data, tests, and fixtures stay in the corresponding HF task folders under `tasks/D2/T2.4/`. This directory contains evaluator routing and runtime code only.
