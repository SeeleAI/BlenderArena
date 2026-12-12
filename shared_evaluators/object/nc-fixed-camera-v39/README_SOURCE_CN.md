# NC 固定相机 evaluator v39

版本：`nc-0.4.0-harbor-v1+nc-fixed-camera-v39`。范围：T1.1 的 NC-01 至 NC-11。共享 runtime、每题 rig 和任务文件树由 `runtime/nc_v0_4/MANIFEST.json` 固定。

## Harbor 接入

使用 `nc_verifier:NCVerifier`，并由 [bind_harbor.py](../../../bind_harbor.py) 为所选任务生成 manifest、宿主策略和导入路径。私有 rig 仅供 verifier 使用，不能挂载到 solver 环境。

11 道任务的镜像标签见包根目录的 `IMAGE_REQUIREMENTS.csv`。运行 `build_task_images.py` 可从随包归档加载共享镜像，并构建对应的逐题镜像。

## evaluator 行为

固定相机、观察夹具、失败处理和复核规则见 `FROZEN_PROTOCOL_CN.md`。`RIG_DESIGN_LOCK.json` 和本目录的 `SHA256SUMS.json` 用于校验 evaluator 文件。
