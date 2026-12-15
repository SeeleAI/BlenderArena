# T3.2: PBR Material & Shading

Domain: `D3` · Surface, UV & LookDev
Tasks: 9 · Route: Authored PBR, PBR, external provider, and task-local Harbor profiles.

## Verifier profiles

- Native Harbor task tests · `material-uv-repair-1.1` (1 task)
- `authored_verifier:AuthoredPBRVerifier` · `armchair-pbr-from-scratch-v2` (1 task)
  - Runtime: [`evaluators/D3/T3.2/pbr-authoring`](../../D3/T3.2/pbr-authoring)
- `authored_verifier:AuthoredPBRVerifier` · `artifact-hierarchy-v42` (1 task)
  - Runtime: [`evaluators/D3/T3.2/profiles/artifact-hierarchy-v42/pbr-authoring`](../../D3/T3.2/profiles/artifact-hierarchy-v42/pbr-authoring)
- `authored_verifier:AuthoredPBRVerifier` · `campinglamp-pbr-from-scratch-v2` (1 task)
  - Runtime: [`evaluators/D3/T3.2/pbr-authoring`](../../D3/T3.2/pbr-authoring)
- `pbr_verifier:PBRVerifier` · `artifact-hierarchy-v42` (1 task)
  - Runtime: [`evaluators/D3/T3.2/profiles/artifact-hierarchy-v42/pbr`](../../D3/T3.2/profiles/artifact-hierarchy-v42/pbr)
- `provider_external66.judges:ExternalVerifier` · `Texture-TravelBag-01-v2-author-package` (1 task)
  - Runtime: [`evaluators/common/external`](../../common/external)
- `provider_external66.judges:ExternalVerifier` · `provider-external66` (1 task)
  - Runtime: [`evaluators/common/external`](../../common/external)
- `provider_external66.judges:ExternalVerifier` · `q9-functional-material-v2` (1 task)
  - Runtime: [`evaluators/common/external`](../../common/external)
- `provider_external66.judges:ExternalVerifier` · `shading-helmet-outcome-1.1` (1 task)
  - Runtime: [`evaluators/common/external`](../../common/external)

Task data, tests, and fixtures stay in the corresponding HF task folders under `tasks/D3/T3.2/`. This directory contains evaluator routing and runtime code only.
