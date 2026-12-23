import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

from dora_arm.gem import Skill
from dora_arm.runtime_stats import Trace, ResourceSampler
from dora_arm.telemetry import Store


class ResourceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = 0.
        self.sampler = ResourceSampler(self.root, lambda: self.now)

    def measure(self, usage, seconds=1.):
        self.now += seconds
        (self.root / 'cpu.stat').write_text(f'user_usec 37\nusage_usec {usage}\nsystem_usec 91\n')
        return self.sampler.sample()['cpu_pct']

    def test_model_memory_reads_each_live_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '41').mkdir()
            (root / '41/status').write_text('Name:\tllama-server\nVmRSS:\t  2621440 kB\nThreads:\t3\n')
            trace = Trace({})
            trace.pids.update(qwen=41, kokoro=42)
            self.assertEqual(trace.memory(root), dict(qwen=2560.0))

    def test_cpu_tracks_busy_cores_across_variable_intervals(self):
        self.assertIsNone(self.measure(500))
        self.assertEqual(self.measure(375500, .25), 150.)
        self.assertEqual(self.measure(625500, 2.), 12.5)
        self.assertEqual(self.measure(625500), 0.)

    def test_rebaseline_after_counter_reset_or_invalid_sample(self):
        self.measure(9000)
        self.assertIsNone(self.measure(0))
        self.assertEqual(self.measure(250000), 25.)
        self.assertIsNone(self.measure(250001, 0))
        self.assertIsNone(self.measure('invalid'))
        self.assertIsNone(self.measure(900000))
        self.assertEqual(self.measure(1900000), 100.)

    def test_optional_memory_counters_use_binary_units(self):
        self.assertEqual(self.sampler.sample(), dict(cpu_pct=None, memory_mib=None, limit_mib=None))
        (self.root / 'memory.current').write_text('1572864\n')
        (self.root / 'memory.max').write_text('max\n')
        self.assertEqual(self.sampler.sample(), dict(cpu_pct=None, memory_mib=1.5, limit_mib=None))
        (self.root / 'memory.current').write_text('-1')
        (self.root / 'memory.max').write_text(str(3 * 1024**3))
        self.assertEqual(self.sampler.sample(), dict(cpu_pct=None, memory_mib=None, limit_mib=3072.))


class MonitorTests(unittest.IsolatedAsyncioTestCase):
    async def test_collects_off_loop_and_keeps_gpu_load_separate(self):
        store = Store()
        skill = Skill(store, None, None, None)
        skill.socket = 'mock'
        skill.assistant.model.supervise = AsyncMock()
        stats = dict(cpu_pct=150., memory_mib=1024., limit_mib=None)
        threads = []

        def sample():
            threads.append(threading.get_ident())
            return stats

        with patch.object(ResourceSampler, 'sample', side_effect=sample), patch('dora_arm.gem.load_percent', return_value=5.):
            monitor = skill.monitor(None)
            await anext(monitor)
            try:
                async with asyncio.timeout(2):
                    while store.gem['load'] is None:
                        await asyncio.sleep(.005)
                self.assertNotIn(threading.get_ident(), threads)
                self.assertEqual(store.gem['load'], 5.)
                self.assertEqual(store.gem['resources'], stats)
            finally:
                await monitor.aclose()
