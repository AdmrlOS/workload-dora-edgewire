# Pin the model separately so a dashboard edit never invalidates the weights.
FROM scratch AS language-weights
ADD --checksum=sha256:b139949c5bd74937ad8ed8c8cf3d9ffb1e99c866c823204dc42c0d91fa181897 \
    https://huggingface.co/unsloth/Qwen3-1.7B-GGUF/resolve/d7f544eead698dbd1f15126ef60b45a1e1933222/Qwen3-1.7B-Q4_K_M.gguf /planner.gguf

FROM debian:trixie-slim@sha256:a29215f6a35e51e22adffa17f89e9d2ef06214e64a2bad10d765c46aea49f11f AS llama-build
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl cmake g++ make
WORKDIR /src
RUN curl -fsSL --retry 3 'https://codeload.github.com/ggml-org/llama.cpp/tar.gz/a498c75ad1d7019bc2cc1e5d83e11bb8a062861f' -o /tmp/source.tar.gz \
    && echo '06354274b1b5d48d21eac4d796ea4dd5114b23c3ea52ef63e804c3d3ef5e1b05  /tmp/source.tar.gz' | sha256sum -c - \
    && tar xzf /tmp/source.tar.gz --strip-components=1
# Portable ARMv8.2 (Orin) build, no host-native flags, network download support or GPU dependency.
RUN if [ "$TARGETARCH" = arm64 ]; then cpu="-DGGML_CPU_ARM_ARCH=armv8.2-a+dotprod+fp16"; fi \
    && cmake -B build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
       -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DLLAMA_OPENSSL=OFF \
       -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON $cpu \
    && cmake --build build --target llama-server -j4 \
    && strip build/bin/llama-server && build/bin/llama-server --version

FROM debian:trixie-slim@sha256:a29215f6a35e51e22adffa17f89e9d2ef06214e64a2bad10d765c46aea49f11f AS language-runtime
COPY --from=llama-build /src/build/bin/llama-server /usr/local/bin/llama-server
COPY --from=language-weights --chmod=0444 /planner.gguf /opt/llm/qwen3-1.7b-q4_k_m.gguf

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
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates libgcc-s1 libstdc++6 python3-venv tini util-linux \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 dora \
    && useradd --no-create-home --uid 10001 --gid 10001 dora \
    && install -d -m 0750 -o 10001 -g 10001 /data/dora-arm \
    && python3 -m venv /opt/venv
WORKDIR /opt/demo
ENV PATH=/opt/venv/bin:$PATH PYTHONPATH=/opt/demo PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 PORT=8080
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements.txt
COPY --from=dora-cli /out/dora /usr/local/bin/dora
COPY --from=language-runtime /usr/local/bin/llama-server /usr/local/bin/llama-server
COPY --from=language-runtime /opt/llm/ /opt/llm/
RUN llama-server --version
COPY dataflow.yml .
COPY dora_arm/ dora_arm/
COPY scripts/entrypoint.py scripts/policy_demo.py scripts/
COPY scripts/gem_act.py scripts/gem_setup.py scripts/gem_xvla.py scripts/gem_xvla_setup.py scripts/gem_worker.py scripts/gem_reach.py scripts/
COPY models/gem-act/ball.npz models/gem-act/
COPY www/ www/
COPY foxglove/ foxglove/
COPY tests/ tests/
COPY LICENSE NOTICE ./
COPY licenses/ licenses/
RUN dora --version && GEM_LLM_MODEL=/nonexistent python -m unittest discover -s tests
ARG IMAGE_REVISION=development
LABEL org.opencontainers.image.title="Dora × EdgeWire GEM arm simulator" \
      org.opencontainers.image.description="GEM and PincOpen simulation with wrist and bench cameras, EdgeWire and Foxglove" \
      org.opencontainers.image.vendor="Admiral" \
      org.opencontainers.image.revision="${IMAGE_REVISION}" \
      org.opencontainers.image.licenses="Apache-2.0 AND MIT AND CC-BY-NC-SA-4.0 AND CC-BY-SA-4.0"
ENV IMAGE_REVISION=${IMAGE_REVISION} GEM_INITIAL_SCENE=blocks OPENBLAS_NUM_THREADS=1
EXPOSE 8080/tcp 8081/udp 8765/tcp
HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=3 \
    CMD python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8080/healthz', timeout=2).close()"
ENTRYPOINT ["/usr/bin/tini", "-g", "--", "/opt/venv/bin/python", "/opt/demo/scripts/entrypoint.py"]
