ARG RUNTIME=blenderarena-package-runtime:judge-luna-v2-en-29ae9f0b5b2703ea
FROM ${RUNTIME}
USER root
WORKDIR /app
RUN rm -rf /app/public \
    && /opt/rewardkit/bin/python -c 'import aiohttp, httpx, jsonschema, litellm, PIL, rewardkit'
ENV PYTHONDONTWRITEBYTECODE=1
LABEL org.blenderarena.role="evaluator"
WORKDIR /app
ENTRYPOINT []
CMD ["sleep", "infinity"]
