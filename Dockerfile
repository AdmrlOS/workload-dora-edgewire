# Pin the model separately so a dashboard edit never invalidates the weights.
FROM scratch AS language-weights
ADD --checksum=sha256:b139949c5bd74937ad8ed8c8cf3d9ffb1e99c866c823204dc42c0d91fa181897 \
    https://huggingface.co/unsloth/Qwen3-1.7B-GGUF/resolve/d7f544eead698dbd1f15126ef60b45a1e1933222/Qwen3-1.7B-Q4_K_M.gguf /planner.gguf

FROM debian:trixie-slim@sha256:a29215f6a35e51e22adffa17f89e9d2ef06214e64a2bad10d765c46aea49f11f AS llama-build
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl cmake g++ ninja-build xz-utils \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN curl -fsSL --retry 3 'https://codeload.github.com/ggml-org/llama.cpp/tar.gz/a498c75ad1d7019bc2cc1e5d83e11bb8a062861f' -o /tmp/source.tar.gz \
    && echo '06354274b1b5d48d21eac4d796ea4dd5114b23c3ea52ef63e804c3d3ef5e1b05  /tmp/source.tar.gz' | sha256sum -c - \
    && tar xzf /tmp/source.tar.gz --strip-components=1
# On arm64, fetch pinned NVIDIA CUDA 13.0 SBSA redistributables and build dynamic
# CPU + Orin sm_87 CUDA backends (GGML_BACKEND_DL=ON) so CPU-only hosts and CI run
# without CUDA libs while Orin loads libggml-cuda.so against cu13 + host libcuda.so.1.
RUN if [ "$TARGETARCH" = arm64 ]; then \
      mkdir -p /opt/cuda; \
      base="https://developer.download.nvidia.com/compute/cuda/redist"; \
      for spec in \
        "cuda_nvcc/linux-sbsa/cuda_nvcc-linux-sbsa-13.0.48-archive.tar.xz|3146cee5148535cb06ea5727b6cc1b0d97a85838d1d98514dc6a589ca38e1495" \
        "cuda_crt/linux-sbsa/cuda_crt-linux-sbsa-13.0.48-archive.tar.xz|f50e86885ab56ae1b8ea4d908ede5a7995131d768c4458c2252f96c1c281c7ed" \
        "libnvvm/linux-sbsa/libnvvm-linux-sbsa-13.0.48-archive.tar.xz|9eaf1f43a44754221e61c19381f7c96563a566b9dc137b96edc28233fba146b2" \
        "cuda_cudart/linux-sbsa/cuda_cudart-linux-sbsa-13.0.48-archive.tar.xz|796da98c6868eb8aa0de5c28f4fb7fb77c2250cd91c9a763a2169faec95fc5dc" \
        "cuda_cccl/linux-sbsa/cuda_cccl-linux-sbsa-13.0.50-archive.tar.xz|c132e5656e0aa7cb52b4deeb4195adc15ab0763193fc0a90e35a8329f5c22dd1" \
        "cuda_nvml_dev/linux-sbsa/cuda_nvml_dev-linux-sbsa-13.0.39-archive.tar.xz|1508d13bad46d6d801aafd4f668c76e407b6adc4b7278059eabc80d103b9bb56" \
        "libcublas/linux-sbsa/libcublas-linux-sbsa-13.0.0.19-archive.tar.xz|7bda038435dad7289fd67d25c8a683d139e51eaa7528bfc3bf73bebee45f8c5f"; \
      do \
        rel="${spec%%|*}"; sha="${spec##*|}"; fn="/tmp/$(basename "$rel")"; \
        curl -fsSL --retry 3 "$base/$rel" -o "$fn"; \
        echo "$sha  $fn" | sha256sum -c -; \
        tar -xJf "$fn" -C /opt/cuda --strip-components=1; \
        rm -f "$fn"; \
      done; \
      ln -snf lib /opt/cuda/lib64; \
      export PATH="/opt/cuda/bin:$PATH" CUDAToolkit_ROOT="/opt/cuda"; \
      cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_SHARED_LIBS=ON -DGGML_BACKEND_DL=ON \
        -DCUDAToolkit_ROOT=/opt/cuda -DCMAKE_CUDA_COMPILER=/opt/cuda/bin/nvcc \
        -DCMAKE_CUDA_ARCHITECTURES=87 \
        -DCMAKE_CUDA_FLAGS="-I/opt/cuda/include -I/opt/cuda/include/cccl" \
        -DCMAKE_CXX_FLAGS="-I/opt/cuda/include -I/opt/cuda/include/cccl" \
        -DCMAKE_INSTALL_RPATH='$ORIGIN:/data/dora-arm/smolvla/gpu/lib/python3.13/site-packages/nvidia/cu13/lib:/run/admiral/nvidia/lib:/run/admrl/cuda-shim/lib' \
        -DCMAKE_BUILD_WITH_INSTALL_RPATH=ON \
        -DCMAKE_EXE_LINKER_FLAGS="-L/opt/cuda/lib" \
        -DCMAKE_SHARED_LINKER_FLAGS="-L/opt/cuda/lib" \
        -DGGML_CUDA=ON -DGGML_CUDA_FA_ALL_QUANTS=OFF \
        -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DGGML_CPU_ARM_ARCH=armv8.2-a+dotprod+fp16 \
        -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON; \
      cmake --build build --target llama-server ggml-cpu ggml-cuda -j"$(nproc)"; \
      mkdir -p /out/lib/llama /out/bin; \
      cp -a build/bin/llama-server build/bin/lib*.so* /out/lib/llama/; \
      find /out/lib/llama -maxdepth 1 -type f -exec strip --strip-unneeded {} +; \
      ln -s /usr/local/lib/llama/llama-server /out/bin/llama-server; \
      /out/lib/llama/llama-server --version; \
    else \
      cmake -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
        -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF -DLLAMA_OPENSSL=OFF \
        -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON; \
      cmake --build build --target llama-server -j"$(nproc)"; \
      mkdir -p /out/lib/llama /out/bin; \
      install -Dm755 build/bin/llama-server /out/lib/llama/llama-server; \
      strip /out/lib/llama/llama-server; \
      ln -s /usr/local/lib/llama/llama-server /out/bin/llama-server; \
      /out/lib/llama/llama-server --version; \
    fi

FROM debian:trixie-slim@sha256:a29215f6a35e51e22adffa17f89e9d2ef06214e64a2bad10d765c46aea49f11f AS language-runtime
COPY --from=llama-build /out/lib/llama/ /usr/local/lib/llama/
COPY --from=llama-build /out/bin/llama-server /usr/local/bin/llama-server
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
COPY --from=language-runtime /usr/local/lib/llama/ /usr/local/lib/llama/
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
