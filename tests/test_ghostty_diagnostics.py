"""Exercise the native-log wrapper without a compositor or a real crash."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
import ghostty_diagnostics as diagnostics


class GhosttyDiagnosticsTests(unittest.TestCase):
    def run_child(self, script):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name) / 'logs'
        result = subprocess.run([sys.executable, str(Path(diagnostics.__file__)), str(directory),
                                 sys.executable, '-c', script],
                                capture_output=True, text=True, timeout=15)
        return result, directory

    def test_native_stderr_and_clean_exit_are_retained_privately(self):
        result, directory = self.run_child(
            "import os, sys; print('info(termio): initialized', file=sys.stderr); "
            "print(os.environ['GHOSTTY_LOG'], file=sys.stderr)")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('info(termio): initialized', (directory / 'runtime.log').read_text())
        self.assertIn('stderr', (directory / 'runtime.log').read_text())
        metadata = json.loads((directory / 'metadata.json').read_text())
        self.assertEqual(metadata['returncode'], 0)
        self.assertIsNone(metadata['signal'])
        self.assertGreater(metadata['pid'], 0)
        self.assertTrue(Path(metadata['archived_executable']).is_file())
        self.assertNotIn('crash_report', metadata)
        self.assertEqual((directory / 'runtime.log').stat().st_mode & 0o777, 0o600)
        self.assertEqual((directory / 'metadata.json').stat().st_mode & 0o777, 0o600)

    def test_each_launch_prunes_earlier_attempts(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        with patch.object(diagnostics.ghostty_crash, 'ATTEMPTS_KEPT', 2):
            for number in range(4):
                self.assertEqual(diagnostics.supervise(root / f'attempt-{number}', [sys.executable, '-c', 'pass']), 0)
                os.utime(root / f'attempt-{number}', (number + 1, number + 1))
        self.assertEqual(sorted(path.name for path in root.iterdir()), ['attempt-2', 'attempt-3', 'binaries'])
        self.assertEqual(len(list((root / 'binaries').iterdir())), 1)

    def test_unremovable_earlier_attempts_do_not_stop_the_launch(self):
        with patch.object(diagnostics.ghostty_crash, 'prune', side_effect=PermissionError('read-only')):
            result_directory = Path(tempfile.mkdtemp())
            self.addCleanup(diagnostics.shutil.rmtree, result_directory, ignore_errors=True)
            self.assertEqual(diagnostics.supervise(result_directory / 'logs', [sys.executable, '-c', 'pass']), 0)

    def test_signal_exit_preserves_last_native_message(self):
        result, directory = self.run_child(
            "import os, signal, sys; print('last I/O message', file=sys.stderr, flush=True); "
            "os.kill(os.getpid(), signal.SIGTERM)")
        self.assertEqual(result.returncode, 143)
        self.assertIn('last I/O message', (directory / 'runtime.log').read_text())
        metadata = json.loads((directory / 'metadata.json').read_text())
        self.assertEqual(metadata['signal'], 'SIGTERM')
        self.assertEqual(metadata['returncode'], -15)
        self.assertNotIn('crash_report', metadata)

    def test_bounded_log_retains_recent_output(self):
        stream = io.BytesIO()
        with patch.object(diagnostics, 'LIMIT', 1024):
            for _ in range(100):
                diagnostics.append_bounded(stream, b'old message\n' * 8)
            diagnostics.append_bounded(stream, b'final diagnostic')
        self.assertLessEqual(len(stream.getvalue()), 1024)
        self.assertTrue(stream.getvalue().endswith(b'final diagnostic'))

    def test_unwritable_diagnostics_falls_back_to_original_command(self):
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / 'not-a-directory'
            file.write_text('occupied')
            result = subprocess.run([sys.executable, str(Path(diagnostics.__file__)), str(file),
                                     sys.executable, '-c', "print('launched')"],
                                    capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('launched', result.stdout)

    def test_log_open_failure_after_metadata_does_not_block_launch(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / 'logs'
            directory.mkdir()
            (directory / 'runtime.log').mkdir()
            result = subprocess.run([sys.executable, str(Path(diagnostics.__file__)), str(directory),
                                     sys.executable, '-c', "print('launched')"],
                                    capture_output=True, text=True, timeout=15)
            self.assertTrue((directory / 'metadata.json').exists())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('launched', result.stdout)

    def test_logging_failure_after_child_launch_never_launches_again(self):
        def failed(directory, argv, launched):
            launched.append(123)
            raise OSError('logging failed')
        with patch.object(diagnostics, 'supervise', side_effect=failed), \
             patch.object(diagnostics.os, 'execvp') as launch:
            with self.assertRaises(OSError):
                diagnostics.main(Path('/unused'), ['ghostty'])
        launch.assert_not_called()

    def test_failed_crash_collection_preserves_child_exit_and_is_recorded(self):
        previous_umask = os.umask(0o077)
        self.addCleanup(os.umask, previous_umask)
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / 'logs'
            with patch.object(diagnostics, 'version', return_value='test'), \
                 patch.object(diagnostics.signal, 'signal'), \
                 patch.object(diagnostics.ghostty_crash, 'collect', side_effect=OSError('unavailable')):
                code = diagnostics.supervise(directory, [sys.executable, '-c', 'raise SystemExit(23)'])
            self.assertEqual(code, 23)
            metadata = json.loads((directory / 'metadata.json').read_text())
            self.assertEqual(metadata['returncode'], 23)
            self.assertEqual(metadata['crash_report']['status'], 'collection_failed')

    def test_binary_archive_failure_does_not_prevent_launch(self):
        previous_umask = os.umask(0o077)
        self.addCleanup(os.umask, previous_umask)
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / 'logs'
            with patch.object(diagnostics, 'version', return_value='test'), \
                 patch.object(diagnostics.signal, 'signal'), \
                 patch.object(diagnostics.ghostty_crash, 'archive_executable', side_effect=OSError('full')):
                code = diagnostics.supervise(directory, [sys.executable, '-c', 'raise SystemExit(23)'])
            self.assertEqual(code, 23)
            metadata = json.loads((directory / 'metadata.json').read_text())
            self.assertEqual(metadata['binary_archive_error'], 'OSError')
            self.assertNotIn('archived_executable', metadata)
