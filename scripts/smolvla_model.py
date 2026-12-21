"""Frozen SmolVLA base for the simulator's single-step GEM imitation task.

Only the first causal action token is used. It cannot attend to later tokens,
so we can integrate its entire flow without allocating the other 49 slots.
Architecture and masking follow Hugging Face LeRobot's SmolVLA implementation.
See docs/smolvla.md for checkpoint provenance and the scope of the adaptation.
"""
import hashlib
import io
import math
from pathlib import Path

import numpy as np
from PIL import Image
from safetensors import safe_open
from tokenizers import Tokenizer
import torch
import torch.nn.functional as F

TASK = "Pick up the orange ball and put it on the blue pad."
MODEL_SHA = "7cd549ac2351fb069c0ddb3c34ad2d09cfc92b56a15dccdfc2e41467aaca01eb"
VOCAB_SHA256 = "5ece781dc8d2b2f3e2f289ca0ae50b17cfc27dd27bfe7971bb8241e0b964331a"
VLM = "vlm_with_expert.vlm.model."
EXPERT = "vlm_with_expert.lm_expert."


def verify(path, digest):
    with open(path, "rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError(f"Checksum mismatch for {path.name}")


def pixels(jpeg, size):
    with Image.open(io.BytesIO(jpeg)) as image:
        if image.format != "JPEG" or image.size != (320, 180):
            raise ValueError("Expected a 320x180 virtual camera JPEG")
        tensor = torch.from_numpy(np.array(image.convert("RGB"))).permute(2, 0, 1).float()/255
    height = size*9//16
    resized = F.interpolate(tensor[None], (height, size), mode="bilinear", align_corners=False)[0]
    return 2*F.pad(resized, (0, 0, size-height, 0))-1


def attention(q, k, v, mask=None):
    def heads(x):
        return x.unflatten(-1, (-1, 64)).transpose(1, 2)
    q, k, v = map(heads, (q, k, v))
    if q.shape[1] != k.shape[1]:
        k, v = k.repeat_interleave(3, 1), v.repeat_interleave(3, 1)
    return F.scaled_dot_product_attention(q, k, v, attn_mask=mask).transpose(1, 2).flatten(2)


def rope(x, angles):
    c, s = angles
    a, b = x.unflatten(-1, (-1, 64)).chunk(2, -1)
    return torch.cat((c*a-s*b, s*a+c*b), dim=-1).flatten(2)


class SmolVLA:
    def __init__(self, directory=Path("."), device="cpu", size=256):
        if size not in (128, 192, 256, 384, 512):
            raise ValueError("Unsupported vision resolution")
        self.device, self.size = device, size
        directory = Path(directory)
        verify(directory/"model.safetensors", MODEL_SHA)
        verify(directory/"tokenizer.json", VOCAB_SHA256)
        # Single prompt, batch size one. Omit trailing masked language tokens.
        tokenizer = Tokenizer.from_file(str(directory/"tokenizer.json"))
        tokenizer.no_padding()
        ids = tokenizer.encode(TASK+"\n").ids[:48]
        self.weights = {}
        with safe_open(directory/"model.safetensors", framework="pt", device="cpu") as f:
            for key in f.keys():
                short = key.removeprefix("model.")
                if short.endswith("lm_head.weight"):
                    continue
                data = f.get_tensor(key)
                if short.endswith("embed_tokens.weight"):
                    self.language = data[ids].float().to(device)
                else:
                    self.weights[short] = data.to(device=device, dtype=torch.float32)
        self.n = 2*(size//64)**2+len(ids)+1
        angles = torch.arange(self.n+1)[:, None, None] / (10000**(torch.arange(32)/32))
        self.angles = (angles.cos().to(device), angles.sin().to(device))
        self.mask = torch.ones(self.n, self.n, dtype=torch.bool)
        self.mask[:-1, -1] = False
        self.mask = self.mask.to(device)
        self.times = (2*math.pi/(.004*(4/.004)**torch.linspace(0, 1, 360))).to(device)
        self.noise = torch.randn((1, 1, 32), generator=torch.Generator().manual_seed(42)).to(device)

    def linear(self, x, layer):
        return F.linear(x, self.weights[layer+".weight"], self.weights.get(layer+".bias"))

    def vision(self, x):
        def norm(x, p):
            return F.layer_norm(x, (768,), w[p+".weight"], w[p+".bias"], eps=1e-6)
        w = self.weights
        p = VLM+"vision_model."
        conv = p+"embeddings.patch_embedding."
        x = F.conv2d(x, w[conv+"weight"], w[conv+"bias"], stride=16).flatten(2).transpose(1, 2)
        n = self.size//16
        pos = torch.arange(n)*32//n
        index = (32*pos[:, None]+pos[None, :]).flatten().to(self.device)
        x = x+w[p+"embeddings.position_embedding.weight"][index]
        for i in range(12):
            layer = p+f"encoder.layers.{i}."
            y = norm(x, layer+"layer_norm1")
            att = layer+"self_attn."
            q, k, v = (self.linear(y, att+j+"_proj") for j in "qkv")
            x = x+self.linear(attention(q, k, v), att+"out_proj")
            y = self.linear(norm(x, layer+"layer_norm2"), layer+"mlp.fc1")
            x = x+self.linear(F.gelu(y, approximate="tanh"), layer+"mlp.fc2")
        x = norm(x, p+"post_layernorm")
        # The SmolVLM connector groups each square of 4x4 adjacent patches.
        x = x.reshape(len(x), n//4, 4, n//4, 4, 768).transpose(2, 3).reshape(len(x), -1, 12288)
        return self.linear(x, VLM+"connector.modality_projection.proj")

    def rms(self, x, layer):
        return x*torch.rsqrt(x.square().mean(-1, keepdim=True)+1e-5)*self.weights[layer+".weight"]

    def block(self, layer, x, att):
        x = x+self.linear(att, layer+"self_attn.o_proj")
        y = self.rms(x, layer+"post_attention_layernorm")
        up = self.linear(y, layer+"mlp.up_proj")
        gate = F.silu(self.linear(y, layer+"mlp.gate_proj"))
        return x+self.linear(up*gate, layer+"mlp.down_proj")

    def prefix(self, visual, state):
        tokens = torch.cat((visual.flatten(0, 1), self.language))*math.sqrt(960)
        state_token = self.linear(F.pad(state, (0, 24)), "state_proj")
        x = torch.cat((tokens, state_token[None]))[None]
        angles = tuple(a[:self.n] for a in self.angles)
        cache = []
        for i in range(16):
            layer = VLM+f"text_model.layers.{i}."
            y = self.rms(x, layer+"input_layernorm")
            q, k, v = (self.linear(y, layer+"self_attn."+j+"_proj") for j in "qkv")
            q, k = rope(q, angles), rope(k, angles)
            cache.append((k, v))
            x = self.block(layer, x, attention(q, k, v, self.mask))
        return cache

    def velocity(self, cache, noise, t):
        phase = t*self.times
        timing = torch.cat((phase.sin(), phase.cos()))[None, None]
        x = torch.cat((self.linear(noise, "action_in_proj"), timing), -1)
        x = self.linear(F.silu(self.linear(x, "action_time_mlp_in")), "action_time_mlp_out")
        angles = tuple(a[-1:] for a in self.angles)
        for i, (k, v) in enumerate(cache):
            layer = EXPERT+f"layers.{i}."
            y = self.rms(x, layer+"input_layernorm")
            att = layer+"self_attn."
            q = self.linear(y, att+"q_proj")
            if i % 2:
                # A single cross-attention query has relative position zero.
                k = self.linear(k, att+"k_proj")
                v = self.linear(v, att+"v_proj")
            else:
                q = rope(q, angles)
                k = torch.cat((k, rope(self.linear(y, att+"k_proj"), angles)), 1)
                v = torch.cat((v, self.linear(y, att+"v_proj")), 1)
            x = self.block(layer, x, attention(q, k, v))
        hidden = self.rms(x, EXPERT+"norm")
        return self.linear(hidden, "action_out_proj"), hidden

    @torch.inference_mode()
    def features(self, images, state):
        # Camera order is fixed during both training and execution.
        x = torch.stack([pixels(images[name], self.size) for name in ("head", "wrist")])
        visual = self.vision(x.to(self.device))
        cache = self.prefix(visual, torch.as_tensor(state, device=self.device, dtype=torch.float32))
        actions = self.noise
        for step in range(10):
            velocity, hidden = self.velocity(cache, actions, 1-step/10)
            actions = actions-.1*velocity
        return torch.cat((visual.mean(1).flatten(), hidden.flatten(), actions.flatten())).cpu().numpy()


def representation(features, center):
    """Equalize the two cameras, expert and flow features before ridge fitting."""
    blocks = np.split(features-center, [960, 1920, 2640], axis=-1)
    scales = (.8, .8, 1.4, .7)
    return np.concatenate([s*x/np.maximum(1e-8, np.linalg.norm(x, axis=-1, keepdims=True))
                           for x, s in zip(blocks, scales)], axis=-1)


def readout(features, head):
    x = representation(features, head["center"])
    scores = x@head["weights"]+head["bias"]
    prob = np.exp((scores-scores.max())*12)
    prob /= prob.sum()
    if not np.isfinite(prob).all() or prob.max() < .65:
        raise ValueError(f"Ambiguous observation (confidence {prob.max():.3f})")
    # Predict a pose in the convex hull of the demonstrated subgoals.
    return prob@head["poses"], float(prob.max())


class GemPolicy:
    def __init__(self, directory, device):
        with np.load(Path(directory)/"gem.npz", allow_pickle=False) as params:
            self.head = dict(params)
        if self.head["checkpoint"].item() != MODEL_SHA or self.head["task"].item() != TASK:
            raise ValueError("Adapter/checkpoint mismatch")
        self.model = SmolVLA(directory, device, int(self.head["size"]))

    def predict(self, positions, images):
        q = np.asarray(positions, dtype=np.float32)
        if q.shape != (8,) or not np.isfinite(q).all() or set(images) != {"wrist", "head"}:
            raise ValueError("Expected one finite GEM pose and both images")
        state = (q-self.head["mean"])/self.head["scale"]
        features = self.model.features(images, state)
        target, confidence = readout(features, self.head)
        return target.tolist(), confidence
