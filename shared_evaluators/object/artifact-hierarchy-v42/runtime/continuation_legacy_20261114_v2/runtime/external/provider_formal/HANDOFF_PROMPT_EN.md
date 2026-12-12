# Harbor Run Handoff Instructions for Other AIs

This is a translated archival handoff. For this snapshot, use [the English Luna instructions](../../README_EN.md) and the dedicated launcher.

After replacing the execution scope, model, and concurrency values in the square brackets below, this can be given directly to an AI that can access this server. Provide credentials only as file paths, not as the actual secret contents.

Current implementation boundaries: both the solver side and the L3-3D-03 VLM side of `scripts/provider_formal.py` are fixed to `gpt-6.1-sol` / `max`; there is no generic `--model` parameter. To select a different solver model, configure the solver model and VLM model separately in a new, independent adapter version, while retaining the fixed VLM settings. Although `scripts/provider_lab.py` supports multiple models, its existing tasks are synthetic compatibility checks; their results cannot substitute for official case scores.

---

Please actually execute the following Harbor cases in `${BLENDERArena_ROOT}`, run them in the background after completing the preflight checks, and save detailed results:

- Task scope: [Enter the task name or task list]
- Case selection: [Enter an explicit list of cases, or “randomly select N cases per task”; when selecting randomly, save the random seed and the actual list]
- Exact request name of the solver model: [e.g., gpt-6.1-sol]
- Solver reasoning effort: [e.g., max; for other models, use the setting I explicitly specify and have verified as supported]
- Concurrency for this batch: [enter the count; use 1 initially if unspecified]

**Interfaces and Models**

1. Both the solver and the VLM evaluator must read `base_url` and `api_key` exclusively from `${HARBOR_FORMAL_CREDENTIAL_FILE}`, using the file's current values as authoritative. Do not read or fall back to the global authentication credentials of the current interactive Codex or Claude Code sessions, and do not modify their global configurations.
2. The solver side must use the exact model name I specified above and select the client and protocol according to the model routing already validated in the project. Do not substitute another model, remove the alias suffix, or reduce the reasoning intensity I specified without authorization.
3. All evaluations requiring a VLM use the endpoint and key from the same external credentials. The exact model name is fixed at `gpt-6.1-sol`, the reasoning effort is fixed at `max`, and the Responses protocol is used. Even if the solver model is changed to another model, the VLM must retain these settings. `max` is a reasoning parameter, not part of the model name.
4. The actual request configurations on the solver side and the evaluation side must be verified separately. Changing only the solver model's endpoint does not constitute completed VLM integration; do not revert to the old evaluation account.

**Check Existing Entry Points First**

5. First read `frozen-code/provider_formal/README_EN.md` and `frozen-code/provider_lab/USAGE_EN_20261111.md`, then inspect the actual launchers, registry, and evaluation adapters for the selected tasks.
6. The current `benchmark/harbor/scripts/provider_formal.py` supports only Sol / max on the solver side and has no generic `--model` parameter. If I specify another solver model, create a separate adapted version, configure the solver model and VLM model separately, and perform a small number of validation runs for the corresponding protocol. Do not globally replace the shared `MODEL` constant or modify old experiments. Do not substitute synthetic problems from `provider_lab.py` for the formal cases I specify.
7. If a third-party task is selected, retain its separate directory and registry, inspect the VLM calls actually used by that task, and do not mix it into the in-house formal task set. Preserve each problem's original scoring rules; the existing auxiliary VLM for L3-3D-03 outputs “yes/no”, while other tasks must follow their own scoring specifications. Do not indiscriminately impose L3's twelve-image and binary evaluation rules on all tasks.

**Baseline, Isolation, and Inspection**

8. Verify the current official index, registry, task release version, and file hashes, and create a completely new experimental snapshot from the current official versions that can be verified in this run and are mutually consistent. The previous experiment stopped because the index changed from 190 entries to 210 entries; do not directly reuse the old snapshot, and do not treat either 190 or 210 as a permanently fixed current count. The new `--expected-case-count` must come from the verified baseline and must not be supplied merely to bypass the check. If versions or hashes cannot be verified, or if they change after preflight checks, stop and report the issue. Do not overwrite the official directory or modify the old snapshot's hashes to force the checks to pass.
9. Prepare the tasks and images in a new, separate experiment directory, and verify the hashes of the public files inside the images. The solving model may access only the corresponding case's `public/`, tools required for normal operation, and its own output; it must not access `private/`, GT, evaluator, construction metadata, other cases, or host credentials.
10. Keep the private standards, GT, and original evaluators on the isolated post-submission evaluation side. The VLM uses images generated by the evaluation side and the evaluation instructions permitted for that problem, without exposing the original private scenes, construction records, or answer files. Verify that actual requests contain image pixels; do not infer successful integration solely from image paths or text stating that images have been read. Retain the original geometry-based and rule-based scoring, with the VLM serving as the independent auxiliary result specified for that problem.

**Execution and Logging**

11. Set separate time limits of no more than 7199 seconds for the solving phase and each individual VLM evaluation phase; waiting and reconnection time count toward the corresponding phase. Apart from time, impose no additional budgets for tokens, tool-call counts, interaction rounds, or cost; parameters required by the protocol in use are handled according to the validated adapter and recorded accurately.
12. First perform a preflight check without a model, then validate the integration using a small number of real cases. After confirming that the endpoint address, model, reasoning effort, images, and scoring in actual requests all work correctly, proceed directly in the background with the list already selected for this run. Do not expand to the unauthorized full set of tasks. When solving and VLM use the same provider account, coordinate their concurrent usage to avoid an unaccounted-for increase in concurrency.
13. Background execution must be able to continue after the current chat ends and keep updating the status file; the status must also explicitly record any abnormal controller exit. Preserve all existing `result.json` files, logs, traces, and token records unchanged, and use new identifiers for reruns of failed attempts. Do not aggregate old scores with results from new models or new versions.
14. Save each case's version, image ID, input hash, submission artifacts, scoring details, VLM answers, client logs, traces, sanitized requests and responses, HTTP errors, elapsed time, and usage actually returned by the provider, including input/output/cache/reasoning tokens. Do not double-count usage categories when summing; keep missing usage unknown. Distinguish model non-completion, infrastructure failure, evaluation failure, and genuinely low scores; API failures must not be represented as a VLM “no” or a zero score.
15. Upon completion, generate per-case reports in Chinese and summaries for each task, detailing scores, usage, elapsed time, anomalies, and reruns, and provide the result paths.

**Credential Protection**

16. Keep the key file outside the project, do not print its contents, and do not write real keys into command lines, project files, images, persistent environment configurations, logs, traces, or export packages. Continue using the existing temporary local tokens and isolated forwarding mechanism, and scan for real-key leaks before output or export. Publishing to Harbor Hub or opening the rankings to the public is prohibited.

Proceed directly with the already authorized preparation, adaptation, checks, and background execution of the selected cases rather than stopping at a description of the plan; if a version/hash mismatch occurs or required model information is missing, report the specific cause of the blockage.

---

See the model table in `provider_lab/USAGE_EN_20261111.md` for exact model names and verified protocols. For example, Sol is `gpt-6.1-sol`, and Claude Opus is `claude-opus-5-5`. When the latter is used as the solver model, the VLM remains fixed at `gpt-6.1-sol` / `max`.
