# 评测器版本来源

本发布包按 Domain、Track 和任务目录收录 202 道 Harbor 任务。逐题的 evaluator 版本和入口见 [metadata/tasks.csv](../metadata/tasks.csv) 与 [metadata/task-index.json](../metadata/task-index.json)。`metadata/tasks.csv` 面向使用者列出题目和评测器版本，`metadata/task-index.json` 由运行工具读取，用于将题名解析到任务路径和 verifier。

本包的评测运行时由 [evaluator-runtime.json](../tools/config/evaluator-runtime.json) 统一管理。该文件记录 Harbor 版本，以及各共享 verifier 对应的实现和接入方式。绑定器据此生成 Harbor 配置，并在运行目录的绑定回执中记录本次采用的实现。

## 当前选择的主要发布

| 任务范围 | 纳入的 evaluator 版本或修订 | 任务数 |
| --- | --- | ---: |
| Assembly | `assembly_v21_continuous_geometry_review` | 11 |
| Artifact Hierarchy | `artifact-hierarchy-v42`，含其锁定的 LOD 和 PBR runtime | 7 |
| LOD | `lod-use-scale-v3.0` | 4 |
| NC | `nc-fixed-camera-v39`，含 NC-03 变体定位修复 | 11 |
| Scan Repair | `scan-repair-v3-sol3-20261117.3` | 10 |
| Character | `shared-character-deform-v3` 与统一任务清单 verifier | 72 |
| T7.2 视觉与变形质量诊断 | `t72-visibility-repair-20261204`，`l009-visual-report-visible-f1-v4` | 10 |
| Scene | 当前 14 个任务包与 Scene verifier 修复 | 14 |
| UVR-08 Robot | Separate XYZ 节点兼容修复 | 1 |
| 其余任务 | 逐题 task-local evaluator 与 fixture | 62 |

`metadata/tasks.csv` 和 `metadata/task-index.json` 是逐题版本索引。扩展消融共同使用的 154 道任务由 [metadata/ablation-tasks.csv](../metadata/ablation-tasks.csv) 标出。当前任务路径由 `task_directory` 记录，`tools/bind_harbor.py` 会为每次运行生成本机路径。

## 修复与复核范围

- NC-03 的变体定位兼容 `variant_parameters.variants[role][A/B].module_object`。
- Scan Repair 采用发布版 3.3 的锁目录回退和 Harbor 无效交付处理。
- Character verifier 在集合索引无法匹配时读取题目清单，并校验公开输入哈希。
- T7.2 统一发布四视图，共 520 张图。此前证据不足的六个组合经姿态修订后纳入计分。十题走 Harbor 默认 verifier 的本地评分入口。
- Scene verifier 包含日志目录权限规范化和宿主写入探测。
- PBR 与 package 视觉评审 runtime 使用与发布 verifier 对齐的推理 effort。
- UVR-08 Robot 包含消融复评中验证的 Separate XYZ 节点兼容修复。

