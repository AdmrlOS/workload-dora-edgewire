"""Run the actual Dora dataflow on loopback without a container."""
import os
from pathlib import Path
import shutil
import sys
import tempfile

import dora


def main():
    root = Path(__file__).resolve().parents[1]
    records = root / "build" / "gem-preview"
    records.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Dora uses python3 on PATH for Python nodes. Keep them in the same
    # environment as the launcher and its pinned dora-rs installation.
    os.environ.update(
        PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"],
        PYTHONPATH=str(root),
        VIRTUAL_ENV=sys.prefix,
        DORA_PREVIEW_DIR=str(records),
        PORT="18088", DATAGRAM_PORT="18089", FOXGLOVE_PORT="18768",
        IMAGE_REVISION="gem-preview", GEM_INITIAL_SCENE="blocks", GEM_ARM_DEMO="1",
    )
    with tempfile.TemporaryDirectory(prefix="dora-gem-") as tmp:
        runtime = Path(tmp)
        shutil.copy(root / "dataflow.yml", runtime)
        (runtime / "dora_arm").symlink_to(root / "dora_arm", target_is_directory=True)
        os.chdir(runtime)
        print("GEM simulator  http://127.0.0.1:18088/   Foxglove  ws://127.0.0.1:18768", flush=True)
        dora.run("dataflow.yml")


if __name__ == "__main__":
    main()
