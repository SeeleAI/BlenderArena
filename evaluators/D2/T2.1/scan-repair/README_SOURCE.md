# Scan Repair V3 aggregation and locking

The historical .2 protocol aggregates three valid independent Sol judgments. If any pair differs by at most 10 total points and at most 5 points on each of four components, use the median total. Otherwise use the arithmetic mean. Keep the stability warning, all three judgments, component scores and aggregation method. Use the real judgment closest to the mean for the explanation without implying consensus.

The combined score is 0.5D + 0.5V. Two votes for a major issue of the same type in the same region cap it at 59. Missing, failed, invalid or insufficient judgments leave the score unset. Do not average a subset. The original protocol used six images, low reasoning effort and a 2,048-token output budget.

The original 21-case migration reused 217 valid judgments for 73 readable submissions. Only two HTTP 502 slots were eligible for recovery, with up to two transport or format attempts per slot and a five-call concurrency limit. It preserved earlier runs, solver results, renders and task inputs. The original preparation, execution and finalization receipts describe that migration. The public benchmark includes ten T2.1 cases.

The November 24 lock repair supports read-only verifier mounts. The provider tries the shared lock directory, then BLENDERARENA_SCAN_REPAIR_LOCK_DIR or /tmp/blenderarena-scan-repair-v3-provider. It leaves scoring rules and request content unchanged.
