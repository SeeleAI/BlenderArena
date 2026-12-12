# English package runner snapshot

This adapter snapshot serves the 57-case English Luna experiment. Read [the active experiment instructions](../../README_EN.md) for the fixed settings, completed checks, and dedicated launch command.

The solver is `gpt-6-luna` through Codex 0.166.0. The visual judge is `gpt-6.1-sol`. Both use `max` reasoning and Responses. Concurrency is fixed at 12. Solving and post-submission evaluation each have a 7199-second timeout; no token, tool-call, turn, or cost budget is configured.

The task mix is 8 editing, 12 single-image reconstruction, 12 multi-view reconstruction, and 25 text-to-3D cases. Original archives and source extraction remain unchanged. The localized task tree records separate public, private, and evaluator hashes.

A solver image contains only its own public input. Private fixtures, GT, evaluator code, scoring weights, core flags, deterministic measurements, and metadata remain on the trusted post-submission side. The visual judge runs in a separate image and receives actual PNGs, the English public task, and permitted observable criteria. It does not receive private GT scenes, geometry scores, scoring weights, or core flags.

Single-image and multi-view tasks retain 85% geometry and 15% visual scoring. Editing and text-to-3D retain 25% geometry and 75% visual scoring. The visual component requires three serial valid votes, uses the median per criterion, and applies the unchanged author aggregator. Provider or rendering errors remain unknown rather than becoming artificial zero scores.

All four offline controls passed without model requests. A separate trusted-reference visual control passed all three HTTP requests and aggregation. It is excluded from solver results and solver token totals. The fresh Luna solver queue had not started when this snapshot was frozen; current runtime state lives in the experiment root.

This experiment preserves previous Sol, Astra, and Luna v1 records. It does not reuse earlier model submissions. New jobs have a `luna-en-` prefix, and reports use English status values and `PROGRESS.md`.

Only the external credential path is stored in the manifest. Keys never enter images or public inputs. Request logs retain sanitized requests, upstream responses, HTTP status, elapsed time, image hashes, and usage. Credential scanning is required before any export. This snapshot does not publish to Harbor Hub or open rankings.
