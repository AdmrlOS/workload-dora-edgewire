"""Check launcher invalidation and failure recovery without downloading Go modules."""
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import run as launcher


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name).resolve()
        self.repo, self.sdk = root / 'workload', root / 'edgewire'
        self.bundle, self.cache = self.repo / 'edgewire-client', self.repo / 'build/client'
        files = [self.bundle / name for name in ('main.go', 'go.mod', 'run.py', 'prepare.py', 'sync_assets.py')]
        files += [self.repo / 'www' / name for name in launcher.NAMES]
        files += [self.repo / 'foxglove/arm-observability.json', self.sdk / 'client.go', self.sdk / 'go.mod', self.sdk / 'vendor/github.com/AdmrlOS/quic-go/config.go']
        for file in files:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text('fixture\n')
        self.addCleanup(patch.stopall)
        patch.object(launcher, 'BUNDLE', self.bundle).start()
        patch.object(launcher, 'ROOT', self.repo).start()
        patch.object(sys, 'argv', ['run.py', '--build-only', '--edgewire', str(self.sdk), '--cache-dir', str(self.cache)]).start()
        self.builder = patch.object(launcher.subprocess, 'run', side_effect=self.build).start()

    def build(self, command, **kwargs):
        output = Path(command[command.index('--out') + 1])
        output.mkdir()
        (output / 'edgewire-browser-gateway').write_text('built client\n')
        (output / 'edgewire-browser-gateway').chmod(0o755)
        self.assertNotIn('env', kwargs)  # Honor the user's normal Go caches.

    def launch(self):
        with patch.dict(launcher.os.environ, {}, clear=True), contextlib.redirect_stdout(io.StringIO()):
            launcher.main()

    def test_unchanged_launch_skips_build_and_tracks_real_inputs(self):
        self.launch()
        self.launch()
        self.assertEqual(self.builder.call_count, 1)
        # Frontend, gateway, SDK and pinned QUIC edits all invalidate the binary.
        for file in [self.repo / 'www/app.js', self.bundle / 'main.go', self.sdk / 'client.go', self.sdk / 'vendor/github.com/AdmrlOS/quic-go/config.go']:
            before = self.builder.call_count
            file.write_text(file.read_text() + 'changed\n')
            self.launch()
            self.assertEqual(self.builder.call_count, before + 1)
        (self.bundle / 'README.md').write_text('Documentation only\n')
        self.launch()
        self.assertEqual(self.builder.call_count, 5)

    def test_deleted_source_and_modified_binary_invalidate(self):
        self.launch()
        (self.sdk / 'client.go').unlink()
        self.launch()
        (self.cache / 'app/edgewire-browser-gateway').write_text('changed binary\n')
        self.launch()
        self.assertEqual(self.builder.call_count, 3)

    def test_failed_rebuild_preserves_previous_app(self):
        self.launch()
        old = (self.cache / 'app/launcher-build.json').read_bytes()
        (self.bundle / 'main.go').write_text('changed\n')
        self.builder.side_effect = subprocess.CalledProcessError(1, ['go', 'build'])
        with self.assertRaises(subprocess.CalledProcessError):
            self.launch()
        self.assertEqual((self.cache / 'app/launcher-build.json').read_bytes(), old)
        self.assertEqual((self.cache / 'app/edgewire-browser-gateway').read_text(), 'built client\n')

    def test_run_opens_both_apps_and_preserves_explicit_opt_out(self):
        args = ['run.py', '--edgewire', str(self.sdk), '--cache-dir', str(self.cache), '--', '-org', 'org', '-device', 'device', '-open-foxglove=false']
        with patch.object(sys, 'argv', args), patch.object(launcher.os, 'execv') as execute:
            self.launch()
        command = execute.call_args.args[1]
        self.assertEqual(command[1:4], ['-local', '-open-browser', '-open-foxglove'])
        self.assertEqual(command[-1], '-open-foxglove=false')

    def test_unmanaged_cache_is_not_overwritten(self):
        self.cache.mkdir(parents=True)
        unrelated = self.cache / 'keep.txt'
        unrelated.write_text('keep\n')
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.launch()
        self.assertEqual(unrelated.read_text(), 'keep\n')
        self.builder.assert_not_called()


if __name__ == '__main__':
    unittest.main()
