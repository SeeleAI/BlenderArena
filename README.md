# BlenderArena: A Professional-Pipeline Benchmark for 3D Agents

**[Technical Report (arXiv)](https://arxiv.org/abs/[TBD])** · **[Project Page & Leaderboard](https://www.seeles.ai/research/blender-arena)** · **[Hugging Face Dataset](https://huggingface.co/datasets/SEELE-AI/BlenderArena)** · **[中文文档](README_CN.md)** · **[Task Catalog](metadata/tasks.csv)**

**BlenderArena** evaluates 3D AI agents on **202 production-grade Blender 5.1.2 tasks** across **7 technical-art Domains** and **20 Tracks** (individual objects, multi-part scenes, and articulated characters). Rather than grading isolated scripts or single renders, each task verifies structural, topological, UV, material, rigging, animation, and export readiness on the final deliverable inside containerized Harbor sandboxes.

This repository contains the Harbor bindings, shared evaluators, Docker build definitions, task metadata, and scoring tools. The 202 Harbor task packages (`tasks/`, ~7.2 GB) are hosted on Hugging Face, and the prebuilt Blender 5.1.2 Docker runtime images are hosted on the container registry.

## 1. Install & Download Tasks

Requires Linux x86-64, Docker with the Compose plugin, Python 3.13, and Hugging Face CLI (`huggingface_hub`).

```bash
git clone https://github.com/SeeleAI/BlenderArena.git
cd BlenderArena

python3.13 -m venv ../blenderarena-venv
source ../blenderarena-venv/bin/activate
python -m pip install harbor==0.25.0 Pillow==13.0.0 "huggingface_hub[cli]"

# Download the 202 Harbor task packages into ./tasks/
hf download SEELE-AI/BlenderArena --repo-type dataset --include "tasks/**" --local-dir .
```

## 2. Pull Shared Blender 5.1.2 Runtime Images

Pull and tag the two shared base images before building per-task images:

```bash
# Prebuilt GHCR runtime images (coming soon; or use offline runtime-linux-amd64.tar.zst below)
docker pull ghcr.io/seeleai/blenderarena-release-base:5.1.2
docker pull ghcr.io/seeleai/blenderarena-release-evaluator:5.1.2

docker tag ghcr.io/seeleai/blenderarena-release-base:5.1.2 blenderarena-release-base:5.1.2
docker tag ghcr.io/seeleai/blenderarena-release-evaluator:5.1.2 blenderarena-release-evaluator:5.1.2
```

(Alternatively, if using an offline `images/runtime-linux-amd64.tar.zst` archive, `tools/build_task_images.py` loads it automatically when present.)

## 3. Smoke Test (No Model Credentials Required)

```bash
python -B tools/run_experiment.py   --experiment-dir ../blenderarena-runs/smoke-t72   --case visual-and-deformation-qa-diagnosis-5   --run --agent nop
```

This builds the task image, executes a Harbor `nop` trial, and records `submission_missing` with score `0` in `../blenderarena-runs/smoke-t72/results/summary/TASK_RESULTS.csv`.

For the 47 tasks using Harbor's standard verifier entry point (including all of T7.2), you can also run Harbor natively:

```bash
python -B tools/build_task_images.py --case visual-and-deformation-qa-diagnosis-5
harbor trials start   --path tasks/D7/T7.2/visual-and-deformation-qa-diagnosis-5   --trials-dir ../blenderarena-runs/native-t72   --agent nop
```

## 4. Evaluate a Model

Copy [tools/config/harbor-trial.example.yaml](tools/config/harbor-trial.example.yaml) outside this repository, configure your solver `agent`, `model_name`, `base_url`, `model_api_key_name`, and `extra_allowed_hosts`, and export your API key environment variable:

```bash
cp tools/config/harbor-trial.example.yaml ../blenderarena-trial.yaml
export OPENAI_API_KEY="sk-..."

python -B tools/run_experiment.py   --experiment-dir ../blenderarena-runs/model-a-t72   --domain D7 --track T7.2 --jobs 2   --run --config ../blenderarena-trial.yaml
```

Filter flags: `--case <name|slug|key>`, `--track <T1.1..T7.2>`, `--domain <D1..D7>`, or omit filters to run all 202 tasks. Always pass a fresh `--experiment-dir`.

### Visual Judging & GPU Tasks

* **Visual judge credentials:** Tasks whose evaluator invokes an external VLM judge accept separate evaluator credentials. Copy [tools/config/evaluator-provider.example.json](tools/config/evaluator-provider.example.json) outside the repo (`chmod 600`), set your HTTPS Responses API `base_url`, `api_key`, and optional judge `model` (default: `gpt-6.1-sol`), and pass `--credential-file /path/to/evaluator-provider.json` before `--run`:

  ```bash
  mkdir -p "$HOME/.config/blenderarena"
  cp tools/config/evaluator-provider.example.json "$HOME/.config/blenderarena/evaluator-provider.json"
  chmod 600 "$HOME/.config/blenderarena/evaluator-provider.json"
  ```

* **NVIDIA GPU tasks:** Eleven fixed-camera NC tasks (T1.1) require GPU access inside Docker. Enable `environment.override_gpus: 1` in your Harbor trial config or per-task YAML override (`--task-config-dir`).

## 5. Aggregate Scores

`tools/run_experiment.py` summarizes runs automatically into `results/summary/{TASK_RESULTS,TRACK_SUMMARY,DOMAIN_SUMMARY,OVERALL_SUMMARY}.csv`. To score Harbor trial directories manually:

```bash
python3 tools/score_results.py record   --case "Topological Integrity Repair-1" --group my-model   --trial /path/to/harbor-trial --output /tmp/ba-receipt.json

python3 tools/score_results.py summarize   --records /tmp/ba-receipt.json --group my-model   --selection all --output /tmp/ba-summary
```

Pass `--selection ablation` to evaluate on the 154-task non-reference-mandatory subset ([metadata/ablation-tasks.csv](metadata/ablation-tasks.csv)). For evaluator version details, see [docs/evaluator-provenance.md](docs/evaluator-provenance.md).

## License & Third-Party Assets

* **Code, Harness & Evaluators:** Licensed under the [Apache License 2.0](LICENSE).
* **Benchmark Dataset & Original Assets:** Hosted on Hugging Face under **CC BY 4.0** (see [NOTICE](NOTICE)).
* **Third-Party Assets:** Task packages incorporate public third-party 3D assets (Objaverse/Sketchfab under CC BY 4.0; Quaternius, Poly Haven, BlenderKit, KayKit, and Kenney under CC0 1.0). All third-party assets remain under their original licenses. Rights holders wishing to update attribution or request removal may open an issue or contact `blenderarena@seeles.ai`.

## Citation

```bibtex
@article{seeleai2026blenderarena,
  title   = {BlenderArena: A Professional-Pipeline Benchmark for 3D Agents},
  author  = {{Seele AI Team}},
  journal = {arXiv preprint arXiv:[TBD]},
  year    = {2026}
}
```
