"""Install the pinned GEM ACT checkpoint on the private persistent data volume."""
import argparse
import hashlib
import os
import subprocess
import venv
from pathlib import Path
from urllib.request import urlopen

BASE = ('https://huggingface.co/jclinton1/act-gem-stack-blocks-three-200k-val/'
        'resolve/286b0390b673612e427bf9d45168b1bbea20d31b/')
ASSETS = {
    'model.safetensors': '0853fb167190c43a83083bf272eac0d4c4019d172e29a51629a0f26c1932191d',
    'policy_preprocessor_step_3_normalizer_processor.safetensors':
        '385f820def300c5e5a49f79241a0ba236e03f2edd1e689b8f3dc705c9b02a7a3',
}

TENSORRT = ('https://pypi.nvidia.com/tensorrt-cu13-libs/'
            'tensorrt_cu13_libs-11.5.0.63-py3-none-manylinux_2_35_aarch64.whl'
            '#sha256=40787f61b12232cf53658e8404adadf2315f05d6fa6f52cc294efad6dcd85b97')


def install_runtime(folder):
    # Preserve the existing Jetson Python 3.13 CUDA environment across rollouts.
    python = folder/'bin/python'
    if not python.is_file():
        venv.create(folder, with_pip=True)
    wheel = ('https://download-r2.pytorch.org/whl/cu132/'
             'torch-2.14.1%2Bcu132-cp313-cp313-manylinux_2_28_aarch64.whl'
             '#sha256=b7c689c28eb093830b520a52ecd5ecd347998a9270d932e45f519e6160570dc0')
    temp = folder.parent/'tmp'
    temp.mkdir(exist_ok=True)
    subprocess.run([str(python), '-m', 'pip', 'install', '--only-binary=:all:', '--no-cache-dir',
                    '--timeout', '120', wheel, 'pillow==12.1.1', 'safetensors==0.7.0',
                    'numpy==2.3.5', 'tokenizers==0.22.2',
                    TENSORRT, 'tensorrt-cu13-bindings==11.5.0.63', 'onnx==1.24.0', 'onnxscript==0.7.2'],check=True,env={**os.environ,'TMPDIR':str(temp)})


def install(root):
    root.mkdir(exist_ok=True, parents=True)
    for name, expected in ASSETS.items():
        target = root / name
        candidate = target
        if not target.exists():
            candidate = root / (name + '.part')
            with urlopen(BASE + name, timeout=120) as response, candidate.open('wb') as f:
                while block := response.read(1024 * 1024):
                    f.write(block)
        with candidate.open('rb') as f:
            if hashlib.file_digest(f, 'sha256').hexdigest() != expected:
                raise ValueError('Unexpected digest for ' + name)
        if candidate != target:
            candidate.replace(target)
        print('Verified', name, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--runtime', type=Path, help='also prepare a fresh Jetson CUDA environment')
    args = parser.parse_args()
    if args.runtime:
        install_runtime(args.runtime)
    install(args.directory)
    if args.runtime:
        engine = Path(__file__).with_name('gem_act_engine.py')
        subprocess.run([str(args.runtime/'bin/python'), '-I', str(engine), str(args.directory)], check=True)
