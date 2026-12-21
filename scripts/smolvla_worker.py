#!/usr/bin/env python3
"""Read only paired images and poses on stdin. No network or actuator access."""
import argparse
import base64
import json
from pathlib import Path
import sys
import time

import torch
from smolvla_model import GemPolicy, TASK


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    args = parser.parse_args()
    torch.set_num_threads(4)
    policy = GemPolicy(args.directory, args.device)
    hardware = torch.cuda.get_device_name() if args.device == "cuda" else "CPU"
    print(json.dumps(dict(ready=True, hardware=hardware, task=TASK, torch=torch.__version__)), flush=True)
    while line := sys.stdin.buffer.readline(1024*1024):
        request = json.loads(line)
        images = {key: base64.b64decode(value, validate=True) for key, value in request["images"].items()}
        start = time.monotonic()
        target, confidence = policy.predict(request["positions"], images)
        elapsed = round((time.monotonic()-start)*1000, 1)
        print(json.dumps(dict(id=request["id"], target=target, confidence=confidence, compute_ms=elapsed),
                         allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
