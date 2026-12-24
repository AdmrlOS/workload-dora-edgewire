"""Memory limits and inference failures with no GPU, motor bus or model files."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from dora_arm.gem import Skill
from dora_arm.runtime_stats import available_memory_mib
from dora_arm.telemetry import Store
from scripts import gem_worker


class PolicyServices(unittest.IsolatedAsyncioTestCase):
    async def test_only_managed_arm_skips_planner_and_voice(self):
        for flag, demo, viewer, managed in [
                ('1', '', True, True), ('0', '', True, False),
                ('1', '1', True, False), ('1', '', False, False)]:
            with self.subTest(flag=flag, demo=demo, viewer=viewer), patch.dict(
                    os.environ, GEM_ARM_ADMIRAL=flag, GEM_ARM_DEMO=demo, GEM_SOCKET=''), \
                    patch('dora_arm.arm.read_token', return_value=None):
                skill = Skill(Store(), None, None, None, motor_viewer=Mock() if viewer else None)
                skill.arm.supervise = AsyncMock()
                skill.assistant.model.supervise = AsyncMock()
                skill.voice.supervise = AsyncMock()
                monitor = skill.monitor(None)
                await anext(monitor)
                try:
                    await asyncio.sleep(0)
                    skill.arm.supervise.assert_awaited_once()
                    for supervise in (skill.assistant.model.supervise, skill.voice.supervise):
                        self.assertEqual(supervise.await_count, int(not managed))
                    if managed:
                        self.assertEqual(skill.state['assistant']['runtime'], 'disabled')
                        self.assertEqual(skill.state['voice']['stt_runtime'], 'disabled')
                finally:
                    await monitor.aclose()


class Headroom(unittest.TestCase):
    def test_tightest_limit_skips_only_inactive_file_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            host = root / 'meminfo'
            self.assertIsNone(available_memory_mib(host, root))
            host.write_text('MemAvailable:   3145728 kB\nSwapFree: 5242880 kB\n')
            (root / 'memory.max').write_text('max')
            self.assertEqual(available_memory_mib(host, root), 3072)
            (root / 'memory.max').write_text(str(4096 << 20))
            (root / 'memory.current').write_text(str(3072 << 20))
            (root / 'memory.stat').write_text(f'inactive_anon {512 << 20}\ninactive_file {1024 << 20}\n')
            self.assertEqual(available_memory_mib(host, root), 2048)
            (root / 'memory.current').write_text(str(1024 << 20))
            self.assertEqual(available_memory_mib(host, root), 3072)
            (root / 'memory.current').write_text(str(6000 << 20))
            self.assertEqual(available_memory_mib(host, root), 0)


class PolicyWorker(unittest.TestCase):
    request = json.dumps(dict(model='xvla', head='head', wrist='wrist',
                              mode='real-shadow', positions=[0]*8))

    def setUp(self):
        self.worker = gem_worker.Worker(Path('unused'))
        self.torch, self.xvla = Mock(), Mock()
        self.enterContext(patch.dict(sys.modules, torch=self.torch, gem_xvla=self.xvla))
        self.free = self.enterContext(patch.object(gem_worker, 'available_memory_mib'))
        self.decode = self.enterContext(patch.object(gem_worker, 'decode'))

    def test_xvla_declines_under_pressure_after_eviction_and_recovers(self):
        self.worker.name, self.worker.policy = 'act', object()

        def headroom():
            self.assertIsNone(self.worker.policy)
            self.torch.cuda.empty_cache.assert_called_once()
            return gem_worker.XVLA_MIN_MIB - 1

        self.free.side_effect = headroom
        result = json.loads(gem_worker.reply(self.worker, self.request))
        self.assertIn('Try ACT', result['error'])
        self.xvla.GemXVLA.assert_not_called()
        self.free.side_effect = None
        self.free.return_value = gem_worker.XVLA_MIN_MIB
        self.worker.load('xvla')
        self.free.return_value = 100  # warm weights need no additional allocation
        self.worker.load('xvla')
        self.assertEqual(self.free.call_count, 2)
        self.xvla.GemXVLA.assert_called_once()

    def test_failed_setup_reclaims_cache_and_leaves_worker_available(self):
        self.free.return_value = 4096
        self.xvla.GemXVLA.side_effect = RuntimeError('private error detail')
        result = json.loads(gem_worker.reply(self.worker, self.request))
        self.assertNotIn('private', result['error'])
        self.assertEqual(self.torch.cuda.empty_cache.call_count, 2)
        self.assertIsNone(self.worker.name)
        self.xvla.GemXVLA.side_effect = None
        self.worker.load('xvla')
        self.assertEqual(self.worker.name, 'xvla')

    def test_invalid_camera_data_does_not_load_a_policy(self):
        self.decode.side_effect = ValueError()
        self.assertIn('error', json.loads(gem_worker.reply(self.worker, self.request)))
        self.free.assert_not_called()
        self.xvla.GemXVLA.assert_not_called()
