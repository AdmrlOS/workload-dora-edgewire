"""Model timings and workload-wide cgroup v2 counters for the dashboard."""
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from statistics import median
import time


class Trace:
    """Every model reports here. Holds timings only, never prompts, speech or images."""

    def __init__(self, state, clock=time.monotonic):
        self.state, self.clock = state, clock
        self.recent, self.pids = {}, {}
        self.models = state['perf'] = {}
        self.begin()

    def record(self, model, ms, rate=None):
        """Count one completed inference. Rate is in the model's own unit."""
        recent = self.recent.setdefault(model, deque(maxlen=32))
        recent.append(ms)
        calls = self.models.get(model, {}).get('calls', 0) + 1
        self.models[model] = dict(calls=calls, ms=round(ms, 1), p50=round(median(recent), 1),
                                  rate=round(rate, 1) if rate else None)

    def memory(self, proc=Path('/proc')):
        """Resident MiB of each model's own process. Tegra GPU buffers are not in this figure."""
        sizes = {model: _counter(proc / str(pid) / 'status', b'VmRSS:') for model, pid in list(self.pids.items())}
        return {model: round(kib / 1024, 1) for model, kib in sizes.items() if kib is not None}

    def begin(self, keep=None):
        """Start a request. Speech that produced it stays as its first stage."""
        kept = self.state.get('pipeline', {})
        self.state['pipeline'] = kept if keep and set(kept) == {keep} else {}

    @contextmanager
    def stage(self, name, by):
        """Time one step of the request. Repeated steps add up."""
        previous = self.state['pipeline'].get(name, {})
        stage = self.state['pipeline'][name] = dict(
            by=by, status='active', ms=previous.get('ms', 0), n=previous.get('n', 0) + 1)
        start = self.clock()
        try:
            yield stage
            stage['status'] = 'done'
        finally:
            if stage['status'] == 'active':
                stage['status'] = 'failed'
            stage['ms'] = round(stage['ms'] + (self.clock() - start) * 1000, 1)


def _counter(path, key=None):
    """Return null for missing counters and the unlimited memory.max value."""
    try:
        value = path.read_bytes().strip()
    except OSError:
        return None
    if key is not None:
        for line in value.splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[0] == key:
                value = fields[1]
                break
        else:
            return None
    return int(value) if len(value) <= 20 and value.isdigit() else None


def _mib(path):
    size = _counter(path)
    return round(size / (1024 * 1024), 1) if size is not None else None


def available_memory_mib(meminfo=Path('/proc/meminfo'), root=Path('/sys/fs/cgroup')):
    """Estimate shared Jetson RAM available within the host and workload limits."""
    host = _counter(meminfo, b'MemAvailable:')
    available = [] if host is None else [host * 1024]
    limit = _counter(root / 'memory.max')
    if limit is not None:
        used = _counter(root / 'memory.current')
        if used is not None:
            # Checkpoint file pages can remain charged after eviction. Discount
            # only the inactive file cache, never anonymous memory or swap.
            inactive = _counter(root / 'memory.stat', b'inactive_file') or 0
            working_set = max(0, used - inactive)
            available.append(max(0, limit - working_set))
    return min(available) // (1024 * 1024) if available else None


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
