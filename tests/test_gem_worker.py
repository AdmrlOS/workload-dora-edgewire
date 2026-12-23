import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
import gem_worker


class FakeWorker:
    def __init__(self):
        self.name, self.unloads = None, []

    def predict(self, data):
        self.name = data['model']
        return dict(model=self.name)

    def unload(self):
        self.unloads.append(self.name)
        self.name = None


class IdleTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.address, self.worker = folder.name+'/s', FakeWorker()
        patcher = patch.object(gem_worker, 'IDLE_UNLOAD', .05)
        patcher.start()
        self.addCleanup(patcher.stop)
        threading.Thread(target=gem_worker.serve, args=(self.address, self.worker), daemon=True).start()

    def ask(self, model):
        with socket.socket(socket.AF_UNIX) as client:
            for _ in range(100):
                try:
                    client.connect(self.address)
                    break
                except OSError:
                    time.sleep(.01)
            client.sendall(json.dumps(dict(model=model)).encode()+b'\n')
            return json.loads(client.makefile().readline())

    def test_idle_xvla_is_unloaded_once_and_the_worker_still_answers(self):
        self.ask('xvla')
        time.sleep(.3)
        self.assertEqual(self.worker.unloads, ['xvla'])
        self.assertEqual(self.ask('act'), dict(model='act'))

    def test_act_stays_loaded(self):
        self.ask('act')
        time.sleep(.2)
        self.assertEqual((self.worker.name, self.worker.unloads), ('act', []))


if __name__ == '__main__':
    unittest.main()
