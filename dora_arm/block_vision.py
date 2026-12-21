"""Virtual RGB capture and independent tabletop vision for GEM fulfilment."""
import base64
import math
import time
import zlib

import numpy as np

from .blocks import SIZE, BLOCK_RGB as COLORS
from .model import GEOMETRY, joint_frames, transform, validate_positions


CAMERAS = ("head", "wrist")
WIDTH, HEIGHT = 640, 360


def _unit(v):
    return v / np.linalg.norm(v)


class _Camera:
    """Same pinhole model and mount frames as the WebGL optical views."""
    def __init__(self, name, wrist):
        lens = GEOMETRY["cameras"][name]
        frame = wrist if name == "wrist" else ([0, 0, 0], (0, 0, 0, 1))
        self.eye = np.array(transform(frame, lens["eye"]))
        rotation = ([0, 0, 0], frame[1])
        forward = _unit(np.array(transform(rotation, lens["forward"])))
        right = _unit(np.cross(forward, transform(rotation, lens["up"])))
        self.axes = np.stack((right, np.cross(forward, right), forward))
        self.focal = WIDTH / (2 * math.tan(math.radians(lens["hfov_deg"]) / 2))

    def project(self, points):
        xyz = (points - self.eye) @ self.axes.T
        uv = xyz[..., :2] * self.focal / np.maximum(xyz[..., 2:], .003)
        return uv + (WIDTH / 2, HEIGHT / 2), xyz[..., 2]


_CORNERS = np.array(list(np.ndindex(2, 2, 2))) * 2 - 1


class _Renderer:
    """Rasterize oriented boxes with per-pixel ray intersections and depth."""
    def __init__(self, camera):
        self.camera = camera
        self.rgb = np.empty((HEIGHT, WIDTH, 3), dtype=np.uint8)
        self.rgb[:] = (39, 51, 71)
        self.depth = np.full((HEIGHT, WIDTH), np.inf, dtype=np.float32)

    def box(self, center, size, color, rotation=None):
        camera = self.camera
        half = np.asarray(size) / 2
        axes = np.eye(3) if rotation is None else rotation
        uv, z = camera.project(center + (_CORNERS * half) @ axes.T)
        if z.max() < .003:
            return
        x0, y0 = np.maximum(0, np.floor(uv.min(0))).astype(int)
        x1, y1 = np.minimum((WIDTH, HEIGHT), np.ceil(uv.max(0))).astype(int)
        if x0 >= x1 or y0 >= y1:
            return

        # Intersect rays through pixel centres with the three pairs of parallel
        # faces in object space. Closest entry wins, including the moving jaws.
        u = (np.arange(x0, x1) + .5 - WIDTH / 2) / camera.focal
        v = (np.arange(y0, y1)[:, None] + .5 - HEIGHT / 2) / camera.focal
        origin = (camera.eye - center) @ axes
        dx, dy, dz = camera.axes @ axes
        entry, exit_ = [], []
        for i in range(3):
            ray = dx[i] * u + dy[i] * v + dz[i]
            ray[ray == 0] = 1e-12
            a, b = (-half[i] - origin[i]) / ray, (half[i] - origin[i]) / ray
            entry.append(np.minimum(a, b))
            exit_.append(np.maximum(a, b))
        front = np.maximum.reduce(entry)
        depth = self.depth[y0:y1, x0:x1]
        visible = (front >= .003) & (front <= np.minimum.reduce(exit_)) & (front < depth)
        depth[visible] = front[visible]
        pixels = self.rgb[y0:y1, x0:x1]
        for face, shade in enumerate((.53, .67, 1.)):
            pixels[visible & (entry[face] == front)] = np.asarray(color) * shade

    def arm(self, frames, gap, wrist_view):
        if not wrist_view:
            for (a, _), (b, _) in zip(frames, frames[1:]):
                direction = _unit(np.subtract(b, a))
                transverse = _unit(np.cross(direction, np.eye(3)[np.argmin(abs(direction))]))
                axes = np.column_stack((transverse, np.cross(direction, transverse), direction))
                self.box(np.add(a, b) / 2, (.032, .032, math.dist(a, b)),
                         (138, 154, 170), axes)
        wrist = frames[-1]
        axes = np.array([transform(([0, 0, 0], wrist[1]), v) for v in np.eye(3)]).T
        self.box(transform(wrist, [-.0119, 0, -.041]), (.037, .061, .055), (181, 192, 199), axes)
        for side in (-1, 1):
            center = transform(wrist, [-.0119, side * (gap / 2 + .004), -.106])
            self.box(center, (.019, .008, .068), (106, 117, 132), axes)


def render_pair(q, blocks):
    """Capture lossless RGB at one measured pose. No scene metadata crosses the wire."""
    q = validate_positions(list(q))
    frames = joint_frames(q)
    pair = {"positions": q}
    for name in CAMERAS:
        scene = _Renderer(_Camera(name, frames[-1]))
        for x, y in blocks["slots"]:
            scene.box([x, y, 0], (.042, .042, .002), (90, 109, 131))
            scene.box([x, y, .001], (.036, .036, .001), (56, 70, 87))
        for item in blocks["items"]:
            scene.box(item["p"], [blocks["size"]] * 3, COLORS[item["color"]])
        scene.arm(frames, q[7], name == "wrist")
        pair[name] = base64.b64encode(zlib.compress(scene.rgb.tobytes(), 1)).decode("ascii")
    return pair


def _decode(data):
    expected = WIDTH * HEIGHT * 3
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(base64.b64decode(data, validate=True), expected + 1)
    except (ValueError, TypeError, zlib.error) as exc:
        raise ValueError("Invalid virtual RGB capture") from exc
    if len(raw) != expected or not decoder.eof or decoder.unused_data:
        raise ValueError("Invalid virtual RGB frame length")
    return np.frombuffer(raw, np.uint8).reshape(HEIGHT, WIDTH, 3)


# Rectify both views onto a millimetre grid at the top of a resting cube.
# Only camera calibration, the measured pose and cube dimensions are known.
_ORIGIN = np.array([-.040, -.060])
_PITCH = .001
_SIDE = round(SIZE / _PITCH)
_XY = _ORIGIN + (np.indices((360, 440)).transpose(1, 2, 0)[:, :, ::-1] + .5) * _PITCH
_PLANE = np.dstack((_XY, np.full(_XY.shape[:2], SIZE)))


def _lookup(camera):
    uv, depth = camera.project(_PLANE)
    u, v = np.floor(uv).astype(np.int32).transpose(2, 0, 1)
    valid = (depth > .003) & (u >= 0) & (v >= 0) & (u < WIDTH) & (v < HEIGHT)
    return np.where(valid, v * WIDTH + u, -1)


def _scores(images, indices, device):
    # Each cell needs a sufficiently bright, saturated top face in at least
    # one view. The darker sides of cubes are below the reconstruction plane.
    indices[1] += np.where(indices[1] >= 0, WIDTH * HEIGHT, 0)
    if device == "cpu":
        rgb = images
        palette = np.asarray(list(COLORS.values()), np.float32)
    else:
        import torch
        rgb = torch.as_tensor(images, device=device)
        palette = torch.tensor(list(COLORS.values()), device=device, dtype=torch.float32)
        indices = torch.as_tensor(indices, device=device)
    pixels = rgb.reshape(-1, 3)[indices]
    hits = ((pixels[..., None, :] - palette) ** 2).sum(-1) < 45 ** 2
    mask = (hits & (indices >= 0)[..., None]).any(0)
    # Summed area tables give the evidence for every possible cube centre.
    if device == "cpu":
        counts = np.pad(mask.astype(np.int32), ((1, 0), (1, 0), (0, 0)))
    else:
        counts = torch.nn.functional.pad(mask.int(), (0, 0, 1, 0, 1, 0))
    s = counts.cumsum(0).cumsum(1)
    n = _SIDE
    scores = s[n:, n:] - s[n:, :-n] - s[:-n, n:] + s[:-n, :-n]
    return scores if device == "cpu" else scores.cpu().numpy()


def _peaks(scores):
    detections = []
    n = _SIDE
    for color, layer in zip(COLORS, scores.transpose(2, 0, 1)):
        while layer.max() >= .60 * n * n:
            y, x = np.unravel_index(layer.argmax(), layer.shape)
            # Centre the plateau when multiple adjacent pixels fit equally well.
            a, b = max(0, y - 3), max(0, x - 3)
            region = layer[a:y + 4, b:x + 4]
            dy, dx = np.where(region == layer[y, x])
            xy = _ORIGIN + (_SIDE / 2 + np.array([b + dx.mean(), a + dy.mean()])) * _PITCH
            detections.append({"color": color, "xy": xy.tolist()})
            layer[max(0, y - n):y + n, max(0, x - n):x + n] = 0
    return detections


def detect(pair, device="cpu"):
    """Localize visible cubes from RGB and pose only. Default CPU path needs NumPy."""
    start = time.perf_counter()
    wrist = joint_frames(validate_positions(pair["positions"]))[-1]
    images = np.stack([_decode(pair[name]) for name in CAMERAS])
    indices = np.stack([_lookup(_Camera(name, wrist)) for name in CAMERAS])
    detections = _peaks(_scores(images, indices, device))
    hardware = "CPU"
    if device != "cpu":
        import torch
        if torch.device(device).type == "cuda":
            hardware = torch.cuda.get_device_name(device)
    return {"detections": detections, "device": hardware, "views": 2,
            "ms": round((time.perf_counter() - start) * 1000, 1)}
