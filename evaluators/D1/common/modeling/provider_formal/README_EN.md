# Official Cases and Image-Assisted Evaluation: Independent Vendor Integration Instructions

This is a translated archival note for earlier formal-provider integration. It does not describe the active Luna queue; see [the English Luna instructions](../../README_EN.md).

This entry point allows formal case solving and the image-assisted evaluation for L3-3D-03 to share the endpoint and key from an external credentials file. Requests from both sides are fixed to `gpt-6.1-sol`, with reasoning effort set to `max`, using the OpenAI Responses protocol. `max` is a reasoning parameter, not part of the requested model name.

Code entry point: `benchmark/harbor/scripts/provider_formal.py`. Initial integration experiment: `benchmark/harbor/experiments/provider-formal-solmax-20261111-v1`. This directory is independent of the previous synthetic-interface experiments, earlier formal runs, and third-party task experiments.

Current validation status: two real comparison runs for image evaluation have been completed, with the defective input receiving “No” and the clean reference receiving “Yes”; all 9 upstream requests returned 200. Mirror checks for the three formal cases passed, but `pilot-v1` stopped before inference: after preparation, the formal INDEX and registry increased from 190 entries to 210 entries, and their hashes changed. No formal solution requests were sent in this round. See the preserved baseline-change and VLM-provider validation records in that earlier experiment for details; their historical filenames remain unchanged. Do not continue the run by modifying the hashes of old snapshots.

## Which Stages Require Integration

| Stage | Request a new interface | Model and strength | Accessible data |
| --- | --- | --- | --- |
| Official case solving | Yes | `gpt-6.1-sol` / `max` | Public inputs and prompts for the corresponding case, and its own outputs |
| Existing geometry-based or rule-based scoring | No | No model used | Submissions, corresponding private criteria, and the original evaluator, located in an offline evaluation container |
| L3-3D-03 Image-assisted scoring | Yes | `gpt-6.1-sol` / `max` | Reference and candidate PNGs re-encoded by the trusted evaluation endpoint, six views each |

Harbor's solver and evaluator are configured independently. Changing only the solver endpoint does not guarantee that the VLM uses the same API endpoint. This entry point wires up both separately and, before sending requests, rejects other models, reasoning parameters other than `max`, and additional token or tool-call budgets. Geometry scores remain unchanged; VLM results are saved separately as `vlm_pass` and “yes/no”. API errors, format errors, or missing images are recorded as evaluation exceptions, not misrepresented as “no”.

The versions of L3-3D-03 with and without reference images continue to use paired v9 inputs. The solver for the version without reference images still cannot access the clean reference; after submission, the trusted evaluation system may use private standards to generate comparison images.

This entry point selects its own cases from the explicitly verified official index and prepares images as needed. The baseline when the first experiment was prepared contained 190 entries; only 3 were selected for integration verification. The subsequently detected baseline of 210 entries has not yet been incorporated into this snapshot. The remaining tasks retain their existing geometry-based or rule-based scoring; no new visual metric is automatically added to tasks that do not declare a VLM. Historical launchers for third-party tasks are not globally rewritten as a result.

## Credentials and Addresses

The sole source of ground-truth evidence is:

```text
${HARBOR_FORMAL_CREDENTIAL_FILE}
```

This file is kept outside the workspace, with directory permissions set to `700` and file permissions set to `600`. The file uses `base_url` and `api_key`. Do not enter real keys in command lines, task files, Dockerfiles, commit messages, or chat logs, and do not copy credentials into the project.

The current endpoint is `https://api.provider.example/v1`, and requests default to `/v1/responses`. Only when the endpoint returns `404` or `405` does the forwarding layer try adding or removing a single trailing `/v1` from the endpoint. Authentication failures, rate limiting, and service errors do not trigger key switching or fallback to an old account.

The host process explicitly reads this file and passes the credentials to a temporary forwarding process inside the container; the forwarding process deletes the temporary file immediately after reading it. Codex and Rewardkit receive only randomly generated local tokens and send requests through `127.0.0.1:8765` inside the container. The actual provider key remains only in the forwarding process's memory. The image build does not access credentials and does not require network access.

The authentication, global configuration, and model of the current interactive Codex session will not be modified. Before launching Python, the new background process clears inherited legacy authentication variables, legacy VLM startup patches, and budget variables, and uses its own model configuration.

## Three Prepared Formal Cases

1. `L0-3D-09 / case_001_quaternius_male`: generate a diagnostic report based on publicly available pose images.
2. `L3-3D-03 / case_001_quaternius_male`: v9 geometry repair with reference images.
3. `L3-3D-03 / case_001_quaternius_male_no_reference`: Paired v9 geometry repair without a reference image.

The public inputs, original prompts, private reference data, and original geometry evaluator are copied from the official baseline into an independent task directory. The build context contains only the execution code and the corresponding public inputs; the private test directory is outside the build context. The public directory name for each case contains a content hash. File hashes and isolation status are checked during the build, in the completed image, and before model startup.

The official index, registry, official task directories, and historical results are not overwritten. New task directories have the `provider-solmax-v1` suffix. Images are distinguished by content and version; the image ID is checked again at startup. Any mismatch in the baseline, input, or image stops that run.

## Commands to Use

Run the following commands in `${BLENDERArena_ROOT}`. The external credentials listed above are used by default; there is no need to export `OPENAI_API_KEY`.

Check the progress of experiments that have been started:

```bash
.venv/bin/python benchmark/harbor/scripts/provider_formal.py status \
  --revision pilot-v1
```

Review this round's independent image comparison check:

```bash
.venv/bin/python benchmark/harbor/scripts/provider_formal.py status \
  --revision vlm-controls-v2
```

Under normal circumstances, a new background run can be launched for a prepared case whose baseline still matches; the command form is provided below. The current old experiment already has a baseline mismatch and cannot be used directly for a rerun. It must first be reviewed and updated, and the confirmed baseline must then be recorded in a new directory.

```bash
.venv/bin/python benchmark/harbor/scripts/provider_formal.py run \
  --revision pilot-v2 \
  --concurrency 1
```

The `run` above will actually invoke the model. The example uses a new run ID; overwriting an existing ID is rejected. The run controller remains active in the background in a separate session, and closing the interactive session does not affect it. Only one run for this experiment may be active at a time.

When preparing other official cases, you must create a separate experiment directory and explicitly select a name from the official index:

```bash
.venv/bin/python benchmark/harbor/scripts/provider_formal.py prepare \
  --experiment benchmark/harbor/experiments/provider-formal-solmax-extra-v1 \
  --case l0-3d-07--case-001-quaternius-male

.venv/bin/python benchmark/harbor/scripts/provider_formal.py build \
  --experiment benchmark/harbor/experiments/provider-formal-solmax-extra-v1

.venv/bin/python benchmark/harbor/scripts/provider_formal.py run \
  --experiment benchmark/harbor/experiments/provider-formal-solmax-extra-v1 \
  --revision pilot-v1 \
  --concurrency 1
```

`prepare` and `build` do not launch the model. To select multiple cases, repeat `--case`. Canonical case names are read from `cases[].name` in `benchmark/harbor/INDEX.json`. Do not rerun `prepare` for an existing experiment, or manually overwrite its input or image records.

`prepare` requires exactly 190 entries in the official index by default. If review confirms that the official baseline has been updated, you can explicitly specify `--expected-case-count` when creating a new experiment; this parameter only declares the expected number of cases in the new snapshot. Checks will still verify exact correspondence between the case paths in INDEX／registry, the inputs and private evaluation data for all selected cases, and subsequent mirrors and file hashes. It cannot resolve hash mismatches in existing experiments and should not be used merely to bypass the current halted state.

Offline regression testing:

```bash
.venv/bin/python benchmark/harbor/scripts/test_provider_formal.py
```

## Runtime, Concurrency, and Usage

The actual elapsed-time limit for the solving phase is `7199` seconds, and a time limit is also set for the VLM phase. Reconnection and waiting count toward the phase time. No additional budgets are set for tokens, tool calls, interaction rounds, or cost. Each phase is timed separately; the total time for an entire case, including solving, rendering, and evaluation, may exceed the time limit for an individual phase.

Concurrency for the first formal validation was `1`, and the VLM evaluation after the L3 submission completed before the case released its concurrency slot. Solving a case and performing multiple per-defect VLM evaluations are not simultaneously expanded into additional concurrency. This round's primary and auxiliary evaluations use all six reference/candidate image pairs without masks; historical runs using per-defect masks are retained and were not mixed into this round.

Solver and VLM workloads using the same provider account share that provider's concurrency, request-rate, and token quotas. Separate containers do not increase account quotas. The previous successful synthetic test with four concurrent tasks only demonstrates that the short-task scenario works; it does not demonstrate that four-way concurrency can be sustained over time for production long-running tasks and image evaluations.

For each inference request, save the sanitized request, the raw upstream response stream, the HTTP status, the time to first byte and total elapsed time, the model name, the reasoning effort, the image-byte hash, and the client logs and traces. Retain both the client-aggregated token usage and the upstream per-request `usage`. Cached input and reasoning output are usage categories and must not be added again to the total input or output counts; missing usage remains unknown and must not be recorded as zero. Do not infer the actual prices billed by third-party APIs from the official model price list.

## Locations for Results and Archived Records

Main files in the experiment directory:

| Path | Content |
| --- | --- |
| `SELECTION.json` | Source directories, versions, inputs, and task file hashes for the three official cases |
| `PREFLIGHT.json` | Correspondence check among public inputs, private criteria, and evaluators |
| `IMAGE_VALIDATION.json` | Checks for the new run's image ID, public inputs within the image, and isolation |
| `CONFIG_VALIDATION.json` | Checks for the fixed model, inference effort, and read-only binary mounts |
| `RUN-<number>.json` | Background PID, command without credentials, and execution policy |
| `STATUS-<number>.json` | Status, geometry score, VLM binary answers, and usage |
| `REPORT-<number>.md` | Chinese progress table for the formal trial run |
| `jobs/` | Results, deliverables, logs, and traces for each official case |
| `vlm-controls/` | Image-based comparison checks; not counted toward the solution score |
| `SECRET_SCAN-<number>.json` | Credential leak check after completion |

For formal cases, `verifier/GEOMETRY_ORIGINAL.json` preserves the original geometry scores from before auxiliary scoring. VLM records are located in the case's `verifier/auxiliary_vlm/`. For standalone image tasks, `ISOLATION_MANIFEST.json` records the hashes of the twelve PNGs supplied to the VLM; image evidence from the actual requests is available separately in `verifier/provider/call-*-metrics.json`.

The first image integration test, `vlm-controls-v1`, exited during Rewardkit's local authentication check without sending any inference requests to the provider. After switching to a temporary local token, the test was rerun under the new identifier `vlm-controls-v2`; the previous records were retained in full.

Run a secret scan before uploading:

```bash
.venv/bin/python benchmark/harbor/scripts/provider_formal.py audit
```

If scanning fails, investigate first and preserve the original evidence; do not package it for upload. Do not package the user's home directory or external credential directories. This entry point performs no automatic upload, publication to Harbor Hub, or opening of rankings to the public. Formal experiments include private standards for offline evaluation, so the entire experiment directory must not be treated as a public package accessible to the solver model.
