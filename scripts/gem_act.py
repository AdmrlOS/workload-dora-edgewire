"""Frozen GEM ACT, for inspecting predictions without connecting to motors.

The architecture and preprocessing match jclinton1/act-gem-stack-blocks-three-200k-val
and LeRobot's ACT inference path. Its training-only VAE supplies a zero latent
in evaluation. The statistics exported for input and output are byte-identical.
"""

import hashlib
import math
from pathlib import Path

import numpy as np
from PIL import Image
from safetensors import safe_open
import torch
import torch.nn.functional as F


MODEL_ID = "jclinton1/act-gem-stack-blocks-three-200k-val"
REVISION = "286b0390b673612e427bf9d45168b1bbea20d31b"
MODEL_FILE = "model.safetensors"
STATS_FILE = "policy_preprocessor_step_3_normalizer_processor.safetensors"
MODEL_SHA = "0853fb167190c43a83083bf272eac0d4c4019d172e29a51629a0f26c1932191d"
STATS_SHA = "385f820def300c5e5a49f79241a0ba236e03f2edd1e689b8f3dc705c9b02a7a3"
CAMERAS = ("head", "wrist")
IMAGE_SIZE = (640, 480)
ACTION_HZ = 30
CHUNK_SIZE = 100


def _load(path, digest, device):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(block)
    if checksum.hexdigest() != digest:
        raise ValueError(f"Unexpected GEM ACT checkpoint file {path.name}")
    with safe_open(path, framework="pt", device="cpu") as tensors:
        return {key.removeprefix("model."): tensors.get_tensor(key).to(device)
                for key in tensors.keys() if not key.startswith("model.vae_encoder")}


def _pixels(image):
    if not isinstance(image, Image.Image) or image.mode != "RGB":
        raise ValueError("Both GEM cameras must supply RGB PIL images")
    if image.size != IMAGE_SIZE:
        image = image.resize(IMAGE_SIZE, Image.Resampling.BILINEAR)
    return np.asarray(image)


def _camera_positions(device):
    # Each 15 x 20 feature grid starts at (1, 1). Both cameras use the same
    # spatial embedding. LeRobot ACT does not add a camera-ID embedding.
    frequencies = 10000 ** (torch.arange(128, device=device, dtype=torch.float32) / 128)

    def axis(n):
        p = torch.arange(1, n + 1, device=device, dtype=torch.float32)
        phase = p[:, None] / (n + 1e-6) * (2 * math.pi) / frequencies
        return torch.stack((phase.sin(), phase.cos()), -1).flatten(1)

    y = axis(15)[:, None, :].expand(15, 20, 256)
    x = axis(20)[None, :, :].expand(15, 20, 256)
    return torch.cat((y, x), dim=-1).reshape(300, 512)


def _pose(values, maximum):
    pose = np.asarray(values, dtype=np.float64)
    if pose.shape != (8,) or not np.isfinite(pose).all() or not 0 <= pose[7] <= maximum:
        raise ValueError(f"Expected seven finite angles and a gripper value in [0, {maximum}]")
    return pose


class GemACT:
    """One simultaneous pair of views per inference, in head then wrist order."""

    def __init__(self, directory, device="cuda"):
        self.device = torch.device(device)
        directory = Path(directory)
        self.weights = _load(directory / MODEL_FILE, MODEL_SHA, self.device)
        self.stats = _load(directory / STATS_FILE, STATS_SHA, self.device)
        grid = _camera_positions(self.device)
        self.positions = torch.cat((self.weights["encoder_1d_feature_pos_embed.weight"], grid, grid))
        self.mean, self.std = [
            torch.stack([self.stats[f"observation.images.{cam}.{key}"] for cam in CAMERAS])
            for key in ("mean", "std")
        ]
        # FrozenBatchNorm2d is a fixed per-channel affine transformation.
        self.bn = {}
        for name in self.weights:
            if name.endswith(".running_var"):
                key = name.removesuffix(".running_var")
                scale = self.weights[key + ".weight"] * (self.weights[name] + 1e-5).rsqrt()
                bias = self.weights[key + ".bias"] - self.weights[key + ".running_mean"] * scale
                self.bn[key] = scale[:, None, None], bias[:, None, None]

    def _conv(self, x, conv, norm, stride=1):
        weight = self.weights["backbone." + conv + ".weight"]
        scale, bias = self.bn["backbone." + norm]
        return F.conv2d(x, weight, stride=stride, padding=weight.shape[-1] // 2) * scale + bias

    def _backbone(self, head, wrist):
        # Batching both images through the shared ResNet-18 preserves camera order.
        return self._layers(torch.from_numpy(np.stack([_pixels(head), _pixels(wrist)])).to(self.device))

    def _layers(self, rgb):
        x = (rgb.to(self.mean.dtype).permute(0, 3, 1, 2) / 255 - self.mean) / (self.std + 1e-8)
        x = F.max_pool2d(F.relu(self._conv(x, "conv1", "bn1", 2)), 3, 2, 1)
        for layer in range(1, 5):
            for block in (0, 1):
                p = f"layer{layer}.{block}."
                stride = 2 if layer > 1 and block == 0 else 1
                y = F.relu(self._conv(x, p + "conv1", p + "bn1", stride))
                y = self._conv(y, p + "conv2", p + "bn2")
                if stride == 2:
                    x = self._conv(x, p + "downsample.0", p + "downsample.1", stride)
                x = F.relu(x + y)
        return x

    @torch.inference_mode()
    def features(self, head, wrist, q=None):
        """Return unprojected ResNet layer4, float32 [2,512,15,20]. Pose enters later."""
        return self._backbone(head, wrist).contiguous().cpu().numpy()

    def _linear(self, name, x):
        return F.linear(x, self.weights[name + ".weight"], self.weights[name + ".bias"])

    def _norm(self, name, x):
        return F.layer_norm(x, (512,), self.weights[name + ".weight"], self.weights[name + ".bias"])

    def _attention(self, name, q, k, v):
        w = self.weights
        return F.multi_head_attention_forward(
            q, k, v, embed_dim_to_check=512, num_heads=8,
            in_proj_weight=w[name + ".in_proj_weight"], in_proj_bias=w[name + ".in_proj_bias"],
            bias_k=None, bias_v=None, add_zero_attn=False, dropout_p=0.,
            out_proj_weight=w[name + ".out_proj.weight"], out_proj_bias=w[name + ".out_proj.bias"],
            training=False, need_weights=False,
        )[0]

    def _mlp(self, name, x):
        return self._linear(name + ".linear2", F.relu(self._linear(name + ".linear1", x)))

    def _actions(self, visual, pose):
        stats, w = self.stats, self.weights
        state = torch.as_tensor(pose, dtype=torch.float32, device=self.device)
        state = (state - stats["observation.state.mean"]) / (stats["observation.state.std"] + 1e-8)
        robot = self._linear("encoder_robot_state_input_proj", state)
        latent = w["encoder_latent_input_proj.bias"]  # linear projection of the all-zero latent
        visual = F.conv2d(visual, w["encoder_img_feat_input_proj.weight"], w["encoder_img_feat_input_proj.bias"])
        tokens = visual.permute(0, 2, 3, 1).reshape(-1, 512)
        x = torch.cat((latent[None], robot[None], tokens))
        for i in range(4):
            p = f"encoder.layers.{i}"
            q = x + self.positions
            x = self._norm(p + ".norm1", x + self._attention(p + ".self_attn", q, q, x))
            x = self._norm(p + ".norm2", x + self._mlp(p, x))

        p = "decoder.layers.0"
        queries = w["decoder_pos_embed.weight"]
        y = self._attention(p + ".self_attn", queries, queries, torch.zeros_like(queries))
        y = self._norm(p + ".norm1", y)
        y = y + self._attention(p + ".multihead_attn", y + queries, x + self.positions, x)
        y = self._norm(p + ".norm2", y)
        y = self._norm(p + ".norm3", y + self._mlp(p, y))
        actions = self._linear("action_head", self._norm("decoder.norm", y))
        return actions * stats["action.std"] + stats["action.mean"]

    @torch.inference_mode()
    def predict_native(self, head, wrist, positions, with_features=False):
        """Input and output use J1–J7 in degrees and calibrated gripper units (0–100).

        Return 100 absolute predictions at 30 Hz. Leave raw output unclipped
        for shadow evaluation, including any excursions beyond training limits.
        """
        pose = _pose(positions, 100.)
        visual = self._backbone(head, wrist)
        actions = self._actions(visual, pose).cpu().numpy()
        if not np.isfinite(actions).all():
            raise ValueError("GEM ACT produced non-finite actions")
        result = {"actions": actions.tolist()}
        if with_features:
            result["features"] = visual.contiguous().cpu().numpy()
        return result

    def predict(self, head, wrist, q, with_features=False):
        """Convert simulator radians and 0–60 mm gap to estimated native inputs.

        The linear gap mapping is specific to the demo. Hardware should use
        predict_native with the follower's own calibrated measurements.
        """
        pose = _pose(q, 0.060)
        native = [*np.rad2deg(pose[:7]), pose[7] / 0.060 * 100]
        return self.predict_native(head, wrist, native, with_features)
