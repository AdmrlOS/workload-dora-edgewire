"""Prepare the arm's recording directory, then run the service as an unprivileged user."""
import os
import shutil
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
shutil.copyfile(app / "dataflow.yml", runtime / "dataflow.yml")
(runtime / "dora_arm").symlink_to(app / "dora_arm", target_is_directory=True)
if os.getuid() == 0:
    os.chown(runtime, 10001, 10001)
os.chdir(runtime)
os.environ["HOME"] = str(runtime)
command = ["/usr/local/bin/dora", "run", "dataflow.yml"]
if os.getuid() == 0:
    command = ["/usr/bin/setpriv", "--reuid=10001", "--regid=10001",
               "--clear-groups", "--no-new-privs", *command]
os.execv(command[0], command)
