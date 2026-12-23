"""Exercise the passive recorder with synthetic HTTP responses only."""
import asyncio
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from scripts import record_arm as recorder


def snapshot(stamp=100):
    units = [dict(id=i, model=model, position=2000+i, speed=0., torque=True, moving=False, issue=None)
             for i, model in recorder.MOTORS]
    units[0].update(turns=-.1, torque=False)
    arm = dict(demo=False, feedback_ms=stamp, can=dict(connected=True, units=units[:1]),
               sts=dict(connected=True, units=units[:0:-1]))
    return dict(boot_id='boot', image_revision='test', runtime='dora', healthy=True,
                gem=dict(arm=arm, scene_camera=True, active=False))


def part(image):
    return b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n'%len(image)+image+b'\r\n'


class RecordTests(unittest.IsolatedAsyncioTestCase):
    def test_j1_direct_feedback(self):
        self.assertEqual(recorder.direct_feedback({}), [None, None, None])
        self.assertEqual(recorder.direct_feedback(dict(estimate_unavailable=False, shadow_count=0)),
                         [0, 0, None])
        for field in (dict(estimate_unavailable=1), dict(shadow_count=False), dict(count_in_cpr=1.5)):
            with self.assertRaises(ValueError):
                recorder.direct_feedback(field)

    def test_invalid_identity_and_feedback(self):
        for change in (lambda s: s.update(boot_id='other'), lambda s: s.update(image_revision='other'),
                       lambda s: s['gem']['arm'].update(demo=True),
                       lambda s: s['gem']['arm']['can'].update(connected=False),
                       lambda s: s['gem']['arm']['can']['units'][0].update(turns=float('nan')),
                       lambda s: s['gem']['arm']['sts']['units'][0].update(model='other')):
            s = snapshot()
            change(s)
            with self.assertRaises(ValueError):
                recorder.feedback(s, ('boot', 'test'))

    async def test_bad_jpeg(self):
        stream = asyncio.StreamReader()
        stream.feed_data(part(b'invalid'))
        stream.feed_eof()
        with self.assertRaises(ValueError):
            await recorder.jpeg(stream)

    async def test_reject_timestamp_regression(self):
        with tempfile.TemporaryDirectory() as tmp, recorder.ExitStack() as files:
            cap = recorder.Capture(files, Path(tmp)/'capture', ('boot', 'test'))
            with patch.object(recorder, 'state', return_value=snapshot(90)):
                with self.assertRaisesRegex(ValueError, 'discontinuous'):
                    await cap.encoders(None, 'http://stub', 100)
            self.assertEqual(cap.samples, 0)

    async def test_writes_only_unique_frames_and_samples(self):
        a, b = b'\xff\xd8a\xff\xd9', b'\xff\xd8b\xff\xd9'
        stream = asyncio.StreamReader()
        stream.feed_data(part(a)+part(a)+part(b))
        response = MagicMock(content_type='multipart/x-mixed-replace', content=stream)
        client = MagicMock(spec=['get'])
        client.get.return_value.__aenter__.return_value = response
        stamps = iter([100, 100, 200, 200, 300])

        async def get_state(*_):
            stamp = next(stamps, 300)
            s = snapshot(stamp)
            if stamp == 300:
                s['gem']['arm']['can']['units'][0].update(turns=0, estimate_unavailable=True,
                                                         shadow_count=-26, count_in_cpr=34)
            return s

        with tempfile.TemporaryDirectory() as tmp, patch.object(recorder, 'state', get_state):
            folder = Path(tmp)/'capture'
            await recorder.record(client, 'http://stub', folder, .4)
            self.assertEqual(folder.stat().st_mode & 0o077, 0)
            self.assertEqual((folder/'scene.mjpg').read_bytes(), a+b)
            frames = list(csv.DictReader((folder/'frames.csv').read_text().splitlines()))
            self.assertEqual([int(f['byte_start']) for f in frames], [0, len(a)])
            data = list(csv.DictReader((folder/'encoders.csv').read_text().splitlines()))
            self.assertEqual([r['feedback_ms'] for r in data], ['200','300'])
            keys = ('j1_estimate_unavailable', 'j1_shadow_count', 'j1_count_in_cpr')
            self.assertEqual([[r[k] for k in keys] for r in data], [['','',''], ['1','-26','34']])
            self.assertEqual([data[0][k] for k in ('j1_turns','sts1','sts2','sts3')], ['-0.1','2001','2002','2003'])
            self.assertEqual([json.loads(line)['boot'] for line in (folder/'arm.jsonl').read_text().splitlines()],
                             ['boot','boot'])
            with self.assertRaises(FileExistsError):
                await recorder.record(client, 'http://stub', folder, .4)
