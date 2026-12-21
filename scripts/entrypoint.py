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
# Only the policy worker needs the GPU group. An unprovisioned image
# continues to offer the simulator, teleoperation and recording.
python = records / 'smolvla/gpu/bin/python'
if os.getuid() == 0 and python.is_file() and Path('/dev/nvmap').exists():
    endpoint = str(runtime / 'policy.sock')
    subprocess.Popen(['/usr/bin/setpriv', '--reuid=10001', '--regid=10001',
                      '--groups', str(os.stat('/dev/nvmap').st_gid), '--no-new-privs',
                      str(python), '-I', str(app/'scripts/gem_worker.py'), endpoint],
                     env={**os.environ, 'OPENBLAS_NUM_THREADS':'1', 'OMP_NUM_THREADS':'2'})
    os.environ['GEM_SOCKET'] = endpoint
command = ["/usr/local/bin/dora", "run", "dataflow.yml"]
if os.getuid() == 0:
    command = ["/usr/bin/setpriv", "--reuid=10001", "--regid=10001",
               "--clear-groups", "--no-new-privs", *command]
os.execv(command[0], command)
