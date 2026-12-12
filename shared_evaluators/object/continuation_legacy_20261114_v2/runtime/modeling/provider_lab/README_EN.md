# Independent Credentials and Multi-Protocol Client Experiments

This is a translated archival integration note. Use [the English Luna experiment instructions](../../README_EN.md) for the active queue.

For step-by-step procedures and copyable commands, see [New Interface Usage Instructions (archived 2026-11-11)](USAGE_EN_20261111.md).

This is an API and client compatibility experiment, not an official benchmark, and no rankings are available. The experiment uses actual Codex 0.166.0 and Claude Code 2.1.316 to execute public file read/write and SHA256 computation tasks in the Harbor Docker environment.

Current credentials are read only from `${HARBOR_FORMAL_CREDENTIAL_FILE}`. This file is outside the project and must be a regular file owned by the current user, with permissions of 600 or stricter; the current `~/.codex/auth.json` is not read, and there is no fallback to an old key in the environment. The JSON fields in the credentials file are `base_url` and `api_key`.

The model list is a non-sensitive configuration stored in `MODELS.json` in the experiment directory:

| Requested model name | Client | Upstream protocol | Integration method |
| --- | --- | --- | --- |
| gpt-6-astra | Codex | Responses | Original protocol forwarding, reasoning effort max |
| gpt-6.1-sol | Codex | Responses | Original protocol forwarding, reasoning effort max |
| gpt-6-luna | Codex | Responses | Forward using the original protocol, reasoning effort max |
| claude-opus-5-5 | Claude Code | Anthropic Messages | Native protocol forwarding, reasoning effort max |
| claude-sonnet-5-5 | Claude Code | Anthropic Messages | Original-protocol forwarding, reasoning effort max |
| k3.1-pro | Codex | Chat Completions | Explicit LiteLLM conversion; reasoning uses the client default |
| deepseek-flash | Codex | Chat Completions | Explicit conversion by LiteLLM; reasoning uses the client's default settings |
| qwen3.8-max | Codex | Chat Completions | Explicit conversion via LiteLLM; reasoning uses client defaults |
| gemini-4-argon | Codex | Responses | Forwarded using the original protocol; reasoning uses client defaults |

Models declared to support Responses are first validated with Codex; models declared to support Messages are first validated with Claude Code. No Cartesian product of all models and both clients was tested, and models supporting only Chat Completions were not mislabeled as supporting native Responses.

The model alias in the request must exactly match the manifest. The gateway must not substitute another model, reduce reasoning effort, or switch accounts; errors must be preserved when incompatibilities occur. For other models whose support for max has not been confirmed, the manifest explicitly uses the client default and does not describe it as max.

## Credentials and Network Isolation

Each experiment runs as an independent process. The gateway for each trial listens only on the container's `127.0.0.1:8765` and does not publish a host port. The actual upstream credentials are read by the host and passed to the gateway through a temporary file; the gateway deletes the temporary file immediately after reading it. The client holds only a single-use local token and cannot obtain the actual upstream key through its own authentication environment variables.

The Docker build context contains only the specified client binaries, gateway, and supporting code, with no credential files or build-time key. The public task inputs are random numbers and a nonce; they contain none of the formal benchmark's private, GT, metadata, or original evaluator. The verifier checks the computation results in an independent offline environment and cannot call a model.

The currently active version is `provider-compatibility-20261111-v5`. Each model's public input uses a source filename containing its SHA256 hash, and a separate task image is built for each model; after the build completes, the input inside the image is checked, and the input inside the container is checked again before execution. If the image ID or public input hash does not match, execution stops without invoking the model. The Docker COPY cache and optional MCP dependency issues discovered in v4 are preserved separately in `DIAGNOSIS-smoke-v1.json` in the original experiment; the original logs and results are not overwritten.

Retain Harbor's network allowlist of exact domain names. Docker's restricted networking on this server requires the host to add DNS resolution records for target domains; the new entry point reuses the same-domain fix in `network_dns.py` and records telemetry without permitting any other destination hosts.

URLs retain the configured path prefix. Responses and Chat Completions typically use `/v1/responses` and `/v1/chat/completions`; the local base URL for Claude Code does not include `/v1`, and its client generates `/v1/messages`. The gateway does not add `/v1` again when forwarding requests upstream. Only HTTP 404/405 routing failures trigger an attempt to add or remove a trailing `/v1`; authentication failures, rate limiting, server errors, and response streams that have already started do not trigger retries with a different URL.

## Execution and Evidence

The script is `benchmark/harbor/scripts/provider_lab.py`. Execute prepare first, then build, and finally run; build prebuilds and validates all 9 task images. Repeated prepare operations, reuse of a result directory with the same name, or overlapping runs of different batches within the same experiment will be rejected. Use `--experiment` to specify the experiment directory.

```sh
.venv/bin/python benchmark/harbor/scripts/provider_lab.py prepare
.venv/bin/python benchmark/harbor/scripts/provider_lab.py build
.venv/bin/python benchmark/harbor/scripts/provider_lab.py run --revision smoke-v1 --concurrency 2
.venv/bin/python benchmark/harbor/scripts/provider_lab.py status --revision smoke-v1
.venv/bin/python benchmark/harbor/scripts/provider_lab.py report --revision smoke-v1
```

`--concurrency` is the number of model cases running simultaneously across the entire worker; all models share a single concurrency pool. It is not a concurrency multiplier applied separately to each model. The current first round checks only client compatibility and does not provide enough samples to support the conclusion that “the stable capacity is 2.” Before increasing concurrency for formal cases, testing is still needed for long contexts, image requests, sustained load, and host resources.

`--model` may be specified multiple times, and `--repeat` is the number of independent trial runs for each selected model, with a separate Harbor Job and trace for each run. Example: the following command runs 4 independent trials for Sol, with at most 4 tasks running concurrently across the entire batch; the command itself runs in the background, detached from the current terminal.

```sh
.venv/bin/python benchmark/harbor/scripts/provider_lab.py run \
  --revision sol-c4-pilot-v1 --model gpt-6.1-sol --repeat 4 --concurrency 4
```

These public synthetic inputs repeatedly use the same model and may hit the prompt cache, so they are suitable only for short-term capacity probing. Sustained load testing should proceed through concurrency levels of 1, 2, 4, 8, and so on, increasing the sample count at each level and monitoring rate limiting, timeouts, time to first byte, and throughput; the number of successful requests in a single short trial run must not be treated as a guarantee of sustained capacity. All models share one key, and the provider may impose separate limits per model and per account, so the measured limits for individual models cannot be directly added together.

Each real-client trial run is configured with only a 600-second lifetime; each individual upstream request is configured with a 300-second wall-clock timeout. No token, tool-call, turn-count, or cost budgets are added to the runtime configuration. Fields automatically selected by native clients according to their protocols are recorded verbatim in the request logs, such as the output parameters required by the Messages protocol; these are not budget settings added by this experiment.

Logs include actual CLI output, Harbor result, traces, requested model names, native upstream requests and SSE, converted SSE, usage returned in responses, elapsed time, and errors. Usage remains unknown for failed requests that did not return usage. Converted events and native Chat events are two records of the same invocation; their token counts must not be added together. `report` generates Chinese-language tables and per-request JSON, including actual HTTP status, time to first byte, and raw usage; cached input is not added to input tokens a second time. The provider's actual billed amount is unknown; client-estimated costs are not treated as amounts actually paid.

Keep the client's reconnection behavior unchanged; disable Harbor's automatic retries of the entire task to prevent failed trials from being automatically overwritten. Use a new revision for each new rerun. Passing the tool task indicates only that this interface chain can complete this synthetic task; it does not indicate capability on formal cases, VLM capability, or sustained concurrency capacity.

## Export and Upload

`export` is the controlled packaging entry point and **does not perform uploads**:

```sh
.venv/bin/python benchmark/harbor/scripts/provider_lab.py export
```

Export is refused if any batch is running or lacks a final status; a file lock prevents export from overlapping with a new trial run. Inspect all experimental files before packaging, and stop if any actual key, authentication filename, or symbolic link is found. Nested archives are not automatically allowed through, to prevent compressed contents from bypassing plaintext scanning. Packaging uses file bytes that are reverified after being read. Only explicitly listed tasks, configurations, results, and non-sensitive manifests may be included in the export package; host credential directories, global Codex/Claude settings, and image build caches are excluded from the upload manifest. Original credential files must always remain outside the project; do not replace this entry point with an approach that packages the entire home directory.

Offline regression run: `.venv/bin/python benchmark/harbor/scripts/test_provider_lab.py`. Tests cover prevention of credential fallback, permission constraints, cross-read-chunk leakage detection, URL routing, streaming tool calls, usage, no retries on authentication errors, real LiteLLM streaming tool round trips, mutually exclusive exports, and blocking nested archives.
