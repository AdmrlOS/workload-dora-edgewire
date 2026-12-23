"""Local 2-D landmark comparisons for the fixed 1280 x 720 bench camera.

Coordinates are image pixels (x right, y down). No depth, angle, joint identity
or physical clearance can be inferred from a patch shift alone. Requires
NumPy and djpeg. Accepts path-like objects or JPEG bytes.
"""

import subprocess
from pathlib import Path
import numpy as np

# x, y, half-width, half-height, search radius, minimum match, runner-up margin
PATCHES = {
    'post': (1034, 514, 25, 26, 22, 0.88, 0.08),
    'housing': (1076, 215, 30, 38, 22, 0.88, 0.08),
    'near_bolts': (872, 275, 39, 35, 82, 0.50, 0.06),
    'black_port': (614, 326, 24, 24, 98, 0.78, 0.12),
    'elbow_bolts': (390, 404, 35, 31, 102, 0.50, 0.02),
}


def gray(source):
    if isinstance(source, np.ndarray):
        if source.shape != (720, 1280):
            raise ValueError('expected 1280 x 720 grayscale')
        return source.astype(float, copy=False)
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    raw = subprocess.check_output(['djpeg', '-grayscale'], input=data)
    h, w, m, pix = raw.split(b'\n', 3)
    if (h, w, m) != (b'P5', b'1280 720', b'255'):
        raise ValueError('expected 1280 x 720 JPEG')
    return np.frombuffer(pix, dtype='uint8').reshape(720, 1280).astype(float)


def ncc(t, s):
    t = t - t.mean()
    m, n = t.shape
    H, W = s.shape

    def box(a):
        z = np.pad(a.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
        return z[m:, n:] - z[m:, :-n] - z[:-m, n:] + z[:-m, :-n]

    f = np.fft.rfft2
    cross = np.fft.irfft2(f(s) * np.conj(f(t, s=s.shape, axes=(0, 1))), s=s.shape, axes=(0, 1))
    return cross[: H - m + 1, : W - n + 1] / np.sqrt(
        np.maximum(1, box(s * s) - box(s) ** 2 / t.size) * (t * t).sum()
    )


def match(a, b, x, y, w, h, r):
    t = a[y - h : y + h, x - w : x + w]
    roi = b[y - h - r : y + h + r, x - w - r : x + w + r]
    if t.std() < 3 or roi.shape != (2 * (h + r), 2 * (w + r)):
        return None
    c = ncc(t, roi)
    i, j = np.unravel_index(c.argmax(), c.shape)
    score = float(c[i, j])
    c[max(i - 12, 0) : i + 13, max(j - 12, 0) : j + 13] = -2
    return int(x + j - r), int(y + i - r), score, score - float(c.max())


def centroid(im, x, y, r, cutoff):
    patch = im[y - r : y + r + 1, x - r : x + r + 1]
    weight = np.maximum(cutoff - patch, 0)
    total = weight.sum()
    if not total:
        return None
    return [
        c + float(np.arange(-r, r + 1) @ a / total) for c, a in zip((x, y), (weight.sum(0), weight.sum(1)))
    ]


def bolt_center(im, x, y, slope):
    # The bolt rows can spread apart as the face turns towards the camera.
    # Check all four holes individually, including geometry and contrast.
    points = []
    for j in (-1, 1):
        for i in (-1, 1):
            cx, cy = round(x + i * 19 - j * slope / 3), round(y + j * 17 + i * slope / 2)
            for r in (13, 11):
                pos = centroid(im, cx, cy, r, 225)
                if pos is None:
                    return None
                cx, cy = map(round, pos)
            if not 65 <= (im[cy - 11 : cy + 12, cx - 11 : cx + 12] < 215).sum() <= 260:
                return None
            points.append(pos)
    a, b, c, d = np.array(points)
    if max(abs(a + d - b - c)) > 4 or not (
        31 < b[0] - a[0] < 46
        and 22 < c[1] - a[1] < 46
        and abs(b[1] - a[1] - slope) < 8
        and abs(c[0] - a[0]) < 16
    ):
        return None
    return [round(float(v), 1) for v in np.mean(points, axis=0)]


def locate(reference, source):
    b = gray(source)
    a = gray(reference)
    result = {}
    for name, (x, y, w, h, r, minimum, margin) in PATCHES.items():
        hit = match(a, b, x, y, w, h, r)
        if not hit:
            continue
        u, v, s, gap = hit
        back = match(b, a, u, v, w, h, r)
        if back is None:
            continue
        ix, iy, s2, gap2 = back
        valid = min(s, s2) >= minimum and min(gap, gap2) >= margin and max(abs(x - ix), abs(y - iy)) <= 3
        if name.endswith('bolts'):
            pos = bolt_center(b, u, v, 9 if name == 'elbow_bolts' else -9)
            if pos:
                u, v = pos
            else:
                valid = False
        elif name == 'black_port':
            pos = centroid(b, u, v, 15, 130)
            if pos and 120 <= (b[v - 15 : v + 16, u - 15 : u + 16] < 130).sum() <= 405:
                u, v = map(lambda z: round(z, 1), pos)
            else:
                valid = False
        result[name] = dict(
            x=u,
            y=v,
            ncc=round(min(s, s2), 3),
            margin=round(min(gap, gap2), 3),
            reverse_px=max(abs(x - ix), abs(y - iy)),
            accepted=valid,
        )
    return result


def relative(a, b):
    """Accept one fixed camera translation of at most two pixels."""
    raw = {
        k: [b[k][axis] - a[k][axis] for axis in ('x', 'y')]
        for k in a
        if k in b and a[k]['accepted'] and b[k]['accepted']
    }
    stable = (
        'post' in raw and 'housing' in raw and max(abs(i) for k in ('post', 'housing') for i in raw[k]) <= 2
    )
    delta = (
        {
            name: [round(d - p, 1) for d, p in zip(move, raw['post'])]
            for name, move in raw.items()
            if name not in ('post', 'housing')
        }
        if stable
        else {}
    )
    return stable, delta
