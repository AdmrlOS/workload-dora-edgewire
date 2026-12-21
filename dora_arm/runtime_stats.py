"""Workload-wide cgroup v2 counters for the dashboard."""
from pathlib import Path
import time


def _counter(path, key=None):
    """Return null for missing counters and the unlimited memory.max value."""
    try:
        value = path.read_bytes().strip()
    except OSError:
        return None
    if key is not None:
        for line in value.splitlines():
            fields = line.split()
            if len(fields) == 2 and fields[0] == key:
                value = fields[1]
                break
        else:
            return None
    return int(value) if len(value) <= 20 and value.isdigit() else None


def _mib(path):
    size = _counter(path)
    return round(size / (1024 * 1024), 1) if size is not None else None


class ResourceSampler:
    """Report CPU as 100% per busy core and cgroup usage and limit in MiB."""

    def __init__(self, root=Path('/sys/fs/cgroup'), clock=time.monotonic):
        self.root, self.clock = root, clock
        self.previous = None

    def sample(self):
        usage = _counter(self.root / 'cpu.stat', b'usage_usec')
        now = self.clock()
        cpu = None
        if self.previous is not None and usage is not None:
            before, used = self.previous
            if now > before and usage >= used:
                cpu = round(100 * (usage - used) / ((now - before) * 1_000_000), 1)
        self.previous = (now, usage) if usage is not None else None
        return dict(cpu_pct=cpu, memory_mib=_mib(self.root / 'memory.current'),
                    limit_mib=_mib(self.root / 'memory.max'))
