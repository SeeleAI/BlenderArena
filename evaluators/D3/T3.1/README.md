# T3.1: UV Unwrapping & Atlas Packing

Domain: `D3` · Surface, UV & LookDev
Tasks: 11 · Route: External provider verifier and task-local Harbor test profiles.

## Verifier profiles

- Native Harbor task tests · `material-uv-repair-1.1` (7 tasks)
- `provider_external66.judges:ExternalVerifier` · `provider-external66` (2 tasks)
  - Runtime: [`evaluators/common/external`](../../common/external)
- `provider_external66.judges:ExternalVerifier` · `uv-camera-outcome-1.1` (1 task)
  - Runtime: [`evaluators/common/external`](../../common/external)
- `provider_external66.judges:ExternalVerifier` · `uv-production-1.2` (1 task)
  - Runtime: [`evaluators/common/external`](../../common/external)

Task data, tests, and fixtures stay in the corresponding HF task folders under `tasks/D3/T3.1/`. This directory contains evaluator routing and runtime code only.
