# LOD V3 source protocol

The November 17, 2026 source package paired lod-general-v3 inputs with lod-use-scale-v3.0. Its seven source cases share one rubric without per-part retention lists or legacy geometry probes. The public selection is listed in metadata/tasks.csv. Keep V2 and V3 results separate. The original thresholds passed programmatic controls but lacked expert blind calibration (ranking_eligible=false).

| V2 case | V3 case | Asset | LOD1 limit | LOD2 limit |
|---|---|---|---:|---:|
| GEO-LOD-01-V2 | GEO-LOD-01-V3 | Tree | 12,000 | 500 |
| GEO-LOD-02-V2 | GEO-LOD-02-V3 | Generator | 2,500 | 450 |
| GEO-LOD-03-V2 | GEO-LOD-03-V3 | Game console | 17,500 | 5,000 |
| GEO-LOD-04-V2 | GEO-LOD-04-V3 | Woven basket | 9,000 | 1,200 |
| GEO-LOD-05-V2 | GEO-LOD-05-V3 | Wheelchair | 9,000 | 2,200 |
| GEO-LOD-06-V2 | GEO-LOD-06-V3 | Crane | 28,000 | 4,000 |
| LOD-Worklight-01-V2 | LOD-Worklight-01-V3 | Work light | 4,000 | 1,200 |

Count rendered triangles including modifiers and instances. Only the brief and public inputs go to the solver. Keep camera settings, pixel scales, thresholds, weights and private fixtures separate. Original object names and custom properties can survive in the input. The work light production_region annotations are not scoring probes.

Replace each complete task, including its tests and task.toml. Retain lod_general_verifier:GeneralLODVerifier and use fresh manifest bindings for the new paths and images. Only the trusted host and sidecar receive provider credentials. The verifier receives a temporary loopback token. Record question ID, input revision, evaluator version, profile and code hashes for each run.

The historical source build used Blender 5.1.1, flip-evaluator 1.7 and OpenEXR 3.4.4 on CPython 3.10. For the public release use the current root quickstart. The upstream tests/upstream/verify.py entry point takes --public, --private, --candidate, --output and --blender. Run it inside the evaluator image. With --diagnostic-only, valid numeric diagnostics return a null score and diagnostic_only status. Full scoring requires the isolated visual gateway.

GEO submissions contain result/LOD1.blend and result/LOD2.blend. Work light submissions contain worklight_lods.blend. The verifier transfers the actual artifact and checks duplicate copies for conflicts.

The original controls covered self-comparison, equivalent merges, transparency, numeric replay, malformed submissions and infrastructure failures. Only the generator received full three-judge replay. No solver was rerun. The other six numeric replays cannot establish complete scores. No expert reference or universal score ceiling was demonstrated. The LOD2 tree budget remains 500 triangles.
