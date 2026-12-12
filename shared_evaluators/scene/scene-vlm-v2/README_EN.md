# Scene VLM v2

Versioned evaluation-only runtime for the formal Scene SS cases. Formal prompts, assets, rubrics and solver images are unchanged. The shared Harbor runner, host admission policy and network allocator are reused.

The diagnostic client reproduces the historical Codex judge while the gateway logs each local policy rejection with its specific field and reason. The default client sends the validated five PNG images and every original rubric description to gpt-6.1-sol at max effort, and validates a complete list of binary decisions. It uses the existing provisional auxiliary score and never opens a ranking. No token, tool, turn, request-count or cost cap is configured.

Only a case reference and its four trusted rendered PNGs are copied into the image review context. Original .blend artifacts, private fixtures, GT and original evaluators remain outside that context. Every archived source and generated review task is bound by hashes, and old trial records are preserved.

Use benchmark/harbor/harborctl plan/run with --dataset scene, --case, --model, --concurrency and --rejudge-trial. --diagnostic-vlm selects the historical client for diagnosis only. The common controller creates independent evidence and REJUDGE_RESULTS.json. This directory has its own sealed SHA256 manifest.
