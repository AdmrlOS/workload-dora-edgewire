"""GEM ACT compiled with TensorRT for the GPU it runs on.

The image layers run in half precision. The transformer keeps full precision: in
half it moved joints by 9 degrees. Run this file to compile. The engine only
loads on the GPU type and TensorRT version that built it.
"""
import argparse
import copy
from importlib import metadata
from io import BytesIO
from pathlib import Path
import sys

import numpy as np
import torch

sys.path.insert(0, str(Path(__file__).parent))  # -I leaves the script's own folder out
from gem_act import CHUNK_SIZE, GemACT, REVISION, _pixels, _pose

RECIPE = 1  # raise when the exported graph changes
WORKSPACE = 700 << 20
TOLERANCE = .2  # degrees between the engine and PyTorch. Measured: 0.08


def _tensorrt():
    import tensorrt_bindings.tensorrt as trt
    return trt


def engine_path(directory):
    version = metadata.version('tensorrt-cu13-bindings')
    return Path(directory) / f'act-{REVISION[:8]}-r{RECIPE}-trt{version}.engine'


class _Graph(torch.nn.Module):
    def __init__(self, policy):
        super().__init__()
        self.policy, half = policy, copy.copy(policy)
        half.weights = {k: v.half() for k, v in policy.weights.items() if k.startswith('backbone.')}
        half.bn = {k: (scale.half(), bias.half()) for k, (scale, bias) in policy.bn.items()}
        half.mean, half.std = policy.mean.half(), policy.std.half()
        self.backbone = half

    def forward(self, rgb, pose):
        features = self.backbone._layers(rgb).float()
        return self.policy._actions(features, pose), features


def export(directory):
    """The frozen policy as ONNX bytes."""
    rgb, pose = torch.zeros(2, 480, 640, 3, dtype=torch.uint8), torch.zeros(8)
    out = BytesIO()
    with torch.inference_mode():
        torch.onnx.export(_Graph(GemACT(directory, 'cpu')).eval(), (rgb, pose), dynamo=True, opset_version=18,
                          input_names=['rgb', 'pose'], output_names=['actions', 'features'],
                          external_data=False).save(out)
    return out.getvalue()


def compile_engine(directory):
    trt = _tensorrt()
    log = trt.Logger(trt.Logger.ERROR)
    builder = trt.Builder(log)
    network = builder.create_network()
    parser = trt.OnnxParser(network, log)
    if not parser.parse(export(directory)):
        raise RuntimeError(str(parser.get_error(0)))
    config = builder.create_builder_config()
    config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, WORKSPACE)
    engine = builder.build_serialized_network(network, config)
    if engine is None:
        raise RuntimeError('TensorRT could not build the engine')
    path = engine_path(directory)
    part = path.with_suffix('.part')
    try:
        part.write_bytes(engine)
        check(directory, part)
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)
    path.chmod(0o644)
    return path


def check(directory, path):
    """Refuse an engine that does not agree with PyTorch."""
    from PIL import Image
    rng = np.random.default_rng(0)
    views = [Image.fromarray(rng.integers(0, 256, (480, 640, 3), dtype=np.uint8)) for _ in range(2)]
    pose = [0, -45, 90, 0, 60, 0, 0, 50]
    engine, policy = ActEngine(path), GemACT(directory)
    off = np.abs(np.subtract(engine.predict_native(*views, pose)['actions'],
                             policy.predict_native(*views, pose)['actions'])).max()
    print(f'Largest difference from PyTorch: {off:.3f}', flush=True)
    if not off < TOLERANCE:
        raise RuntimeError('The engine disagrees with PyTorch')


class ActEngine(GemACT):
    """Same calls and units as GemACT."""

    def __init__(self, path):
        trt = _tensorrt()
        data = Path(path).read_bytes()
        self.engine = trt.Runtime(trt.Logger(trt.Logger.ERROR)).deserialize_cuda_engine(data)
        if self.engine is None:
            raise RuntimeError('This engine is for another GPU or TensorRT version')
        self.context = self.engine.create_execution_context()
        self.stream = torch.cuda.Stream()
        # PyTorch does not see TensorRT's own memory: the weights and the scratch space.
        self.engine_bytes = len(data) + self.engine.device_memory_size_v2
        types = {'rgb': torch.uint8}
        shapes = {'rgb': (2, 480, 640, 3), 'pose': (8,), 'actions': (CHUNK_SIZE, 8), 'features': (2, 512, 15, 20)}
        self.gpu, self.host = {}, {}
        for name, shape in shapes.items():
            dtype = types.get(name, torch.float32)
            self.gpu[name] = torch.empty(shape, dtype=dtype, device='cuda')
            self.host[name] = torch.empty(shape, dtype=dtype, pin_memory=True)
            self.context.set_tensor_address(name, self.gpu[name].data_ptr())

    def _run(self, head, wrist, pose):
        self.host['rgb'].numpy()[:] = _pixels(head), _pixels(wrist)
        self.host['pose'].numpy()[:] = pose
        with torch.cuda.stream(self.stream):
            for name in ('rgb', 'pose'):
                self.gpu[name].copy_(self.host[name], non_blocking=True)
            if not self.context.execute_async_v3(self.stream.cuda_stream):
                raise RuntimeError('ACT inference failed')
            for name in ('actions', 'features'):
                self.host[name].copy_(self.gpu[name], non_blocking=True)
        self.stream.synchronize()

    def predict_native(self, head, wrist, positions, with_features=False):
        self._run(head, wrist, _pose(positions, 100.))
        actions = self.host['actions'].numpy()
        if not np.isfinite(actions).all():
            raise ValueError('GEM ACT produced non-finite actions')
        result = {'actions': actions.tolist()}
        if with_features:
            result['features'] = self.host['features'].numpy().copy()
        return result

    def features(self, head, wrist, q=None):
        self._run(head, wrist, np.zeros(8))
        return self.host['features'].numpy().copy()


def load_act(directory, device='cuda'):
    """The compiled policy when this device has one, else PyTorch."""
    if device == 'cuda':
        try:
            path = engine_path(directory)
            if path.is_file():
                return ActEngine(path)
        except (ImportError, OSError, RuntimeError) as exc:
            print('ACT engine unavailable, using PyTorch:', str(exc)[:180], flush=True)
    return GemACT(directory, device)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    print('Compiled', compile_engine(parser.parse_args().directory).name, flush=True)
