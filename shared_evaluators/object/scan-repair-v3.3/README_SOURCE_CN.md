# Scan Repair V3：分歧时采用三轮平均分

用户授权：“这两个重试 然后不满足一致就取平均分”。版本为
`scan-repair-v3-sol3-20261117.2`，与 `.1` 分开保存。

三轮独立 Sol 判断均有效时，有一致对则取三轮总分中位数；没有一致对则取三轮总分算术平均。
一致对仍要求总分差不超过 10、四项各自差不超过 5。采用平均分时保留 stability_warning、
逐项分数、三份原判断和采用的聚合方式；说明只引用一份最接近平均分的真实判断，不伪称它是平均后的共识。

综合分仍为 0.5D + 0.5V，同区域同类型重大问题两票时仍封顶 59。
缺失、故障、证据不足、判断自身不合法仍保留空值；不会只平均可用的部分轮次。
rubric、模型、提示词、六张图片、low 推理和 2048 输出预算保持。

已有 73 份可读取成品统一采用本版本重新聚合，复用 217 个有效判断。
只为两个剩余 502 slot 各开启一轮新授权网络恢复，每个 slot 最多两次网络/格式尝试。
不重跑 solver，不重新渲染，不重抽有效判断。VLM 跨进程并发上限 5。

部署只更新 21 道 Scan Repair 任务的 evaluator 代码及版本元数据。
新专用 runtime 为 `runtime_high_v2/scan_repair_v3_mean_fallback`；旧 runtime、封存 release、
历史批次及 `.1` 成绩保留。题面、公开输入、私有参考和其他任务不改写。

执行顺序为 prepare.py、run.py、finalize.py。finalize 执行逻辑回归、证据与请求审计、
正式部署、追加发布、原版本保留核验、21 项原生 catalog 绑定和封存。
已开始或已发布的批次不得盲目重跑，先读取 EXECUTION / PUBLICATION / FINAL_VERIFICATION 收据。


## 2026-11-24 evaluator lock repair

隔离 verifier clone 中，`/benchmark` 可能是只读挂载，原 provider slot 目录无法创建。新版先尝试共享锁目录；写入检查失败时改用 `BLENDERARENA_SCAN_REPAIR_LOCK_DIR` 或 `/tmp/blenderarena-scan-repair-v3-provider`。评分规则、权重和模型请求内容与 v2 一致。
