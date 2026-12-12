# 七道 LOD V3：题目与 general evaluator 替换包

日期：2026-11-17。输入修订为 `lod-general-v3`，evaluator 修订为 `lod-use-scale-v3.0`。

本包包含七道完整题目、源素材、参考图、可执行 evaluator、固定依赖、运行适配器与验证记录。七题使用同一套 general rubric，只在源素材、三角面预算和交付接口上不同；没有逐题的小部件保留清单或旧局部几何探针。

这是已经通过程序控制测试的可运行首版；阈值尚未经过有经验制作者的盲评标定，`ranking_eligible=false`。请将它作为独立新版使用，不把旧 evaluator 的成绩改名搬入新版。

## 题目与替换关系

| 替换的 V2 题号 | 新题号 | 素材 | LOD1 上限 | LOD2 上限 |
|---|---|---|---:|---:|
| GEO-LOD-01-V2 | GEO-LOD-01-V3 | 树木 | 12,000 | 500 |
| GEO-LOD-02-V2 | GEO-LOD-02-V3 | 发电机 | 2,500 | 450 |
| GEO-LOD-03-V2 | GEO-LOD-03-V3 | 游戏机 | 17,500 | 5,000 |
| GEO-LOD-04-V2 | GEO-LOD-04-V3 | 编织篮 | 9,000 | 1,200 |
| GEO-LOD-05-V2 | GEO-LOD-05-V3 | 轮椅 | 9,000 | 2,200 |
| GEO-LOD-06-V2 | GEO-LOD-06-V3 | 起重机 | 28,000 | 4,000 |
| LOD-Worklight-01-V2 | LOD-Worklight-01-V3 | 工作灯 | 4,000 | 1,200 |

预算单位是最终渲染几何的三角面，包含修改器与实例。原始无版本号题目也属于各行的历史前身，机器替换关系见 `REPLACEMENTS.csv`。

## 交接时从哪里看

- `TASKS_CN.md`：七题题面入口和交付接口。
- `tasks/<case_key>/instruction.md`：实际英文题面，和对应公开目录中的副本一致。
- `tasks/<case_key>/environment/public/`：提供给求解 agent 的全部输入。
- `tasks/<case_key>/tests/`：出题侧 evaluator、私有配置和隔离评分桥接器。
- `EVALUATOR_CN.md`：评分实现、权重、错误与有效性语义。
- `TASKS.json`：新题身份、镜像、相对路径与完整文件哈希。
- `validation/`：程序控制、七题数值回放、发电机完整评分回放的验证证据。
- `SHA256SUMS.json`：整包文件哈希，不包含该清单自身。

本包整体属于出题侧交接资料。给求解 agent 的内容是每题的公开目录和题面；私有配置、evaluator、分数证据与本说明不属于输入。公开题面没有精确视角、像素尺度、阈值、评分权重或指定小部件检查项。旧 `production_spec.md` 已移除。源 `.blend` 的原始对象名与自定义属性没有整体清理，工作灯原有的 `production_region` 标注仍在；这些标注不被新版评分逻辑用作部件探针。

## 如何替换

1. 将本包 `tasks/` 中七个目录作为新的 V3 任务加入任务存储。保留原 V2 目录和成绩。
2. 按 `REPLACEMENTS.csv` 将当前运行名单中的对应旧题换成新题号、新目录、新镜像；题面、公开输入、`tests/` 和 `task.toml` 必须整套更换。
3. 保留 `task.toml` 的 `lod_general_verifier:GeneralLODVerifier`。将 `runtime/shared` 及所附 runtime 包加入运行器的模块路径，使用单独 verifier 容器和受信任的 VLM 网关。
4. 为实际运行位置生成绑定清单。`prepare_runtime.py` 只生成配置和复制适配器，不启动求解或裁判请求：

   ```bash
   python3 prepare_runtime.py \
     --run-root /absolute/path/to/new-lod-v3-run \
     --credential-file /absolute/path/to/provider.json
   ```

   `ENVIRONMENT.json` 给出运行器应设置的环境变量；`MANIFEST.json` 和 `bindings/external/MANIFEST.json` 已绑定实际 V3 目录与镜像。现有调度器须使用新绑定，不能继续使用固定指向 V2 的旧 manifest。受信任网关的上游凭据只存在于运行器和 sidecar，verifier 只获得一次性的 loopback token。
5. 新结果同时记录 `question_id`、`input_revision`、`evaluator_version`、profile 和代码哈希。不要覆盖旧分数或宣称本轮重新运行了 solver。

本次生成的是供交接替换的独立发布包；未修改正式任务索引、当前选题名单或历史结果。

## 运行依赖和入口

七个镜像名见 `TASKS.json`，当前主机上都已构建并验证。镜像以现有对应的 `blenderarena-object-continuation:unified-v2-*` 为基础，使用 Blender 5.1.1；安装固定的 `flip-evaluator==1.7` 和 `OpenEXR==3.4.4`。所需 CPython 3.10 Linux wheels 已随各题 environment 提供。ZIP 不包含 Docker 镜像本体或模型服务凭据；异机使用需要对应基础镜像和现有 Harbor Python 环境。

在已有基础镜像的主机上，可逐题运行：

```bash
docker build -t <TASKS.json 中的 image> tasks/<case_key>/environment
```

独立 evaluator 的五个必要参数为：

```text
python3 tests/upstream/verify.py \
  --public <该题 environment/public> \
  --private <该题 tests/fixture/private> \
  --candidate <收集的 output 根目录> \
  --output <evaluation.json 路径> \
  --blender /usr/local/bin/blender
```

完整评分由隔离网关提供视觉裁判服务；不能把上游服务密钥直接传给不受信任的 verifier。加入 `--diagnostic-only` 可离线运行数值诊断，正常有效样本返回 `score=null,status=diagnostic_only`，不会把缺少语义分的结果冒充完整分数。入口和私有配置需要在上述镜像内部运行，不能假设宿主 Python 已安装图像与 EXR 依赖。

GEO 六题收集后的候选根目录应包含 `result/LOD1.blend`、`result/LOD2.blend`。工作灯候选根目录应包含 `worklight_lods.blend`。`GeneralLODVerifier` 负责将 GEO 工作区真实 `result/` artifact 完整转运到 verifier 的候选根目录，并校验重复副本是否冲突。

## 已验证范围与尚未完成的标定

验证记录以 `validation/SUMMARY.json` 为准。已完成数值/协议控制测试、七题源自比较、等效合并和透明覆盖控制、七题已有工具产物数值回放、异常提交与基础设施错误区分，以及发电机包含三次 high thinking 视觉裁判的完整隔离回放。未重新运行任何求解 agent。

其余六题尚未进行新版三次视觉裁判的完整总分回放；数值诊断不能当作完整总分。尚无专家参考解和人工盲评标定，也没有重新证明全部任务在新标准下的最强工具分都低于 50。若工具在正常尺度下效果良好，应按可见质量给分，之后再通过题目预算或选题调整区分度。树木 LOD2 的 500 面仍是此前认可的预算。
