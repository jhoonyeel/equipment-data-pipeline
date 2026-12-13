import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import run_agents


class RunAgentsTests(unittest.TestCase):
    def test_discovers_only_directories_at_start_and_stops_children(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'eqA' / 'nested').mkdir(parents=True)
            (root / 'eqB').mkdir()
            (root / 'file').write_text('data')
            children = [MagicMock(), MagicMock()]
            for child in children:
                child.poll.return_value = None
            def stop(_):
                (root / 'eqC').mkdir()
                raise KeyboardInterrupt
            with patch.object(sys, 'argv', ['run_agents', '--root', str(root)]), patch.dict(os.environ, {}, clear=True), patch('run_agents.subprocess.Popen', side_effect=children) as popen, patch('run_agents.time.sleep', side_effect=stop):
                self.assertEqual(run_agents.main(), 0)
            self.assertEqual(popen.call_count, 2)
            for index, name in enumerate(('eqA', 'eqB')):
                args, kwargs = popen.call_args_list[index]
                self.assertEqual(args[0][args[0].index('--equipment') + 1], name)
                self.assertEqual(args[0][args[0].index('--state-dir') + 1], str(Path('.agent-state/devices') / name))
                self.assertEqual(kwargs['env']['AGENT_API_KEY'], run_agents.DEMO_KEYS[name])
                children[index].terminate.assert_called_once()
                children[index].wait.assert_called_once()

    def test_missing_key_starts_no_processes(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'unknown').mkdir()
            with patch.object(sys, 'argv', ['run_agents', '--root', tmp]), patch.dict(os.environ, {}, clear=True), patch('run_agents.subprocess.Popen') as popen:
                self.assertEqual(run_agents.main(), 1)
                popen.assert_not_called()

    def test_missing_key_skips_only_unregistered_device(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'eqA').mkdir()
            (Path(tmp) / 'eqE').mkdir()
            child = MagicMock()
            child.poll.return_value = None
            errors = io.StringIO()
            with patch.object(sys, 'argv', ['run_agents', '--root', tmp]), patch.dict(os.environ, {}, clear=True), patch('run_agents.subprocess.Popen', return_value=child) as popen, patch('run_agents.time.sleep', side_effect=KeyboardInterrupt), patch('sys.stderr', errors):
                self.assertEqual(run_agents.main(), 0)
            self.assertEqual(popen.call_count, 1)
            self.assertIn('eqA', popen.call_args.args[0])
            self.assertIn('eqE (인증 키 없음)', errors.getvalue())
            child.terminate.assert_called_once()

    def test_failed_child_stops_other_agents(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'eqA').mkdir()
            (Path(tmp) / 'eqB').mkdir()
            failed, other = MagicMock(), MagicMock()
            failed.poll.return_value = 1
            other.poll.return_value = None
            with patch.object(sys, 'argv', ['run_agents', '--root', tmp]), patch.dict(os.environ, {}, clear=True), patch('run_agents.subprocess.Popen', side_effect=[failed, other]):
                self.assertEqual(run_agents.main(), 1)
            other.terminate.assert_called_once()
