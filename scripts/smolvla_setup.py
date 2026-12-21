#!/usr/bin/env python3
"""Rebuild a standalone simulator model directory. Python 3.13, no motor APIs."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import urllib.request
import venv

# The CUDA build is for the 13.2-capable Jetson staging profile, Python 3.13.
TORCH_CUDA = "https://download-r2.pytorch.org/whl/cu132/torch-2.14.1%2Bcu132-cp313-cp313-manylinux_2_28_aarch64.whl#sha256=b7c689c28eb093830b520a52ecd5ecd347998a9270d932e45f519e6160570dc0"
ASSETS = [
    ("model.safetensors", "https://huggingface.co/lerobot/smolvla_base/resolve/5e8d12a6e2975b0e5e5fce7c8caf47c371d257b6/model.safetensors",
     "7cd549ac2351fb069c0ddb3c34ad2d09cfc92b56a15dccdfc2e41467aaca01eb"),
    ("tokenizer.json", "https://huggingface.co/HuggingFaceTB/SmolVLM2-500M-Video-Instruct/resolve/4cde9d208e19519c36917aa170fffc7e381aa0ad/tokenizer.json",
     "5ece781dc8d2b2f3e2f289ca0ae50b17cfc27dd27bfe7971bb8241e0b964331a"),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--runtime", choices=["cuda", "cpu"], default="cpu")
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    root = args.directory.resolve()
    if not args.verify_only:
        root.mkdir(parents=True, exist_ok=True)
    for name, uri, digest in ASSETS:
        path = root/name
        if not path.exists() and not args.verify_only:
            partial = root/(name+".partial")
            print(f"Downloading {name}", flush=True)
            with urllib.request.urlopen(uri, timeout=120) as response, partial.open("wb") as f:
                while data := response.read(1024*1024):
                    f.write(data)
            with partial.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                    raise ValueError(f"Checksum mismatch for {name}")
            partial.replace(path)
        else:
            with path.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                    raise ValueError(f"Checksum mismatch for {name}")
    cuda = args.runtime == "cuda"
    folder = root/("gpu" if cuda else "venv")
    python = folder/"bin/python"
    if not args.verify_only:
        if not python.exists():
            venv.create(folder, with_pip=True)
        temp = root/"tmp"
        temp.mkdir(exist_ok=True)
        subprocess.run([str(python), "-m", "pip", "install", "--only-binary=:all:", "--no-cache-dir",
                        "--timeout", "120", TORCH_CUDA if cuda else "torch==2.9.1",
                        "pillow==12.1.1", "safetensors==0.7.0", "numpy==2.3.5", "tokenizers==0.22.2"],
                       env={**os.environ, "TMPDIR": str(temp)}, check=True)
    probe = ("import torch,tokenizers,numpy,PIL,safetensors; print(torch.__version__); "
             "x=torch.randn(100,100,device=sys.argv[1]); assert (x@x).isfinite().all().item(); "
             "print(torch.cuda.get_device_name() if x.is_cuda else 'CPU')")
    subprocess.run([str(python), "-c", "import sys; "+probe, args.runtime], check=True)


if __name__ == "__main__":
    main()
