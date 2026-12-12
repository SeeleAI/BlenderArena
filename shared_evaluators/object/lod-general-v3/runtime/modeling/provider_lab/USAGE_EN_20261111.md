# Instructions for Standalone Harbor Integration with the New Interface

This is a translated archival note for earlier synthetic experiments. Preserve their historical filenames and records. Use [the English Luna instructions](../../README_EN.md) for current execution.

Archive date: 2026-11-11. The current script parameters, v5 experimental results, and export verification records have been checked.

## 1. What the current entry point can do

The current entry point is used to validate the new interface, tool calls, and short-term concurrency in a Harbor container through real Codex / Claude Code clients. The task consists of reading randomized public input, computing an integer sum and SHA256, and writing the results to files, which are then verified by an independent offline evaluator.

This script is bound to the synthetic-task registry. Running the commands below starts synthetic tasks; it does not automatically select cases from the official Blender benchmark. Official cases, image/VLM evaluation, and long-running complex tasks require separate integration and validation.

Verified client versions: Codex 0.166.0, Claude Code 2.1.316.

| Item | Current path or content |
| --- | --- |
| Working directory | `${BLENDERArena_ROOT}` |
| Python | `${BLENDERArena_ROOT}/.venv/bin/python` |
| Execution script | `benchmark/harbor/scripts/provider_lab.py` |
| Credentials file | `${HARBOR_FORMAL_CREDENTIAL_FILE}` |
| Prepared experiment | `benchmark/harbor/experiments/provider-compatibility-20261111-v5` |
| Model and routing list | `MODELS.json` in the experiment directory |
| Tasks, images, and isolation policy | `tasks/`, `IMAGE_VALIDATION.json`, and `POLICY.json` in the experiment directory |

## 2. Credentials and URLs

The existing credentials file is already configured and does not need to be rewritten. The file format is shown below; the placeholder content in the example must not replace the existing real key:

```json
{
  "base_url": "https://api.provider.example/v1",
  "api_key": "<store the real key only in the server's credentials file>"
}
```

The credentials file must be located outside the project directory, owned by the current user, and be a regular file rather than a symbolic link, with permissions of 600 or stricter. The current directory permissions are 700, and the file permissions are 600.

```sh
chmod 700 $HOME/.config/harbor-secrets
chmod 600 ${HARBOR_FORMAL_CREDENTIAL_FILE}
```

The script uses the file specified above by default. You can explicitly select another file during `prepare`, `run`, or `export` using `--credentials /path/outside/project/credentials.json`. If this argument is omitted, the default path above is still used; it does not fall back to global Codex authentication.

The actual upstream path of the current URL has been verified:

| Protocol | Actual upstream address |
| --- | --- |
| Responses | `https://api.provider.example/v1/responses` |
| Chat Completions | `https://api.provider.example/v1/chat/completions` |
| Anthropic Messages | `https://api.provider.example/v1/messages` |

Enter the service's base URL in the credentials file; do not include the `/responses`, `/messages`, or `/chat/completions` endpoint. The gateway appends the endpoint and avoids duplicating `/v1`. Only HTTP 404/405 routing errors trigger an attempt to add or remove the trailing `/v1`; 401, 403, 429, or 5xx responses do not trigger an automatic URL change.

When replacing the key for the same endpoint address, the new credentials can be read during the next batch of runs. When changing the domain name, model routing, or protocol, use a new experiment directory and rerun prepare/build, because the task network allowlist and routing manifest are determined during preparation. Do not modify the credentials file midway through a batch of runs.

## 3. Model and Client Selection

The `--model` option in the command uses the request alias; the client and protocol are selected by the manifest, so no separate client parameter is required.

| Exact value of `--model` | Client | Upstream protocol | Reasoning settings |
| --- | --- | --- | --- |
| `gpt-6-astra` | Codex | Responses | max |
| `gpt-6.1-sol` | Codex | Responses | max |
| `gpt-6-luna` | Codex | Responses | max |
| `claude-opus-5-5` | Claude Code | Anthropic Messages | max |
| `claude-sonnet-5-5` | Claude Code | Anthropic Messages | max |
| `k3.1-pro` | Codex, converted via LiteLLM | Chat Completions | Client defaults |
| `deepseek-flash` | Codex, converted via LiteLLM | Chat Completions | Client default |
| `qwen3.8-max` | Codex, converted via LiteLLM | Chat Completions | Client default |
| `gemini-4-argon` | Codex | Responses | Client default |

There are currently no `--client`, `--protocol`, `--effort`, or general-purpose timeout command-line arguments. The table above lists combinations that have been verified and recorded in the task manifest. Adding models or changing these settings requires updating the model catalog and creating a new experiment version; configurations and records of completed batches must not be modified.

## 4. View only completed results

The following commands only read the existing state and do not invoke the model.

```sh
cd ${BLENDERArena_ROOT}

# Client compatibility results for 9 models.
.venv/bin/python benchmark/harbor/scripts/provider_lab.py status \
  --experiment benchmark/harbor/experiments/provider-compatibility-20261111-v5 \
  --revision smoke-v2

# Sol's results with concurrency of 4.
.venv/bin/python benchmark/harbor/scripts/provider_lab.py status \
  --experiment benchmark/harbor/experiments/provider-compatibility-20261111-v5 \
  --revision sol-c4-pilot-v1
```

Historical reports remain in the earlier experiment. The names below illustrate English output naming; existing historical reports retain their original names:

```text
benchmark/harbor/experiments/provider-compatibility-20261111-v5/
  REPORT-smoke-v2.md
  REPORT-smoke-v2.json
  REPORT-sol-c4-pilot-v1.md
  REPORT-sol-c4-pilot-v1.json
  RESULTS_EN.md
  RESULTS.json
  EXPORT_VALIDATION.json
```

`report` generates or updates the report for the same batch based on existing logs, without invoking a model:

```sh
.venv/bin/python benchmark/harbor/scripts/provider_lab.py report \
  --experiment benchmark/harbor/experiments/provider-compatibility-20261111-v5 \
  --revision smoke-v2
```

## 5. Reuse the Existing v5 Environment to Launch a New Batch

v5 has already completed prepare/build. When reusing it, run it directly; do not repeat prepare, and there is no need to build again. The commands below generate real API requests; the examples in this document have not been executed automatically.

Launch 4 independent Sol samples, with a total concurrency of 4:

```sh
cd ${BLENDERArena_ROOT}

.venv/bin/python benchmark/harbor/scripts/provider_lab.py run \
  --experiment benchmark/harbor/experiments/provider-compatibility-20261111-v5 \
  --credentials ${HARBOR_FORMAL_CREDENTIAL_FILE} \
  --revision sol-c4-manual-01 \
  --model gpt-6.1-sol \
  --repeat 4 \
  --concurrency 4
```

`sol-c4-manual-01` is an example batch name; an unused name must be selected for actual use. English letters, digits, hyphens, and underscores are allowed. Existing batch names will be rejected, and previous results will not be overwritten.

Test two Claude models, with 2 samples per model and 4 samples in total, at a total concurrency of 2:

```sh
.venv/bin/python benchmark/harbor/scripts/provider_lab.py run \
  --experiment benchmark/harbor/experiments/provider-compatibility-20261111-v5 \
  --revision claude-c2-manual-01 \
  --model claude-opus-5-5 \
  --model claude-sonnet-5-5 \
  --repeat 2 \
  --concurrency 2
```

Omitting `--model` selects all 9 models in the manifest. Parameter meanings:

| Parameter | Meaning |
| --- | --- |
| `--experiment` | Prepared and built experiment directory |
| `--credentials` | Path to a credentials file outside the project; pass the path, not the key itself |
| `--revision` | Unique name for this batch of runs |
| `--model` | Select a model; may be specified multiple times; if omitted, all 9 are selected |
| `--repeat` | Number of independent samples per selected model, default 1 |
| `--concurrency` | Maximum number of samples running concurrently in this batch; default: 2 |

The total sample count is “number of selected models × repeat”. For example, selecting 2 models with repeat set to 3 produces 6 samples in total; concurrency set to 2 means that these 6 samples share two execution slots.

Only one run batch is permitted in the same experiment directory; start the next batch only after the previous batch has finished. Concurrent runs in different experiment directories are additive; the script does not enforce a global limit on total concurrency across all processes using the same provider key. For stepped load testing, run each load level sequentially.

## 6. Background execution, status, and logs

`run` itself creates a background process detached from the current terminal and returns `started`, the process ID, and the experiment path. There is no need to add `nohup` or the shell's `&`. `started: true` only indicates that the background process has started; the task outcome is determined by the final status and evaluation records.

The script will continue processing this batch of tasks, updating the status approximately every 10 seconds. It is not a daemon service that automatically resumes after a restart; if the host, Docker, or process stops, first inspect the records, then use a new batch name to run the remaining tasks.

Check the Sol example batch above:

```sh
.venv/bin/python benchmark/harbor/scripts/provider_lab.py status \
  --experiment benchmark/harbor/experiments/provider-compatibility-20261111-v5 \
  --revision sol-c4-manual-01
```

The status file may not yet have been generated during the first few seconds after startup; check again later. On completion, `phase` typically reads `queue complete`, `counts` provides the numbers of passed/failed cases, and the cases include token usage, result directories, and error types; also check `controller_failures` and `secret_scan_passed`. If the process has exited but the status still does not indicate completion, inspect the console logs and do not treat the batch as completed.

The evidence directory structure is as follows:

```text
experiment-directory/
  RUN-batch-name.json                  Background processes and launch parameters, excluding real keys
  STATUS-batch-name.json               Summary of progress, results, and client tokens
  console-batch-name.log               Launcher and Harbor console logs
  SECRET_SCAN-batch-name.json          Credential scan at the end of this batch
  REPORT-batch-name.md              English report
  REPORT-batch-name.json               Per-request status, usage, and elapsed time
  configs/                        Harbor run configurations without real keys
  jobs/model-name-batch-name[-r001]/random-case-directory/
    result.json                   Harbor final results
    trial.log                     Execution log
    agent/
      input-validation.json       Public input hash verification before model invocation
      trajectory.json             Tool and conversation trajectories
      provider/                   Raw requests, response streams, usage, elapsed time, errors
    artifacts/                    Output files
    verifier/                     Offline validation results
```

All three Chat models retain both the original Chat records and the converted Responses records; the aggregate counts each upstream request only once. Cached input is a category of input usage and is not added again to total input. Usage not received by the client remains unknown and is not filled in as zero. The provider's actual charges are unknown, and client-estimated costs must not be treated as billing amounts.

## 7. Timing and Runtime Constraints

The current fixed settings for synthetic tasks are: a client runtime limit of 600 seconds, a limit of 300 seconds per upstream request, and an offline validation limit of 30 seconds. No additional token, tool-call count, round count, or cost budgets are configured. Parameters automatically generated by native clients according to the protocol are retained in the raw requests, such as the output parameters required by the Messages protocol.

The number of Harbor whole-task retries is 0; the client's own connection recovery behavior is retained and recorded. Reruns of failed items use a new revision, while the old result, logs, trajectories, and token records are retained.

## 8. Create a separate experiment and export it for archival

If a new directory, a complete standalone archive, and a new export package are required, follow the workflow below in order. This example reuses the current v5 client and gateway code; the experiment directory must not already exist.

```sh
cd ${BLENDERArena_ROOT}

provider_lab_experiment='${BLENDERArena_ROOT}/benchmark/harbor/experiments/provider-manual-20261111-01'

.venv/bin/python benchmark/harbor/scripts/provider_lab.py prepare \
  --experiment "$provider_lab_experiment"

.venv/bin/python benchmark/harbor/scripts/provider_lab.py build \
  --experiment "$provider_lab_experiment"

.venv/bin/python benchmark/harbor/scripts/provider_lab.py run \
  --experiment "$provider_lab_experiment" \
  --revision sol-c4-v1 \
  --model gpt-6.1-sol --repeat 4 --concurrency 4
```

prepare generates synthesis tasks corresponding to 9 models; build builds and validates 9 task images. Model selection is determined by run. If the image ID or public input hash does not match, stop without sending a model request.

Execute only after confirming that this batch has finished:

```sh
.venv/bin/python benchmark/harbor/scripts/provider_lab.py status \
  --experiment "$provider_lab_experiment" --revision sol-c4-v1

.venv/bin/python benchmark/harbor/scripts/provider_lab.py report \
  --experiment "$provider_lab_experiment" --revision sol-c4-v1

.venv/bin/python benchmark/harbor/scripts/provider_lab.py export \
  --experiment "$provider_lab_experiment"
```

export only generates a local `export.tar.gz`; it does not upload it. It rejects running or incomplete batches, an existing export archive with the same name, credential matches, authentication files, symbolic links, and uninspected nested archives. The export includes only allowlisted tasks, configurations, results, reports, and non-sensitive manifests. It excludes credential files, global Codex/Claude directories, and image build caches.

The existing v5 directory already contains an export package, which is a fixed snapshot of the results at that time. Subsequent new batches will not automatically be added to this old package, nor can export be used to overwrite it. Use a new experiment directory when a new complete archive is needed.

This workflow reuses the current v5 fixed image tag. If you modify the gateway, client version, or build code, first increment the internal image tag and experiment version; do not overwrite the v5 tag, otherwise the image ID check for older experiments will reject execution.

## 9. Records of completed verification

| Batch | Result |
| --- | --- |
| `smoke-v2` | All 9 models passed; uses real clients and tool calls |
| `sol-c4-pilot-v1` | Sol max, 4 independent samples, concurrency of 4, 4/4 passed; all 16 upstream responses were HTTP 200, and the entire batch took approximately 93.8 seconds |
| Export validation | `passed` in `EXPORT_VALIDATION.json` is true; all 544 archive members passed inspection, and no real keys or authentication files were found |

The above results support proceeding with small-scale concurrency validation; they do not establish conclusions about long-duration capacity limits, image/VLM capabilities, or official benchmark scores.


For integration of the new interface for formal cases and image-assisted evaluation, see the [standalone integration instructions](../provider_formal/README_EN.md). The real-VLM comparison has passed; the first formal trial run was halted before inference by the hash guard because the prepared formal baseline had changed from 190 entries to 210 entries, and no new formal solving scores were produced. The original synthetic-interface experiments and export packages remain unchanged.
