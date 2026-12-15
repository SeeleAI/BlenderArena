<div align="center">

<h1>BlenderArena: A Professional-Pipeline Benchmark for 3D Agents</h1>

<p>
  <a href="https://www.seeles.ai/research/blender-arena"><img src="https://img.shields.io/badge/官网与榜单-Interactive%20Demos-E87D0D?style=for-the-badge" alt="官网与榜单" /></a>
  <a href="https://huggingface.co/datasets/SEELE-AI/BlenderArena"><img src="https://img.shields.io/badge/Hugging%20Face-202%20Tasks%20数据集-FFD21E?style=for-the-badge&logo=huggingface&logoColor=000" alt="Hugging Face 数据集" /></a>
  <a href="https://arxiv.org/abs/2612.19785"><img src="https://img.shields.io/badge/技术报告-arXiv%3A2612.19785-B31B1B?style=for-the-badge&logo=arxiv&logoColor=white" alt="arXiv:2612.19785" /></a>
  <img src="https://img.shields.io/badge/Blender-5.1.2-EA7600?style=for-the-badge&logo=blender&logoColor=white" alt="Blender 5.1.2" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache%202.0%20%7C%20CC%20BY%204.0-2563EB?style=for-the-badge" alt="License" /></a>
  <a href="README.md"><img src="https://img.shields.io/badge/Docs-English-0F766E?style=for-the-badge" alt="English" /></a>
</p>

<p>
  <strong>面向真实 3D 生产管线的专业基准：包含 7 个 Domain、20 个 Track、202 道基于 Blender 5.1.2 容器的端到端交付任务，仅基于最终交付物严格验收。</strong>
</p>

<img src="docs/assets/teaser.jpg" width="100%" alt="BlenderArena 任务总览与模型能力雷达图" />

</div>

---

## 最新动态

- **[2026-12]** 正式开源 **BlenderArena v1.0**：
  - 本仓库开源全部 Harbor 绑定代码、按领域与赛道组织的评测器、镜像构建定义与计分工具（[`Apache-2.0`](LICENSE)）。
  - 全部 **202 道 Harbor 任务包**（约 7.2 GB）托管在 Hugging Face（[`SEELE-AI/BlenderArena`](https://huggingface.co/datasets/SEELE-AI/BlenderArena)，原创任务与资产采用 [`CC BY 4.0`](NOTICE)）。

---

## 前沿模型榜单快照

全部模型均通过统一 Codex CLI + Harbor 框架在 `max` 推理深度、temperature `1` 与单题 2 小时墙钟限时下评测（共 1,414 次运行）。完整 20-Track 分项成绩与可视化轨迹请访问 [交互式排行榜](https://www.seeles.ai/research/blender-arena#leaderboard)。

| 排名 | 模型 | 提供方 | 有效题数 | Micro ↑ | Track-Macro ↑ | 优势领域 |
| :---: | :--- | :--- | :---: | :---: | :---: | :--- |
| 🥇 **1** | **GPT-6 Astra** | OpenAI | 200 / 202 | **70.7** | **71.2** | D1 建模 (84.9) · D3 材质与UV (81.0) |
| 🥈 **2** | **Gemini 4 Argon** | Google | 201 / 202 | 67.8 | 68.5 | **D5 绑定与蒙皮 (83.9)** · D1 建模 (80.1) |
| 🥉 **3** | **GPT-6.1 Sol** | OpenAI | 201 / 202 | 65.2 | 65.6 | D1 建模 (82.9) · D3 材质与UV (73.7) |
| **4** | **Claude Opus 5.5** | Anthropic | 200 / 202 | 58.0 | 59.0 | T4.2 场景布局 (93.1) · T2.4 重拓扑LOD (79.5) |
| **5** | **DeepSeek 4.1 Flash** | DeepSeek | 197 / 202 | 49.5 | 50.7 | T1.4 形状编辑 (84.9) · T7.1 资产标准化 (80.9) |
| **6** | **Claude Sonnet 5.5** | Anthropic | 200 / 202 | 48.0 | 49.1 | T6.1 动作重定向 (34.3) |
| **7** | **GPT-6 Luna** | OpenAI | 197 / 202 | 43.5 | 45.4 | T1.4 形状编辑 (88.5) |

---

## 任务分类体系（7 Domains · 20 Tracks · 202 Tasks）

| ID | 领域 (Domain) | 题数 | 下属子赛道 (Tracks) |
| :---: | :--- | :---: | :--- |
| **D1** | **3D Modeling & Reconstruction** | 42 | T1.1 文本建模 (11)、T1.2 单图重建 (12)、T1.3 多视角重建 (11)、T1.4 形状编辑 (8) |
| **D2** | **Mesh Repair & Optimization** | 38 | T2.1 扫描清理 (10)、T2.2 拓扑修复 (10)、T2.3 保拓扑表面修复 (10)、T2.4 重拓扑与LOD (8) |
| **D3** | **Surface, UV & LookDev** | 20 | T3.1 UV 展开与排布 (11)、T3.2 PBR 材质与着色 (9) |
| **D4** | **Spatial Assembly & Layout** | 19 | T4.1 刚体部件装配 (11)、T4.2 关系型场景布局 (8) |
| **D5** | **Character Rigging & Skinning** | 30 | T5.1 骨骼装配 (10)、T5.2 蒙皮权重 (10)、T5.3 端到端变形绑定 (10) |
| **D6** | **Animation & Motion Integration** | 32 | T6.1 跨骨骼动作重定向 (12)、T6.2 动作修复迁移 (10)、T6.3 角色挂点集成 (10) |
| **D7** | **Pipeline Standardization & QA** | 21 | T7.1 资产标准化导出 (11)、T7.2 视觉与变形缺陷诊断 (10) |

核心索引与说明文档：
- [`metadata/tasks.csv`](metadata/tasks.csv)：全部 202 道题目与评测器版本列表
- [`metadata/image-requirements.csv`](metadata/image-requirements.csv)：逐题镜像标签与 GPU 依赖
- [`metadata/ablation-tasks.csv`](metadata/ablation-tasks.csv)：154 题配对视觉/MCP 消融子集清单
- [`docs/evaluator-provenance.md`](docs/evaluator-provenance.md)：评测器版本说明
- [`evaluators/README.md`](evaluators/README.md)：20 条赛道的评测器路由总览

## 评测器路由

评测器代码按相同的领域和赛道体系组织。各赛道说明列出 verifier 配置与运行时目录；跨赛道运行时位于 `evaluators/common/`，HF 任务目录继续保存任务本身的 Harbor 测试与 fixtures。

---

## 快速上手

### 1. 安装依赖与下载任务数据

运行环境要求：Linux x86-64、Docker（含 Compose 插件）、Python 3.13、`huggingface_hub`。

```bash
git clone https://github.com/SeeleAI/BlenderArena.git
cd BlenderArena

python3.13 -m venv ../blenderarena-venv
source ../blenderarena-venv/bin/activate
python -m pip install harbor==0.25.0 Pillow==13.0.0 "huggingface_hub[cli]"

# 从 Hugging Face 拉取 202 道任务包到当前目录 ./tasks/
hf download SEELE-AI/BlenderArena --repo-type dataset --revision v1.0 --include "tasks/**" --local-dir .
```

### 2. 拉取共享 Blender 5.1.2 运行时镜像

在构建题目镜像前，先拉取两个共享基础镜像并打上本地标签：

```bash
# GHCR 公开镜像，无需登录
docker pull ghcr.io/seeleai/blenderarena-release-base:5.1.2
docker pull ghcr.io/seeleai/blenderarena-release-evaluator@sha256:d3013cbe4c11862534aa3aea7ebea2ddb3be0842ba4b3ca752be4bf9b78132af

docker tag ghcr.io/seeleai/blenderarena-release-base:5.1.2 blenderarena-release-base:5.1.2
docker tag ghcr.io/seeleai/blenderarena-release-evaluator@sha256:d3013cbe4c11862534aa3aea7ebea2ddb3be0842ba4b3ca752be4bf9b78132af blenderarena-release-evaluator:5.1.2-v1.0
```

评测前请运行 `python tools/check_release.py --images --tasks`。

### 3. 快速验证（Smoke Test，无需模型凭据）

```bash
python -B tools/run_experiment.py \
  --experiment-dir ../blenderarena-runs/smoke-t72 \
  --case visual-and-deformation-qa-diagnosis-5 \
  --run --agent nop
```

该命令会构建单题镜像并启动 `nop` 空跑验证；成功后在 `../blenderarena-runs/smoke-t72/results/summary/TASK_RESULTS.csv` 中记录状态 `submission_missing` 与分数 `0`。

47 道使用 Harbor 默认评测入口的题目（含全部 T7.2 题目）也可直接用原生命令启动：

```bash
python -B tools/build_task_images.py --case visual-and-deformation-qa-diagnosis-5
harbor trials start \
  --path tasks/D7/T7.2/visual-and-deformation-qa-diagnosis-5 \
  --trials-dir ../blenderarena-runs/native-t72 \
  --agent nop
```

### 4. 评测模型或整组 Track

将 [`tools/config/harbor-trial.example.yaml`](tools/config/harbor-trial.example.yaml) 复制到仓库外，配置求解模型的 `agent`、`model_name`、`base_url`、`model_api_key_name` 与 `extra_allowed_hosts`，并在终端导出 API Key：

```bash
cp tools/config/harbor-trial.example.yaml ../blenderarena-trial.yaml
export OPENAI_API_KEY="sk-..."

python -B tools/run_experiment.py \
  --experiment-dir ../blenderarena-runs/model-a-t72 \
  --domain D7 --track T7.2 --jobs 2 \
  --run --config ../blenderarena-trial.yaml
```

可通过 `--case`、`--track`、`--domain` 筛选范围；省略筛选即评测全部 202 题。每次运行请使用新的或空目录作为 `--experiment-dir`。

<details>
<summary><strong>视觉判分服务与 NVIDIA GPU 任务配置</strong></summary>

* **视觉判分凭据**：对于包含外部 VLM 视觉评审的题目，将 [`tools/config/evaluator-provider.example.json`](tools/config/evaluator-provider.example.json) 复制到仓库外并设为 `0600` 权限，填写支持 Responses API 的 HTTPS `base_url`、`api_key` 及可选 `model`（默认 `gpt-6.1-sol`），再在 `--run` 前传入 `--credential-file /path/to/evaluator-provider.json`：

  ```bash
  mkdir -p "$HOME/.config/blenderarena"
  cp tools/config/evaluator-provider.example.json "$HOME/.config/blenderarena/evaluator-provider.json"
  chmod 600 "$HOME/.config/blenderarena/evaluator-provider.json"
  ```

* **NVIDIA GPU 任务**：T1.1 中 11 道固定相机任务需要在 Docker 容器内启用 NVIDIA GPU，请在 Harbor 配置或 `--task-config-dir` 逐题覆盖中启用 `environment.override_gpus: 1`。

</details>

### 5. 结果汇总

`tools/run_experiment.py` 会在 `results/summary/` 下自动生成 `TASK_RESULTS.csv`、`TRACK_SUMMARY.csv`、`DOMAIN_SUMMARY.csv` 与 `OVERALL_SUMMARY.csv`。如需手动汇总 Harbor trial 目录：

```bash
python3 tools/score_results.py record \
  --case "Topological Integrity Repair-1" --group my-model \
  --trial /path/to/harbor-trial --output /tmp/ba-receipt.json

python3 tools/score_results.py summarize \
  --records /tmp/ba-receipt.json --group my-model \
  --selection all --output /tmp/ba-summary
```

传 `--selection ablation` 可单独统计 154 道配对消融子集。

---

## 提交榜单与联系渠道

1. 按标准单题 2 小时限时跑完 **202 道题目**（不可针对单题刷分重试）。
2. 提交 [Leaderboard Submission Issue](https://github.com/SeeleAI/BlenderArena/issues/new?template=leaderboard_submission.yml)，附上结果汇总、容器摘要与配置说明。
3. 如需申请未公开模型盲测或处理第三方资产署名与下架事宜，请联系 [`blenderarena@seeles.ai`](mailto:blenderarena@seeles.ai)。

---

## 开源协议与第三方资产说明

* **代码、Harbor 脚本与评测器**：采用 [Apache License 2.0](LICENSE) 开源。
* **任务数据包与原创资产**：托管于 Hugging Face，采用 **CC BY 4.0** 协议（详见 [NOTICE](NOTICE)）。
* **第三方 3D 资产**：任务包中包含来自公开社区的 116 个第三方资产（Objaverse / Sketchfab 65 个为 CC BY 4.0；Quaternius、Poly Haven、BlenderKit、KayKit、Kenney 共 51 个为 CC0 1.0），各自沿用原协议。如版权方需要补充署名或申请移除，请联系 [`blenderarena@seeles.ai`](mailto:blenderarena@seeles.ai) 或提交 GitHub Issue。

---

## 引用

```bibtex
@misc{seeleai2026blenderarena,
  title         = {{BlenderArena}: A Professional-Pipeline Benchmark for 3D Agents},
  author        = {Yi, Mingjing and Zhu, Yu and Liu, Baolin and Yang, Zongyuan and
                   Lou, Yuke and Han, Yang and Wang, Shimu and Guo, Zhengdong},
  year          = {2026},
  eprint        = {2612.19785},
  archivePrefix = {arXiv},
  primaryClass  = {cs.CV},
  url           = {https://arxiv.org/abs/2612.19785}
}
```
