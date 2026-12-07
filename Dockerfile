FROM debian:trixie-slim@sha256:a29215f6a35e51e22adffa17f89e9d2ef06214e64a2bad10d765c46aea49f11f AS dora-cli
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
RUN case "$TARGETARCH" in \
        arm64) target=aarch64; digest=132a8c4c0d9e988cadcd2112c7a6b8483ccc9134d54d2643de42c4b4dc583d31 ;; \
        amd64) target=x86_64; digest=ba28decf95f0de9d0d242e1e3630e499afc6b59c1c31f00343b94240a7a60fb6 ;; \
        *) exit 1 ;; \
    esac \
    && curl -fSL --retry 3 "https://github.com/dora-rs/dora/releases/download/v1.2.0/dora-cli-$target-unknown-linux-gnu.tar.gz" -o /tmp/dora.tar.gz \
    && echo "$digest  /tmp/dora.tar.gz" | sha256sum -c - \
    && mkdir /tmp/dora \
    && tar -xzf /tmp/dora.tar.gz -C /tmp/dora \
    && install -Dm755 "$(find /tmp/dora -type f -name dora -print -quit)" /out/dora

FROM debian:trixie-slim@sha256:a29215f6a35e51e22adffa17f89e9d2ef06214e64a2bad10d765c46aea49f11f
ARG IMAGE_REVISION=development
LABEL org.opencontainers.image.title="Dora × EdgeWire arm teleoperation" \
      org.opencontainers.image.description="Dora dataflow for simulated arm teleoperation with EdgeWire and Foxglove" \
      org.opencontainers.image.vendor="Admiral" \
      org.opencontainers.image.revision="${IMAGE_REVISION}" \
      org.opencontainers.image.licenses="Apache-2.0"
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates libgcc-s1 libstdc++6 python3-venv tini util-linux \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 dora \
    && useradd --no-create-home --uid 10001 --gid 10001 dora \
    && install -d -m 0750 -o 10001 -g 10001 /data/dora-arm /run/dora-arm \
    && python3 -m venv /opt/venv
WORKDIR /opt/demo
ENV PATH=/opt/venv/bin:$PATH PYTHONPATH=/opt/demo PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 IMAGE_REVISION=${IMAGE_REVISION} PORT=8080
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements.txt
COPY --from=dora-cli /out/dora /usr/local/bin/dora
COPY dataflow.yml .
COPY dora_arm/ dora_arm/
RUN cp dataflow.yml /run/dora-arm/ && ln -s /opt/demo/dora_arm /run/dora-arm/dora_arm
COPY scripts/entrypoint.py scripts/entrypoint.py
COPY www/ www/
COPY foxglove/ foxglove/
COPY tests/ tests/
COPY LICENSE NOTICE ./
COPY licenses/ licenses/
RUN dora --version && python -m unittest discover -s tests
EXPOSE 8080/tcp 8081/udp 8765/tcp
HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=3 \
    CMD python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8080/healthz', timeout=2).close()"
ENTRYPOINT ["/usr/bin/tini", "-g", "--", "/opt/venv/bin/python", "/opt/demo/scripts/entrypoint.py"]
