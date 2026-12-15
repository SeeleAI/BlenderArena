# NC fixed-camera evaluator v39

The NC-01 through NC-11 cases in T1.1 use `nc-0.4.0-harbor-v1+nc-fixed-camera-v39`. See `runtime/nc/MANIFEST.json` for case bindings and rig information.

Use `nc_verifier:NCVerifier` through [the Harbor binder](../../../tools/bind_harbor.py). It selects paths, manifests and host policies. Keep private rigs out of the solver environment. Use [image requirements](../../../metadata/image-requirements.csv) and [the image builder](../../../tools/build_task_images.py) for the public release. Treat camera placement, fixtures, failure handling and adjudication rules as part of the protocol.
