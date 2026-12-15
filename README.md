<div align="center">

<h1>BlenderArena: A Professional-Pipeline Benchmark for 3D Agents</h1>

<p>
  <a href="https://www.seeles.ai/research/blender-arena"><img src="https://img.shields.io/badge/Project%20Page-Leaderboard%20%26%20Demos-E87D0D?style=for-the-badge" alt="Project Page" /></a>
  <a href="https://huggingface.co/datasets/SEELE-AI/BlenderArena"><img src="https://img.shields.io/badge/Hugging%20Face-202%20Tasks%20Dataset-FFD21E?style=for-the-badge&logo=huggingface&logoColor=000" alt="Hugging Face Dataset" /></a>
  <a href="https://arxiv.org/abs/2612.19785"><img src="https://img.shields.io/badge/Paper-arXiv%3A2612.19785-B31B1B?style=for-the-badge&logo=arxiv&logoColor=white" alt="arXiv:2612.19785" /></a>
  <img src="https://img.shields.io/badge/Blender-5.1.2-EA7600?style=for-the-badge&logo=blender&logoColor=white" alt="Blender 5.1.2" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache%202.0%20%7C%20CC%20BY%204.0-2563EB?style=for-the-badge" alt="License" /></a>
  <a href="README_CN.md"><img src="https://img.shields.io/badge/Docs-Chinese-0F766E?style=for-the-badge" alt="Chinese documentation" /></a>
</p>

<p>
  <strong>202 production-grade technical-art handoffs across 7 Domains and 20 Tracks inside containerized Blender 5.1.2 sandboxes—graded purely on the final deliverable.</strong>
</p>

<img src="docs/assets/teaser.jpg" width="100%" alt="BlenderArena overview and frontier model capability profiles" />

</div>

---

## Highlights & News

- **[2026-12]** Open-source release of **BlenderArena v1.0**:
  - Code, Harbor bindings, shared evaluators, Docker build definitions, and scoring tooling in this repository ([`Apache-2.0`](LICENSE)).
  - Complete **202-Task Harbor dataset** (~7.2 GB) on Hugging Face ([`SEELE-AI/BlenderArena`](https://huggingface.co/datasets/SEELE-AI/BlenderArena), original content [`CC BY 4.0`](NOTICE)).

---

## Frontier Leaderboard Snapshot

Evaluated across all **202 Tasks** (1,414 official runs; uniform Codex CLI + Harbor harness at `max` reasoning effort, temperature `1`, 2-hour wall-clock cap). See the [interactive leaderboard & 20-Track matrix](https://www.seeles.ai/research/blender-arena#leaderboard) for per-Track scores and qualitative trajectories.

| Rank | Model | Provider | Scored | Micro ↑ | Track-Macro ↑ | Top Domain (Mean) |
| :---: | :--- | :--- | :---: | :---: | :---: | :--- |
| 🥇 **1** | **GPT-6 Astra** | OpenAI | 200 / 202 | **70.7** | **71.2** | D1 Modeling (84.9) · D3 LookDev (81.0) |
| 🥈 **2** | **Gemini 4 Argon** | Google | 201 / 202 | 67.8 | 68.5 | **D5 Rigging (83.9)** · D1 Modeling (80.1) |
| 🥉 **3** | **GPT-6.1 Sol** | OpenAI | 201 / 202 | 65.2 | 65.6 | D1 Modeling (82.9) · D3 LookDev (73.7) |
| **4** | **Claude Opus 5.5** | Anthropic | 200 / 202 | 58.0 | 59.0 | T4.2 Layout (93.1) · T2.4 LODs (79.5) |
| **5** | **DeepSeek 4.1 Flash** | DeepSeek | 197 / 202 | 49.5 | 50.7 | T1.4 Shape Editing (84.9) · T7.1 Exchange (80.9) |
| **6** | **Claude Sonnet 5.5** | Anthropic | 200 / 202 | 48.0 | 49.1 | T6.1 Retargeting (34.3) |
| **7** | **GPT-6 Luna** | OpenAI | 197 / 202 | 43.5 | 45.4 | T1.4 Shape Editing (88.5) |

---

## Benchmark Taxonomy (7 Domains · 20 Tracks · 202 Tasks)

| ID | Domain | Tasks | Constituent Tracks |
| :---: | :--- | :---: | :--- |
| **D1** | **3D Modeling & Reconstruction** | 42 | T1.1 Brief Modeling (11), T1.2 Single-View (12), T1.3 Multi-View (11), T1.4 Shape Editing (8) |
| **D2** | **Mesh Repair & Optimization** | 38 | T2.1 Scan Cleanup (10), T2.2 Topology Repair (10), T2.3 Surface Repair (10), T2.4 Retopology & LODs (8) |
| **D3** | **Surface, UV & LookDev** | 20 | T3.1 UV Unwrapping & Atlas Packing (11), T3.2 PBR Material & Shading (9) |
| **D4** | **Spatial Assembly & Layout** | 19 | T4.1 Part-to-Whole Rigid Assembly (11), T4.2 Relational Scene Layout Editing (8) |
| **D5** | **Character Rigging & Skinning** | 30 | T5.1 Skeleton Articulation (10), T5.2 Skinning & Weights (10), T5.3 End-to-End Deformable Rigging (10) |
| **D6** | **Animation & Motion Integration** | 32 | T6.1 Cross-Skeleton Retargeting (12), T6.2 Motion Repair & Transfer (10), T6.3 Playable Socket Integration (10) |
| **D7** | **Pipeline Standardization & QA** | 21 | T7.1 Asset Standardization & Exchange (11), T7.2 Visual & Deformation QA Diagnosis (10) |

Key metadata catalogs:
- [`metadata/tasks.csv`](metadata/tasks.csv) — full 202-task catalog and evaluator bindings
- [`metadata/image-requirements.csv`](metadata/image-requirements.csv) — per-task container base tags & GPU requirements
- [`metadata/ablation-tasks.csv`](metadata/ablation-tasks.csv) — 154 non-reference-mandatory paired ablation subset
- [`docs/evaluator-provenance.md`](docs/evaluator-provenance.md) — evaluator version provenance
- [`evaluators/README.md`](evaluators/README.md) — evaluator routing across all 20 tracks

## Evaluator Routes

Evaluator code follows the same domain and track taxonomy. Track notes show the verifier profiles and runtime folders for each route; cross-track runtimes live in `evaluators/common/`, and task-local Harbor tests remain in the HF task folders.

---

## Quickstart

### 1. Install & Download Tasks

Requires Linux x86-64, Docker with the Compose plugin, Python 3.13, and Hugging Face CLI (`huggingface_hub`).

```bash
git clone https://github.com/SeeleAI/BlenderArena.git
cd BlenderArena

python3.13 -m venv ../blenderarena-venv
source ../blenderarena-venv/bin/activate
python -m pip install harbor==0.25.0 Pillow==13.0.0 "huggingface_hub[cli]"

# Download the 202 Harbor task packages into ./tasks/
hf download SEELE-AI/BlenderArena --repo-type dataset --revision v1.0 --include "tasks/**" --local-dir .
```

### 2. Pull Shared Blender 5.1.2 Runtime Images

Pull and tag the two shared base images before building per-task images:

```bash
# Public GHCR images (no sign-in required)
docker pull ghcr.io/seeleai/blenderarena-release-base:5.1.2
docker pull ghcr.io/seeleai/blenderarena-release-evaluator@sha256:d3013cbe4c11862534aa3aea7ebea2ddb3be0842ba4b3ca752be4bf9b78132af

docker tag ghcr.io/seeleai/blenderarena-release-base:5.1.2 blenderarena-release-base:5.1.2
docker tag ghcr.io/seeleai/blenderarena-release-evaluator@sha256:d3013cbe4c11862534aa3aea7ebea2ddb3be0842ba4b3ca752be4bf9b78132af blenderarena-release-evaluator:5.1.2-v1.0
```

Run `python tools/check_release.py --images --tasks` before evaluation.

### 3. Smoke Test (No Model Credentials Required)

```bash
python -B tools/run_experiment.py \
  --experiment-dir ../blenderarena-runs/smoke-t72 \
  --case visual-and-deformation-qa-diagnosis-5 \
  --run --agent nop
```

This builds the task image, executes a Harbor `nop` trial, and records `submission_missing` with score `0` in `../blenderarena-runs/smoke-t72/results/summary/TASK_RESULTS.csv`.

For the 47 tasks using Harbor's standard verifier entry point (including all of T7.2), you can also run Harbor natively:

```bash
python -B tools/build_task_images.py --case visual-and-deformation-qa-diagnosis-5
harbor trials start \
  --path tasks/D7/T7.2/visual-and-deformation-qa-diagnosis-5 \
  --trials-dir ../blenderarena-runs/native-t72 \
  --agent nop
```

### 4. Evaluate a Model

Copy [`tools/config/harbor-trial.example.yaml`](tools/config/harbor-trial.example.yaml) outside this repository, configure your solver `agent`, `model_name`, `base_url`, `model_api_key_name`, and `extra_allowed_hosts`, and export your API key environment variable:

```bash
cp tools/config/harbor-trial.example.yaml ../blenderarena-trial.yaml
export OPENAI_API_KEY="sk-..."

python -B tools/run_experiment.py \
  --experiment-dir ../blenderarena-runs/model-a-t72 \
  --domain D7 --track T7.2 --jobs 2 \
  --run --config ../blenderarena-trial.yaml
```

Filter flags: `--case <name|slug|key>`, `--track <T1.1..T7.2>`, `--domain <D1..D7>`, or omit filters to run all 202 tasks. Always pass a fresh `--experiment-dir`.

<details>
<summary><strong>Visual Judging &amp; NVIDIA GPU Configuration</strong></summary>

* **Visual judge credentials:** Tasks whose evaluator invokes an external VLM judge accept separate evaluator credentials. Copy [`tools/config/evaluator-provider.example.json`](tools/config/evaluator-provider.example.json) outside the repo (`chmod 600`), set your HTTPS Responses API `base_url`, `api_key`, and optional judge `model` (default: `gpt-6.1-sol`), and pass `--credential-file /path/to/evaluator-provider.json` before `--run`:

  ```bash
  mkdir -p "$HOME/.config/blenderarena"
  cp tools/config/evaluator-provider.example.json "$HOME/.config/blenderarena/evaluator-provider.json"
  chmod 600 "$HOME/.config/blenderarena/evaluator-provider.json"
  ```

* **NVIDIA GPU tasks:** Eleven fixed-camera NC tasks (T1.1) require GPU access inside Docker. Enable `environment.override_gpus: 1` in your Harbor trial config or per-task YAML override (`--task-config-dir`).

</details>

### 5. Aggregate Scores

`tools/run_experiment.py` summarizes runs automatically into `results/summary/{TASK_RESULTS,TRACK_SUMMARY,DOMAIN_SUMMARY,OVERALL_SUMMARY}.csv`. To score Harbor trial directories manually:

```bash
python3 tools/score_results.py record \
  --case "Topological Integrity Repair-1" --group my-model \
  --trial /path/to/harbor-trial --output /tmp/ba-receipt.json

python3 tools/score_results.py summarize \
  --records /tmp/ba-receipt.json --group my-model \
  --selection all --output /tmp/ba-summary
```

Pass `--selection ablation` to evaluate on the 154-task non-reference-mandatory subset ([`metadata/ablation-tasks.csv`](metadata/ablation-tasks.csv)).

---

## Submitting to the Leaderboard

1. Evaluate across all **202 Tasks** under the standard 2-hour per-Task budget (no per-Task score retries).
2. Submit a [Leaderboard Submission Issue](https://github.com/SeeleAI/BlenderArena/issues/new?template=leaderboard_submission.yml) with your run summary CSVs, container digests, and configuration metadata.
3. For private/pre-release model evaluations or third-party asset attribution requests, contact [`blenderarena@seeles.ai`](mailto:blenderarena@seeles.ai).

---

## Repository Layout

```text
BlenderArena/
├── evaluators/          # Domain/track runtimes, shared domain code, and route notes
├── tools/               # Harbor binding, image builder, experiment runner & scorer
├── images/              # Blender 5.1.2 Dockerfiles & runtime.json manifest
├── metadata/            # 202-task catalog, image requirements & 154-task ablation list
├── docs/                # Evaluator provenance documentation & assets
├── LICENSE              # Apache License 2.0 (code, harness & evaluators)
└── NOTICE               # Dual-license notice & third-party 3D asset attributions
```

---

## License & Third-Party Assets

* **Code, Harness & Evaluators:** Licensed under the [Apache License 2.0](LICENSE).
* **Benchmark Dataset & Original Assets:** Hosted on Hugging Face under **CC BY 4.0** (see [NOTICE](NOTICE)).
* **Third-Party Assets:** Task packages incorporate 116 public third-party 3D assets (65 Objaverse/Sketchfab under CC BY 4.0; 51 Quaternius, Poly Haven, BlenderKit, KayKit, and Kenney under CC0 1.0). All third-party assets remain under their original licenses. Rights holders wishing to update attribution or request removal may open an issue or contact [`blenderarena@seeles.ai`](mailto:blenderarena@seeles.ai).

---

## Citation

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
