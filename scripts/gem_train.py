"""Fit a two-view spatial readout to the frozen GEM ACT ResNet, in metres."""
import argparse
import json
from pathlib import Path
import numpy as np
import torch
from PIL import Image
from gem_act import GemACT, REVISION


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('checkpoint', type=Path)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--device', default='cpu')
    args = parser.parse_args()
    torch.set_num_threads(4)
    model = GemACT(args.checkpoint, args.device)
    rows = [json.loads(line) for line in (args.dataset/'manifest.jsonl').read_text().splitlines()]
    assert len(rows) >= 100 and all(r['stage']=='survey' and r['positions']==rows[0]['positions'] for r in rows)
    x = np.empty((len(rows), 2*512*15*20), dtype=np.float32)
    y = np.array([r['ball']['p'][:2] for r in rows], dtype=np.float64)
    for i, row in enumerate(rows):
        with Image.open(args.dataset/row['head']) as head, Image.open(args.dataset/row['wrist']) as wrist:
            x[i] = model.features(head, wrist).ravel()
    n = len(x)*4//5
    # Dual ridge keeps the training solve small. Reserve the last fifth as unseen poses.
    x -= x[:n].mean(axis=0)
    gram = x[:n] @ x[:n].T
    centre = y[:n].mean(axis=0)
    dual = np.linalg.solve(gram + np.eye(n)*np.trace(gram)/n*.001, y[:n]-centre)
    weights = x[:n].T @ dual.astype(np.float32)
    error = 1000*np.linalg.norm(x[n:] @ weights + centre - y[n:],axis=1)
    print(len(error), 'held out. Median, p95 and worst XY error in mm:', np.percentile(error,[50,95,100]))
    # Reconstruct the input mean from the first training observation without retaining a second full matrix.
    with Image.open(args.dataset/rows[0]['head']) as head, Image.open(args.dataset/rows[0]['wrist']) as wrist:
        bias = centre - (model.features(head,wrist).ravel()-x[0]) @ weights
    np.savez_compressed(args.output, weights=weights, bias=bias, revision=REVISION, survey=rows[0]['positions'])


if __name__ == '__main__':
    main()
