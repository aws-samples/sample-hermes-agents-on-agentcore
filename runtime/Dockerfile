FROM public.ecr.aws/docker/library/python:3.12.11-slim-bookworm@sha256:519591d6871b7bc437060736b9f7456b8731f1499a57e22e6c285135ae657bf7 AS builder
RUN apt-get update && apt-get install -y --no-install-recommends git build-essential \
    && rm -rf /var/lib/apt/lists/*
ARG AGENT_SOURCE=agents/hermes
COPY ${AGENT_SOURCE} /app/adapter
RUN sh /app/adapter/install.sh
RUN /opt/venv/bin/python -m compileall -q /opt/hermes /opt/venv/lib

FROM public.ecr.aws/docker/library/python:3.12.11-slim-bookworm@sha256:519591d6871b7bc437060736b9f7456b8731f1499a57e22e6c285135ae657bf7 AS box-binary
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && curl --fail --show-error --location --retry 3 \
       https://github.com/strands-agents/box/releases/download/v0.2.3/box-v0.2.3-linux-arm64.tar.gz \
       --output /box.tar.gz \
    && echo '13ae95e0490bb4b6ba6525bbf719cd2327e690cd3fcbed53b643dd982deb5c67  /box.tar.gz' | sha256sum --check - \
    && mkdir /box && tar -xzf /box.tar.gz -C /box \
    && test -x /box/box && test -x /box/strands-box-contain-trampoline \
    && test -x /box/strands-box-sock-alias

FROM public.ecr.aws/docker/library/python:3.12.11-slim-bookworm@sha256:519591d6871b7bc437060736b9f7456b8731f1499a57e22e6c285135ae657bf7
RUN apt-get update && apt-get install -y --no-install-recommends bubblewrap libseccomp2 git curl ripgrep ca-certificates \
    && rm -rf /var/lib/apt/lists/* && useradd --uid 1000 --create-home app
# The gateway still denies IPv6. Prefer A records for dual-stack public hosts.
RUN printf 'precedence ::ffff:0:0/96 100\n' > /etc/gai.conf
COPY --from=builder /opt /opt
COPY --from=builder /app/adapter /app/adapter
COPY --from=box-binary /box /opt/strands-box
# The supervisor never uses the agent's dependency environment. This environment
# is outside /opt and is not mounted into the sandbox.
COPY runtime/requirements.txt /tmp/harness-requirements.txt
RUN python -m venv /harness-venv \
    && /harness-venv/bin/pip install --no-cache-dir -r /tmp/harness-requirements.txt
WORKDIR /app
COPY common /app/common
COPY runtime /app/runtime
RUN /harness-venv/bin/python -m compileall -q /app/runtime /app/common /app/adapter /usr/local/lib/python3.12
ENV PATH=/harness-venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    AGENT_ADAPTER_MANIFEST=/app/adapter/manifest.json AGENT_SANDBOX=box \
    SNAPPROFILE=0 SNAPSHOT_WARMUP=0
USER 1000:1000
EXPOSE 8080
CMD ["uvicorn", "runtime.server:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
