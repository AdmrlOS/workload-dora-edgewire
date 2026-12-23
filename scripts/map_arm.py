"""Relate recorded encoder changes to observed 2D landmarks. Offline only.

This bench has a fixed viewpoint and four encoders. Pixel shifts depend on the
reference image and joint posture. The output is unsuitable as a set of
limits, actuator commands, or an absolute camera-to-arm calibration.
"""

import argparse
from bisect import bisect_left
import csv
import hashlib
import math
from pathlib import Path

if __package__:
    from .arm_landmarks import gray, locate, relative
else:
    from arm_landmarks import gray, locate, relative


MOTORS = ('j1_turns', 'sts1', 'sts2', 'sts3')
SCALE = (45, 360 / 4096, 360 / 4096, 360 / 4096)
MARKERS = ('near_bolts', 'black_port', 'elbow_bolts')
# Selection thresholds for a compact visual review, not motor deadbands.
SAMPLE_DEG = 0.25
PAIR_SECONDS = 0.125


def raw(row):
    p = tuple(float(row[k]) for k in MOTORS)
    if not all(map(math.isfinite, p)) or not all(t.is_integer() and 0 <= t <= 4095 for t in p[1:]):
        raise ValueError('Invalid encoder value')
    return p


def change(start, end):
    delta = [round((b - a) * scale, 5) for a, b, scale in zip(start, end, SCALE, strict=True)]
    if any(abs(v) >= 180 for v in delta):
        raise ValueError('Ambiguous angle or encoder wrap')
    return delta


def load_table(path):
    with path.open(newline='') as f:
        rows = list(csv.DictReader(f))
    times = [float(row['elapsed_s']) for row in rows]
    if (
        len(rows) < 2
        or not all(map(math.isfinite, times))
        or any(not 0 < b - a <= 0.75 for a, b in zip(times, times[1:]))
    ):
        raise ValueError(f'Missing or discontinuous timeline in {path.name}')
    return rows, times


def nearest(times, t):
    i = bisect_left(times, t)
    j = min(range(max(i - 1, 0), min(i + 1, len(times))), key=lambda k: abs(t - times[k]))
    return j if abs(times[j] - t) <= PAIR_SECONDS else None


def select(positions, times):
    """Keep significant changes even when the final position returns to the start."""
    last = 0
    yield 0
    for i, p in enumerate(positions[1:], 1):
        delta = change(positions[last], p)
        if i == len(positions) - 1 or times[i] - times[last] >= 5 or max(map(abs, delta)) >= SAMPLE_DEG:
            yield i
            last = i


def frame(video, row):
    video.seek(int(row['byte_start']))
    size = int(row['size'])
    if not 4 <= size <= 2 * 1024**2:
        raise ValueError('Invalid JPEG size')
    data = video.read(size)
    if len(data) != size or hashlib.sha256(data).hexdigest()[:16] != row['digest']:
        raise ValueError('Camera frame failed integrity check')
    return data


def analyze(folder, reference):
    enc, times = load_table(folder / 'encoders.csv')
    frames, ft = load_table(folder / 'frames.csv')
    if any(int(row['fault']) for row in enc):
        raise ValueError('Motor fault recorded')
    stamps = [int(row['feedback_ms']) for row in enc]
    if any(not 0 < b - a <= 750 for a, b in zip(stamps, stamps[1:])):
        raise ValueError('Invalid motor timestamp sequence')
    positions = [raw(r) for r in enc]
    degrees = [change(positions[0], p) for p in positions]
    template = gray(reference)
    base = locate(template, template)
    if not all(base.get(name, {}).get('accepted') for name in ('post', 'housing', *MARKERS)):
        raise ValueError('Reference must show this bench at the expected fixed camera coordinates')
    with (folder / 'scene.mjpg').open('rb') as video:
        prev = 0
        for i in select(positions, times):
            j = nearest(ft, times[i])
            changed = [
                k for k, v in zip(MOTORS, change(positions[prev], positions[i])) if abs(v) >= SAMPLE_DEG
            ]
            row = dict(
                elapsed_s=times[i],
                unix_s=enc[i]['unix_s'],
                feedback_ms=stamps[i],
                frame=None,
                pair_skew_ms=None,
                changed_over_threshold=','.join(changed) or 'none',
                status='unpaired',
            )
            row.update(zip(MOTORS, positions[i]))
            for k, v in zip(MOTORS, degrees[i]):
                row[k.removesuffix('_turns') + '_from_start_deg'] = v
            shifts = {}
            if j is not None:
                row.update(frame=frames[j]['frame'], pair_skew_ms=round((ft[j] - times[i]) * 1000, 2))
                stable, shifts = relative(base, locate(template, frame(video, frames[j])))
                row['status'] = (
                    'camera shifted or obscured'
                    if not stable
                    else ('matched' if len(shifts) == 3 else 'incomplete landmarks')
                )
            for name in MARKERS:
                row[name + '_dx_px'], row[name + '_dy_px'] = shifts.get(name, (None, None))
            yield row
            prev = i


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--reference', type=Path, required=True, help='Original fixed-view bench JPEG')
    parser.add_argument('--output', type=Path, required=True, help='New measurement CSV')
    options = parser.parse_args()
    rows = list(analyze(options.folder, options.reference))
    with options.output.open('x', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    print(f'{len(rows)} observations, {sum(r["status"] == "matched" for r in rows)} complete visual matches')


if __name__ == '__main__':
    main()
