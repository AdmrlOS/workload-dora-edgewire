"""Inference-only GEM X-VLA shadow predictions on paired RGB views.

Follows the pinned GEM LeRobot fork's DaViT, Florence-2 encoder and
soft-prompted action transformer. The exported preprocessing pipeline sets
50 BART tokens, domain 0 and identity state normalization. This single-task
checkpoint was trained on "stack blocks three".
"""

import math

import numpy as np
from PIL import Image
from safetensors import safe_open
from tokenizers import Tokenizer
import torch
import torch.nn.functional as F

if __package__:
    from .gem_xvla_setup import MODEL_ID, REVISION, STATS_FILE, verify
else:
    from gem_xvla_setup import MODEL_ID, REVISION, STATS_FILE, verify


TASK = "stack blocks three"
CHUNK_SIZE = 30
ACTION_HZ = 30
# On 56 recorded GEM observations two steps match ten: mean joint error 0.662
# against 0.658 degrees. One step gives 0.736 and a rougher path than the operator's.
STEPS = 2
LANGUAGE = "vlm.language_model.model.encoder."


def _pixels(image):
    if not isinstance(image, Image.Image) or image.mode != "RGB":
        raise ValueError("Both GEM cameras must supply RGB PIL images")
    # The saved processor applies ImageNet normalization before LeRobot
    # resizes the longer edge and pads the top or left with normalized zero.
    x = torch.from_numpy(np.array(image)).permute(2, 0, 1).float() / 255
    mean = torch.tensor((.485, .456, .406))[:, None, None]
    std = torch.tensor((.229, .224, .225))[:, None, None]
    x = (x - mean) / std
    ratio = max(image.size) / 224
    w, h = (int(dim / ratio) for dim in image.size)
    x = F.interpolate(x[None], (h, w), mode="bilinear", align_corners=False)
    return F.pad(x, (224 - w, 0, 224 - h, 0))


def _pose(values, maximum):
    pose = np.asarray(values, dtype=np.float64)
    if pose.shape != (8,) or not np.isfinite(pose).all() or not 0 <= pose[7] <= maximum:
        raise ValueError(f"Expected seven finite angles and a gripper value in [0, {maximum}]")
    return pose


class GemXVLA:
    """Predict one 30-step chunk with fixed noise for repeatable comparisons."""

    def __init__(self, directory, device="cuda"):
        self.device = torch.device(device)
        self.dtype = torch.bfloat16 if self.device.type == "cuda" else torch.float32
        self.tokenizer = Tokenizer.from_file(str(verify(directory, "tokenizer.json")))
        self.tokenizer.enable_padding(length=50, pad_id=1, pad_token="<pad>", direction="right")
        self.tokenizer.enable_truncation(max_length=50)
        with safe_open(verify(directory, STATS_FILE), framework="pt", device="cpu") as stats:
            self.mean = stats.get_tensor("action.mean").to(self.device, self.dtype)
            self.std = stats.get_tensor("action.std").to(self.device, self.dtype)
        self.weights = {}
        with safe_open(verify(directory, "model.safetensors"), framework="pt", device="cpu") as model:
            for key in model.keys():
                name = key.removeprefix("model.")
                value = model.get_tensor(key)
                if name.startswith(("transformer.action_", "transformer.soft_prompt_hub.")):
                    value = value[0]  # only domain zero is used for GEM
                self.weights[name] = value.to(self.device, self.dtype)
        self.noise = torch.randn((1, CHUNK_SIZE, 20), generator=torch.Generator().manual_seed(42),
                                 dtype=self.dtype).to(self.device)
        t = torch.arange(STEPS, 0, -1, dtype=torch.float32, device=self.device).div(STEPS).to(self.dtype)
        frequencies = torch.exp(-math.log(100) * torch.arange(16, device=self.device, dtype=self.dtype) / 16)
        phase = t[:, None] * frequencies
        self.times = t.unbind()
        self.time_tokens = torch.cat((phase.cos(), phase.sin()), dim=-1).unbind()

    def _linear(self, name, x):
        return F.linear(x, self.weights[name + ".weight"], self.weights[name + ".bias"])

    def _norm(self, name, x):
        return F.layer_norm(x, (x.shape[-1],), self.weights[name + ".weight"], self.weights[name + ".bias"])

    def _conv(self, name, x, stride=1, groups=1):
        kernel = self.weights[name + ".weight"]
        y = F.conv2d(x.permute(0, 3, 1, 2), kernel, self.weights[name + ".bias"],
                     stride=stride, padding=kernel.shape[-1] // 2, groups=groups)
        return y.permute(0, 2, 3, 1)

    def _vision_attention(self, prefix, x, spatial):
        b, h, w, c = x.shape
        if spatial:
            # DaViT partitions into unmasked 12-by-12 windows after padding.
            x = F.pad(x, (0, 0, 0, -w % 12, 0, -h % 12))
            rows, cols = x.shape[1] // 12, x.shape[2] // 12
            x = x.reshape(b, rows, 12, cols, 12, c).transpose(2, 3).reshape(-1, 144, c)
        else:
            x = x.reshape(b, h * w, c)
        qkv = self._linear(prefix + ".qkv", x).reshape(*x.shape[:2], 3, c // 32, 32)
        q, k, v = qkv.permute(2, 0, 3, 1, 4).unbind()
        if spatial:
            scores = (q * (32 ** -.5)) @ k.transpose(-2, -1)
            y = scores.softmax(-1) @ v
        else:
            scores = (q * ((h * w) ** -.5)).transpose(-2, -1) @ k
            y = (scores.softmax(-1) @ v.transpose(-2, -1)).transpose(-2, -1)
        y = self._linear(prefix + ".proj", y.transpose(1, 2).reshape_as(x))
        if spatial:
            y = y.reshape(b, rows, cols, 12, 12, c).transpose(2, 3)
            return y.reshape(b, rows * 12, cols * 12, c)[:, :h, :w]
        return y.reshape(b, h, w, c)

    def _vision_block(self, name, x, spatial):
        p = name + (".spatial_block." if spatial else ".channel_block.")
        a = p + ("window_attn" if spatial else "channel_attn")
        x = x + self._conv(p + "conv1.fn.dw", x, groups=x.shape[-1])
        x = x + self._vision_attention(a + ".fn", self._norm(a + ".norm", x), spatial)
        x = x + self._conv(p + "conv2.fn.dw", x, groups=x.shape[-1])
        y = self._linear(p + "ffn.fn.net.fc1", self._norm(p + "ffn.norm", x))
        return x + self._linear(p + "ffn.fn.net.fc2", F.gelu(y))

    def _vision(self, pixels):
        x = pixels.permute(0, 2, 3, 1)
        for i, depth in enumerate((1, 1, 9, 1)):
            p = f"vlm.vision_tower.convs.{i}."
            if i:
                x = self._norm(p + "norm", x)
            x = self._conv(p + "proj", x, stride=2 if i else 4)
            if not i:
                x = self._norm(p + "norm", x)
            for j in range(depth):
                name = f"vlm.vision_tower.blocks.{i}.{j}"
                x = self._vision_block(name, x, True)
                x = self._vision_block(name, x, False)
        w = self.weights
        cols = w["vlm.image_pos_embed.column_embeddings.weight"][None, :7].expand(7, 7, -1)
        rows = w["vlm.image_pos_embed.row_embeddings.weight"][:7, None].expand(7, 7, -1)
        x = (x + torch.cat((cols, rows), dim=-1)).flatten(1, 2)
        x = x + w["vlm.visual_temporal_embed.pos_idx_to_embed"][0]
        tokens = torch.cat((x.mean(1, keepdim=True), x), dim=1)
        return self._norm("vlm.image_proj_norm", tokens @ w["vlm.image_projection"])

    def _language(self, visual, task):
        if not isinstance(task, str) or not task.strip():
            raise ValueError("X-VLA needs a task instruction")
        ids = self.tokenizer.encode(task).ids
        words = self.weights[LANGUAGE + "embed_tokens.weight"][ids]
        # Florence attends to the first camera followed by every padded text
        # token. The wrist view bypasses this encoder and enters the policy.
        x = torch.cat((visual, words[None]), dim=1)
        pos = self.weights[LANGUAGE + "embed_positions.weight"][2:2 + x.shape[1]]
        x = self._norm(LANGUAGE + "layernorm_embedding", x + pos)
        for i in range(12):
            p = LANGUAGE + f"layers.{i}."
            a = p + "self_attn."
            qkv = [self._linear(a + k + "_proj", x).unflatten(-1, (16, 64)).transpose(1, 2) for k in "qkv"]
            y = F.scaled_dot_product_attention(*qkv).transpose(1, 2).flatten(2)
            x = self._norm(p + "self_attn_layer_norm", x + self._linear(a + "out_proj", y))
            y = self._linear(p + "fc2", F.gelu(self._linear(p + "fc1", x)))
            x = self._norm(p + "final_layer_norm", x + y)
        return x

    def _domain_linear(self, name, x):
        p = "transformer.action_" + name
        matrix = self.weights[p + ".fc.weight"].reshape(x.shape[-1], -1)
        return x @ matrix + self.weights[p + ".bias.weight"]

    def _denoise(self, observations, noisy, state, time):
        features = torch.cat((noisy, state, time.expand(1, CHUNK_SIZE, 32)), -1)
        x = torch.cat((self._domain_linear("encoder", features), observations), 1)
        x = x + self.weights["transformer.pos_emb"][:, :x.shape[1]]
        prompts = self.weights["transformer.soft_prompt_hub.weight"].reshape(1, 32, 1024)
        x = torch.cat((x, prompts), 1)
        for i in range(24):
            p = f"transformer.blocks.{i}."
            y = self._linear(p + "attn.qkv", self._norm(p + "norm1", x))
            qkv = y.unflatten(-1, (3, 16, 64)).permute(2, 0, 3, 1, 4).unbind()
            y = F.scaled_dot_product_attention(*qkv).transpose(1, 2).flatten(2)
            x = x + self._linear(p + "attn.proj", y)
            y = self._linear(p + "mlp.fc1", self._norm(p + "norm2", x))
            x = x + self._linear(p + "mlp.fc2", F.gelu(y, approximate="tanh"))
        return self._domain_linear("decoder", self._norm("transformer.norm", x[:, :CHUNK_SIZE]))

    @torch.inference_mode()
    def predict_native(self, head, wrist, positions, task=TASK):
        """Read and return absolute joint degrees and calibrated gripper values."""
        pose = _pose(positions, 100.)
        state = torch.as_tensor(pose, dtype=self.dtype, device=self.device)
        state = F.pad(state, (0, 12)).expand(1, CHUNK_SIZE, 20)
        images = torch.cat((_pixels(head), _pixels(wrist))).to(self.device, self.dtype)
        visual = self._vision(images)
        language = self._language(visual[:1], task)
        observations = torch.cat((self._linear("transformer.vlm_proj", language),
                                  self._linear("transformer.aux_visual_proj", visual[1:])), dim=1)
        action = torch.zeros_like(self.noise)
        for t, time in zip(self.times, self.time_tokens):
            noisy = self.noise * t + action * (1 - t)
            action = self._denoise(observations, noisy, state, time)
        native = (action[0, :, :8] * self.std + self.mean).float().cpu().numpy()
        if not np.isfinite(native).all():
            raise ValueError("GEM X-VLA produced non-finite predictions")
        return {"actions": native.tolist()}

    def predict(self, head, wrist, q, task=TASK):
        """Map simulator radians and the estimated linear 0–60 mm gap to native inputs."""
        pose = _pose(q, 0.060)
        native = [*np.rad2deg(pose[:7]), pose[7] / 0.060 * 100]
        return self.predict_native(head, wrist, native, task=task)
