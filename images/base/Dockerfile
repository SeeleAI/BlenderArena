ARG RUNTIME=blenderarena-harbor:blender-5.1.2-deps-20261109-v1
FROM ${RUNTIME}
USER root
COPY check_public.py /opt/harbor-provider/check_public.py
COPY cli-public-check.py /opt/cli-public-check.py
COPY requirements.txt /opt/blenderarena-runtime/release-requirements.txt
RUN python3 -m pip install --no-cache-dir --only-binary=:all: \
        -r /opt/blenderarena-runtime/release-requirements.txt \
    && python3 -m pip check \
    && python3 -c 'import aiohttp, open3d; assert open3d.__version__ == "0.19.0"'
RUN blender --version > /opt/blender-version.txt \
    && test "$(head -n 1 /opt/blender-version.txt)" = "Blender 5.1.2" \
    && rm -rf /opt/blender \
    && ln -s /opt/blender-5.1.2 /opt/blender \
    && blender --background --factory-startup --disable-autoexec --python-exit-code 1 \
       --python-expr 'import bpy; assert bpy.app.version == (5, 1, 2)'
LABEL org.blenderarena.role="task-base" org.blenderarena.blender="5.1.2"
