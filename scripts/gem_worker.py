"""Single-model GPU worker for the GEM demo. No route from this process to motors."""
import base64
import gc
from io import BytesIO
import json
from pathlib import Path
import socket
import sys
import time

# Invoked via python -I. Import the image's own policy code, never a script from /data.
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from dora_arm.runtime_stats import available_memory_mib

ROOT = Path('/data/dora-arm')
ADAPTER = HERE.parent / 'models/gem-act/ball.npz'
LIMIT = 1024 * 1024
# Allow for ~1.7 GB of weights plus inference scratch and control on shared RAM.
XVLA_MIN_MIB = 2304
IDLE_UNLOAD = 60  # seconds


class InsufficientMemory(MemoryError):
    pass


def decode(value):
    from PIL import Image
    with Image.open(BytesIO(base64.b64decode(value, validate=True)), formats=['JPEG']) as im:
        if im.mode != 'RGB' or im.size != (640, 480):
            raise ValueError('Expected a 640 × 480 RGB JPEG')
        return im.copy()


class Worker:
    def __init__(self, root, device='cuda'):
        self.root, self.device = root, device
        self.policy = self.name = None

    def load(self, name):
        if self.name == name:
            return
        import torch
        torch.set_num_threads(2)
        self.unload()
        if name == 'act':
            from gem_act import REVISION
            from gem_act_engine import load_act
            import numpy as np
            with np.load(ADAPTER, allow_pickle=False) as head:
                if str(head['revision']) != REVISION:
                    raise ValueError('ACT and ball adapter revisions differ')
                self.weights, self.bias, self.survey = head['weights'], head['bias'], head['survey']
            self.policy = load_act(self.root / 'gem-act', self.device)
        elif name == 'xvla':
            # Only cold loads allocate the weights. Measure after evicting ACT.
            if self.device == 'cuda':
                free = available_memory_mib()
                if free is not None and free < XVLA_MIN_MIB:
                    raise InsufficientMemory(
                        f'X-VLA needs {XVLA_MIN_MIB} MiB free. Only {free} MiB available. Try ACT.')
            from gem_xvla import GemXVLA
            self.policy = GemXVLA(self.root / 'gem-xvla', self.device)
        else:
            raise ValueError('Unknown model')
        self.name = name

    def unload(self):
        self.name = self.policy = None
        gc.collect()
        if self.device == 'cuda' and 'torch' in sys.modules:
            import torch
            torch.cuda.empty_cache()

    def predict(self, data):
        before = time.perf_counter()
        head, wrist = decode(data['head']), decode(data['wrist'])
        self.load(data['model'])
        import torch
        import numpy as np
        pose = data['positions']
        ball = data['mode'] == 'ball'
        if ball and (self.name != 'act' or not np.allclose(pose, self.survey, atol=.0032)):
            raise ValueError('Move to the survey pose before ball inference')
        cuda = self.device == 'cuda'
        if cuda:
            torch.cuda.synchronize()
            torch.cuda.reset_peak_memory_stats()
        start = time.perf_counter()
        with torch.inference_mode():
            if ball:
                output = self.policy.predict(head, wrist, pose, with_features=True)
            elif data['mode'] == 'real-shadow':
                output = self.policy.predict_native(head, wrist, pose)
            else:
                output = self.policy.predict(head, wrist, pose)
        actions = np.asarray(output['actions'])
        if actions.shape != (100 if self.name == 'act' else 30, 8) or not np.isfinite(actions).all():
            raise ValueError('Invalid model chunk')
        result = dict(model=self.name, chunk=len(actions), target=actions[0].round(3).tolist())
        if ball:
            # Only visual features enter the task-specific readout. The block
            # stacking joint actions above are reported for comparison only.
            xy = output['features'].reshape(-1) @ self.weights + self.bias
            result['pickup'] = xy.tolist()
        if cuda:
            torch.cuda.synchronize()
        result.update(ms=round((time.perf_counter()-start)*1000,1),
                      setup_ms=round((start-before)*1000,1),
                      peak_mb=round((torch.cuda.max_memory_allocated() + getattr(self.policy, 'engine_bytes', 0))/1048576) if cuda else None,
                      device=torch.cuda.get_device_name() if cuda else 'CPU')
        return result


def reply(worker, line):
    try:
        if len(line) > LIMIT:
            raise ValueError('Oversized image pair')
        return json.dumps(worker.predict(json.loads(line)), allow_nan=False)
    except InsufficientMemory as exc:
        return json.dumps(dict(error=str(exc)))
    except Exception as exc:
        print('GEM inference failed:', type(exc).__name__, flush=True)
    # Drop the traceback's references to partially loaded tensors before GC.
    try:
        worker.unload()
    except Exception as exc:
        print('GEM cleanup failed:', type(exc).__name__, flush=True)
    return json.dumps(dict(error='Inference failed. Check the model files, GPU and camera pair.'))


def serve(address, worker):
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(address)
        server.listen(2)
        while True:
            server.settimeout(IDLE_UNLOAD if worker.name == 'xvla' else None)
            try:
                conn = server.accept()[0]
            except TimeoutError:
                worker.unload()
                continue
            with conn:
                conn.settimeout(15)
                try:
                    with conn.makefile('rb') as stream:
                        answer = reply(worker, stream.readline(LIMIT+1))
                    conn.sendall(answer.encode()+b'\n')
                except OSError:
                    pass


if __name__ == '__main__':
    serve(sys.argv[1], Worker(ROOT))
