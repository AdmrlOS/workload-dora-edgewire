"""Fetch only the pinned public GEM X-VLA weights, statistics and tokenizer."""

import argparse
import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen


MODEL_ID = "jclinton1/xvla-gem-stack-blocks-three-2cam-full-bnb-100k"
REVISION = "6129cf5aeaede83a69531d654e76b7511ae55ae8"
MODEL_BASE = f"https://huggingface.co/{MODEL_ID}/resolve/{REVISION}"
BART_BASE = "https://huggingface.co/facebook/bart-large/resolve/cb48c1365bd826bd521f650dc2e0940aee54720c"
STATS_FILE = "policy_postprocessor_step_0_unnormalizer_processor.safetensors"
FILES = {
    "tokenizer.json": (BART_BASE, "847bbeab6174d66a88898f729d52fa8d355fafe1bea101cf960dd404581df70e"),
    STATS_FILE: (MODEL_BASE, "385f820def300c5e5a49f79241a0ba236e03f2edd1e689b8f3dc705c9b02a7a3"),
    "model.safetensors": (MODEL_BASE, "b1d347e0194cfabe7ac408b4cf4601bb4e92c377f635e60cdf6bac632af1d93c"),
}


def verify(directory, name):
    path = Path(directory) / name
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != FILES[name][1]:
        raise ValueError(f"Unexpected X-VLA file at {path}. Use a separate directory per model.")
    return path


def setup(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for name, (base, expected) in FILES.items():
        target = directory / name
        if target.exists():
            verify(directory, name)
            print(f"Verified {name}", flush=True)
            continue
        print(f"Downloading {name}", flush=True)
        with NamedTemporaryFile(dir=directory, delete=False) as output:
            partial = Path(output.name)
            try:
                digest = hashlib.sha256()
                with urlopen(f"{base}/{name}", timeout=120) as source:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        digest.update(block)
                        output.write(block)
                if digest.hexdigest() != expected:
                    raise ValueError(f"SHA256 mismatch for {name}")
                output.close()
                partial.replace(target)
            finally:
                partial.unlink(missing_ok=True)
        print(f"Verified {name}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    setup(parser.parse_args().directory)
