#!/usr/bin/env python3
"""Imitation learning from paired GEM views. Trial 0 is reserved for evaluation."""
import argparse
import json
from pathlib import Path
import time

import numpy as np
import torch
from smolvla_model import MODEL_SHA, TASK, SmolVLA


def extract(records, root, directory, size, device):
    train = np.array([r["positions"] for r in records if r["trial"] != 0])
    mean, scale = train.mean(0), train.std(0).clip(.01)
    model = SmolVLA(directory, device, size)
    features = []
    for i, r in enumerate(records):
        images = {key: (root/r[key]).read_bytes() for key in ("head", "wrist")}
        t = time.monotonic()
        features.append(model.features(images, (np.asarray(r["positions"])-mean)/scale))
        print(i, r["stage"], round(time.monotonic()-t, 3), flush=True)
    return dict(features=np.asarray(features), mean=mean, scale=scale)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--directory", type=Path, default=Path("."))
    parser.add_argument("--device", choices=["mps", "cpu"], default="cpu")
    parser.add_argument("--size", type=int, default=256)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--output", type=Path, default=Path("gem.npz"))
    args = parser.parse_args()
    torch.set_num_threads(args.threads)
    records = [json.loads(row) for row in (args.data/"manifest.jsonl").read_text().splitlines()]
    pack = extract(records, args.data, args.directory, args.size, args.device)
    fit(records, pack, args.size, args.output)


def fit(records, pack, size, output):
    # Train on varied demonstrations, hold out the entire nominal trajectory.
    from smolvla_model import representation, readout
    train = np.array([r["trial"] != 0 for r in records])
    stages = np.array([r["stage_index"] for r in records])
    targets = np.asarray([r["target"] for r in records])
    features = pack["features"].astype(np.float64)
    center = features[train].mean(0)
    x = representation(features[train], center)
    labels = np.eye(stages.max()+1)[stages[train]]
    if not labels.sum(0).all():
        raise ValueError("Missing training class")
    poses = labels.T@targets[train]/labels.sum(0)[:, None]
    bias = labels.mean(0)
    weights = x.T@np.linalg.solve(x@x.T+.16*np.eye(len(x)), labels-bias)
    head = dict(weights=weights, bias=bias, poses=poses, center=center,
                mean=pack["mean"], scale=pack["scale"], checkpoint=MODEL_SHA,
                size=size, task=TASK)
    for f, truth in zip(features[~train], targets[~train]):
        action, confidence = readout(f, head)
        print(f"Held out, p={confidence:.3f}, max joint error "
              f"{abs(action[:7]-truth[:7]).max():.4f} rad, gap error {abs(action[7]-truth[7])*1000:.2f} mm")
    np.savez_compressed(output, **head)
    print(f"Fitted {train.sum()} examples. Held out {(~train).sum()}. Saved {output}.")


if __name__ == "__main__":
    main()
