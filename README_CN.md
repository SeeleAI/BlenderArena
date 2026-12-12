# BlenderArena: A Professional-Pipeline Benchmark for 3D Agents

**[技术报告 (arXiv)](https://arxiv.org/abs/[TBD])** · **[官网与榜单](https://www.seeles.ai/research/blender-arena)** · **[Hugging Face 数据集](https://huggingface.co/datasets/SEELE-AI/BlenderArena)** · **[English Quickstart](README.md)** · **[题目索引](metadata/tasks.csv)**

**BlenderArena** 面向真实 3D 生产管线评测 AI Agent，包含 **7 个 Domain、20 个 Track、202 道基于 Blender 5.1.2 的专业任务**（覆盖单体资产、多部件场景与骨骼蒙皮角色）。所有任务均在隔离的 Harbor 容器中运行，并严格检验最终交付物的几何、拓扑、UV、材质、绑定、动作与引擎导出规范。

本仓库包含 Harbor 绑定代码、共享评测器、镜像构建定义、题目索引与计分工具。202 道任务包（`tasks/`，约 7.2 GB）托管在 Hugging Face，Blender 5.1.2 基础镜像托管在容器镜像仓库中。

- [metadata/tasks.csv](metadata/tasks.csv)：按 Domain、Track、Task 列出全部 202 道题目与评测器版本。
- [metadata/image-requirements.csv](metadata/image-requirements.csv)：逐题镜像标签与基础镜像依赖。
- [metadata/ablation-tasks.csv](metadata/ablation-tasks.csv)：154 题配对视觉/MCP 消融子集清单。
- [docs/evaluator-provenance-cn.md](docs/evaluator-provenance-cn.md)：评测器版本说明（[英文版](docs/evaluator-provenance.md)）。

## 1. 安装依赖与下载任务数据

运行环境要求：Linux x86-64、Docker（含 Compose 插件）、Python 3.13、`huggingface_hub`。

```bash
git clone https://github.com/SeeleAI/BlenderArena.git
cd BlenderArena

python3.13 -m venv ../blenderarena-venv
source ../blenderarena-venv/bin/activate
python -m pip install harbor==0.25.0 Pillow==13.0.0 "huggingface_hub[cli]"

# 从 Hugging Face 拉取 202 道任务包到当前目录 ./tasks/
hf download SEELE-AI/BlenderArena --repo-type dataset --include "tasks/**" --local-dir .
```

## 2. 拉取共享 Blender 5.1.2 运行时镜像

在构建题目镜像前，先拉取两个共享基础镜像并打上本地标签：

```bash
# Prebuilt GHCR runtime images (coming soon; or use offline runtime-linux-amd64.tar.zst below)
docker pull ghcr.io/seeleai/blenderarena-release-base:5.1.2
docker pull ghcr.io/seeleai/blenderarena-release-evaluator:5.1.2

docker tag ghcr.io/seeleai/blenderarena-release-base:5.1.2 blenderarena-release-base:5.1.2
docker tag ghcr.io/seeleai/blenderarena-release-evaluator:5.1.2 blenderarena-release-evaluator:5.1.2
```

（若使用离线镜像归档 `images/runtime-linux-amd64.tar.zst`，`tools/build_task_images.py` 会在检测到本地文件时自动加载。）

## 3. 快速验证（Smoke Test，无需模型凭据）

```bash
python -B tools/run_experiment.py   --experiment-dir ../blenderarena-runs/smoke-t72   --case visual-and-deformation-qa-diagnosis-5   --run --agent nop
```

该命令会构建单题镜像并启动 `nop` 空跑验证；成功后在 `../blenderarena-runs/smoke-t72/results/summary/TASK_RESULTS.csv` 中记录状态 `submission_missing` 与分数 `0`。

47 道使用 Harbor 默认评测入口的题目（含全部 T7.2 题目）也可直接用原生命令启动：

```bash
python -B tools/build_task_images.py --case visual-and-deformation-qa-diagnosis-5
harbor trials start   --path tasks/D7/T7.2/visual-and-deformation-qa-diagnosis-5   --trials-dir ../blenderarena-runs/native-t72   --agent nop
```

## 4. 评测模型或整组 Track

将 [tools/config/harbor-trial.example.yaml](tools/config/harbor-trial.example.yaml) 复制到仓库外，配置求解模型的 `agent`、`model_name`、`base_url`、`model_api_key_name` 与 `extra_allowed_hosts`，并在终端导出 API Key：

```bash
cp tools/config/harbor-trial.example.yaml ../blenderarena-trial.yaml
export OPENAI_API_KEY="sk-..."

python -B tools/run_experiment.py   --experiment-dir ../blenderarena-runs/model-a-t72   --domain D7 --track T7.2 --jobs 2   --run --config ../blenderarena-trial.yaml
```

可通过 `--case`、`--track`、`--domain` 筛选范围；省略筛选即评测全部 202 题。每次运行请使用新的或空目录作为 `--experiment-dir`。

### 视觉判分服务与 GPU 题目配置

* **视觉判分凭据**：对于包含外部 VLM 视觉评审的题目，将 [tools/config/evaluator-provider.example.json](tools/config/evaluator-provider.example.json) 复制到仓库外并设为 `0600` 权限，填写支持 Responses API 的 HTTPS `base_url`、`api_key` 及可选 `model`（默认 `gpt-6.1-sol`），再在 `--run` 前传入 `--credential-file /path/to/evaluator-provider.json`（或设置 `HARBOR_FORMAL_CREDENTIAL_FILE`）：

  ```bash
  mkdir -p "$HOME/.config/blenderarena"
  cp tools/config/evaluator-provider.example.json "$HOME/.config/blenderarena/evaluator-provider.json"
  chmod 600 "$HOME/.config/blenderarena/evaluator-provider.json"
  ```

* **NVIDIA GPU 任务**：T1.1 中 11 道固定相机任务需要在 Docker 容器内启用 NVIDIA GPU，请在 Harbor 配置或 `--task-config-dir` 逐题覆盖中启用 `environment.override_gpus: 1`。

## 5. 结果汇总

`tools/run_experiment.py` 会在 `results/summary/` 下自动生成 `TASK_RESULTS.csv`、`TRACK_SUMMARY.csv`、`DOMAIN_SUMMARY.csv` 与 `OVERALL_SUMMARY.csv`。如需手动汇总 Harbor trial 目录：

```bash
python3 tools/score_results.py record   --case "Topological Integrity Repair-1" --group my-model   --trial /path/to/harbor-trial --output /tmp/ba-receipt.json

python3 tools/score_results.py summarize   --records /tmp/ba-receipt.json --group my-model   --selection all --output /tmp/ba-summary
```

传 `--selection ablation` 可单独统计 154 道配对消融子集。

## 开源协议与第三方资产说明

* **代码、Harbor 脚本与评测器**：采用 [Apache License 2.0](LICENSE) 开源。
* **任务数据包与原创资产**：托管于 Hugging Face，采用 **CC BY 4.0** 协议（详见 [NOTICE](NOTICE)）。
* **第三方 3D 资产**：任务包中包含来自公开社区的第三方资产（Objaverse / Sketchfab 为 CC BY 4.0；Quaternius、Poly Haven、BlenderKit、KayKit、Kenney 为 CC0 1.0），各自沿用原协议。如版权方需要补充署名或申请移除，请联系 `blenderarena@seeles.ai` 或提交 GitHub Issue。

## 引用

```bibtex
@article{seeleai2026blenderarena,
  title   = {BlenderArena: A Professional-Pipeline Benchmark for 3D Agents},
  author  = {{Seele AI Team}},
  journal = {arXiv preprint arXiv:[TBD]},
  year    = {2026}
}
```
