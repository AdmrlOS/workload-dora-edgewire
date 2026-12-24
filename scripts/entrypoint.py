"""Prepare the arm's recording directory, then run the service as an unprivileged user."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

# Admiral starts the container in /. The bridge and Dora graph use the app directory.
app = Path(__file__).resolve().parents[1]
records = Path("/data/dora-arm")
records.mkdir(mode=0o750, exist_ok=True)
directory = os.open(records, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
try:
    if os.getuid() == 0:
        os.fchown(directory, 10001, 10001)
finally:
    os.close(directory)
os.umask(0o027)
# The device mounts /run and /tmp as tmpfs. Prepare the dataflow after launch.
runtime = Path(tempfile.mkdtemp(prefix="dora-arm-", dir="/tmp"))
shutil.copy(app / "dataflow.yml", runtime / "dataflow.yml")
(runtime / "dora_arm").symlink_to(app / "dora_arm", target_is_directory=True)
if os.getuid() == 0:
    os.chown(runtime, 10001, 10001)
os.chdir(runtime)
os.environ["HOME"] = str(runtime)
# Grant the GPU device group when Tegra GPU nodes are present so both the
# policy worker and the local LLM server can use CUDA. An unprovisioned image
# continues to offer the simulator, teleoperation and recording.
gpu_group = None
if os.getuid() == 0 and Path('/dev/nvmap').exists():
    gpu_group = str(os.stat('/dev/nvmap').st_gid)
python = records / 'smolvla/gpu/bin/python'
if gpu_group is not None and python.is_file():
    endpoint = str(runtime / 'policy.sock')
    subprocess.Popen(['/usr/bin/setpriv', '--reuid=10001', '--regid=10001',
                      '--groups', gpu_group, '--no-new-privs',
                      str(python), '-I', str(app/'scripts/gem_worker.py'), endpoint],
                     env={**os.environ, 'OPENBLAS_NUM_THREADS':'1', 'OMP_NUM_THREADS':'2'})
    os.environ['GEM_SOCKET'] = endpoint
# Motor control is off unless the operator has deployed an access token. Only then
# may the service open serial ports. An adapter can be plugged in later, so take
# the group from the ports the board always has.
groups = [gpu_group] if gpu_group is not None else []
# A USB camera may use a different group from the Tegra GPU. Never add gid 0.
if os.getuid() == 0:
    from dora_arm.scene_camera import device
    for role in ('scene', 'wrist'):
        camera = device(role)
        if not camera:
            continue
        try:
            gid = camera.stat().st_gid
            if gid and str(gid) not in groups:
                groups.append(str(gid))
        except OSError:
            pass  # The camera can be unplugged at any time.
token = Path(os.environ.get('GEM_ARM_TOKEN_FILE', '/admrl/secrets/gem-arm-token'))
if os.getuid() == 0 and token.is_file():
    private = runtime / 'arm-token'
    private.touch(mode=0o400)
    os.chown(private, 10001, 10001)
    private.write_bytes(token.read_bytes())
    os.environ['GEM_ARM_TOKEN_FILE'] = str(private)
if os.getuid() == 0 and (token.is_file() or os.getenv('GEM_ARM_ADMIRAL') == '1'):
    ports = [os.stat(p).st_gid for pattern in ('ttyACM*', 'ttyUSB*', 'ttyTHS*', 'ttyS*') for p in Path('/dev').glob(pattern)]
    groups += sorted({str(gid) for gid in ports if gid})
command = ["/usr/local/bin/dora", "run", "dataflow.yml"]
if os.getuid() == 0:
    group_args = ["--groups", ",".join(groups)] if groups else ["--clear-groups"]
    command = ["/usr/bin/setpriv", "--reuid=10001", "--regid=10001",
               *group_args, "--no-new-privs", *command]
os.execv(command[0], command)
