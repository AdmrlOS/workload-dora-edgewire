"""Offline tests. Artificial encoder samples and JPEG envelopes, no motor clients."""
import csv
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts import audit_arm as audit


def capture(path, ticks, powered=False):
    path.mkdir()
    blob = bytearray()
    with (path/'encoders.csv').open('w') as enc, (path/'frames.csv').open('w') as idx, \
            (path/'arm.jsonl').open('w') as log:
        e, f = csv.writer(enc), csv.writer(idx)
        e.writerow('elapsed_s feedback_ms j1_turns sts1 sts2 sts3 j1_torque sts1_torque sts2_torque sts3_torque fault'.split())
        f.writerow('elapsed_s frame byte_start size digest'.split())
        for i, v in enumerate(ticks):
            stamp = (i+1)*100
            jpeg = b'\xff\xd8'+str(i).encode()+b'\xff\xd9'
            f.writerow([i/10, i, len(blob), len(jpeg), hashlib.sha256(jpeg).hexdigest()[:16]])
            blob.extend(jpeg)
            e.writerow([i/10, stamp, 0, v, 2909, 1893, 0, int(powered), 0, 0, 0])
            units = [dict(id=k, model=m, torque=powered and j==1, turns=0, position=pos,
                          moving=False, target=None, issue=None)
                     for j, ((k,m),pos) in enumerate(zip(audit.IDENTITIES, (0,v,2909,1893)))]
            a = dict(demo=False, feedback_ms=stamp, following=None,
                     can=dict(connected=True, units=units[:1]), sts=dict(connected=True, units=units[:0:-1]))
            print(json.dumps(dict(boot='boot', task=False, arm=a, elapsed_s=i/10)), file=log)
    (path/'scene.mjpg').write_bytes(blob)
    (path/'events.txt').write_text(f'0 started boot\n5 ended frames={len(ticks)} samples={len(ticks)}\n')
    return path


class AuditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_wrap_and_return(self):
        rows = audit.unwrap([[0, v, 3, 4] for v in [4090, 4, 4000, 0, 6]])
        self.assertEqual([p[1] for p in rows], [4090, 4100, 4000, 4096, 4102])
        with self.assertRaisesRegex(ValueError, 'half-turn'):
            audit.unwrap([[0,0,0,0],[0,0,2048,0]])

    def test_pause_does_not_count_as_stop_or_reversal(self):
        self.assertEqual(list(audit.reversals([0, 30, 30, 30, 29, 31, 31])), [])
        self.assertEqual(list(audit.reversals([0, 30, 30, 28, 12, 12, 0, 20])),
                         [('high', 2), ('low', 6)])

    def test_detect_small_motion_and_do_not_bridge_quiet_gaps(self):
        p = capture(self.root/'move', [10, 35, 55, 35, 10]+[10]*24+[25, 70, 10])
        r,_ = audit.analyze(p)
        self.assertEqual(len(r['small_changes']), 2)
        self.assertEqual(r['episodes'], [])
        self.assertIn('unverified', r['warnings'][0])
        self.assertEqual(r['small_changes'][0]['review_frames'][1]['raw'], 55)

    def test_stationary(self):
        r,_ = audit.analyze(capture(self.root/'still', [500]*40))
        self.assertFalse(r['episodes'] or r['small_changes'])

    def test_j1_direct_counts_and_partial_estimate_loss(self):
        p = capture(self.root/'direct', [50, 400, 50, 50])
        rows = list(csv.reader((p/'encoders.csv').read_text().splitlines()))
        rows[0].extend(['j1_estimate_unavailable', 'j1_shadow_count', 'j1_count_in_cpr'])
        log = list(map(json.loads, (p/'arm.jsonl').read_text().splitlines()))
        for i, (turns, count) in enumerate([(2, None), (0, -10), (0, None), (0, 4)]):
            local = None if count is None else count+30
            rows[i+1][2] = turns
            rows[i+1].extend([int(i > 0), count, local])
            log[i]['arm']['can']['units'][0].update(turns=turns, estimate_unavailable=i > 0,
                                                    shadow_count=count, count_in_cpr=local)
        with (p/'encoders.csv').open('w') as f:
            csv.writer(f).writerows(rows)
        (p/'arm.jsonl').write_text(''.join(json.dumps(s)+'\n' for s in log))
        r = audit.report([p], self.root)['sessions'][0]
        self.assertEqual(r['j1_diagnostics']['shadow_count'], dict(samples=2, min=-10, max=4, span_counts=14))
        self.assertEqual(r['j1_diagnostics']['count_in_cpr']['min'], 20)
        self.assertEqual(r['j1_diagnostics']['unavailable_reports'], 3)
        self.assertEqual(r['episodes'][0]['dominant'], 'STS 1')
        self.assertIsNone(r['episodes'][0]['spans_deg']['CAN 1'])
        self.assertIn('estimate unavailable', r['warnings'][0])
        html = (self.root/'report.html').read_text()
        self.assertIn('span 14 counts', html)
        self.assertIn('CAN 1 unknown', html)
        log[1]['arm']['can']['units'][0]['shadow_count'] = -11
        (p/'arm.jsonl').write_text(''.join(json.dumps(s)+'\n' for s in log))
        with self.assertRaisesRegex(ValueError, 'J1 counts'):
            audit.analyze(p)

    def test_full_out_and_back_when_moving_bit_is_always_false(self):
        p = capture(self.root/'pass', [3900,50,400,50,3900,50,400,50,3900], powered=True)
        r,_ = audit.analyze(p)
        e = r['episodes'][0]
        self.assertEqual(e['wrap_count'], 4)
        self.assertEqual([x['raw'] for x in e['reversals']], [400,3900,400])
        self.assertEqual(e['review_window']['return_error_deg'], 0)
        self.assertEqual(r['torque_seen'], ['STS 1'])
        self.assertIn('Torque present in this recording', e['flags'])

    def test_feedback_identity_and_safety_flags(self):
        for i, mutate in enumerate([
            lambda s: s.update(boot='changed'), lambda s:s.update(task=True),
            lambda s: s['arm'].update(demo=True), lambda s:s['arm'].update(feedback_ms=100),
            lambda s: s['arm']['sts']['units'][0].update(id=1),
            lambda s: s['arm']['can']['units'][0].update(issue='fault'),
            lambda s: s['arm']['can']['units'][0].update(torque=True),
            lambda s: s['arm']['sts']['units'][0].update(position=8),
            lambda s: s['arm']['sts']['units'][0].update(target=2900),
        ]):
            with self.subTest(i=i):
                p = capture(self.root/str(i), [200, 300, 400])
                file = p/'arm.jsonl'
                rows = [json.loads(s) for s in file.read_text().splitlines()]
                mutate(rows[1])
                file.write_text(''.join(json.dumps(s)+'\n' for s in rows))
                with self.assertRaises(ValueError):
                    audit.analyze(p)

    def test_fault_and_corruption_excluded_separately(self):
        ok, bad, interrupted = [capture(self.root/n, [800, 1000, 900]) for n in ('ok', 'bad', 'fault')]
        (bad/'scene.mjpg').write_bytes(b'broken')
        (interrupted/'events.txt').write_text('0 started boot\n3 interrupted Motor reported a fault\n')
        r = audit.report([ok,bad,interrupted], self.root)
        self.assertEqual([s['session'] for s in r['sessions']], ['ok'])
        self.assertEqual(len(r['rejected']), 2)
        self.assertTrue((self.root/'report.html').exists())

    def test_skew(self):
        self.assertIsNone(audit.nearest([.5, 1], .75))
        self.assertEqual(audit.nearest([.5,1], .62), 0)
