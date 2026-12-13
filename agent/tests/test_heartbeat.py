import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from watcher import CollectionWatcher


class HeartbeatTests(unittest.TestCase):
    def test_reports_initial_collection_separately_from_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            watcher = object.__new__(CollectionWatcher)
            watcher.state_dir = Path(directory)
            watcher.equipment = 'eqA'
            watcher.server = 'http://server'
            watcher.key = 'key'
            watcher.observer = Mock()
            watcher.observer.is_alive.return_value = True
            watcher.recovery_complete = threading.Event()
            watcher.recovery_complete.set()
            watcher.lock = threading.Lock()
            watcher.send_retries = {}
            watcher.stopping = Mock()
            watcher.stopping.is_set.side_effect = [False, True]
            with sqlite3.connect(watcher.state_dir / 'state.sqlite3') as db:
                db.execute('CREATE TABLE initial_collection (equipment TEXT, status TEXT, failures INTEGER)')
                db.execute("INSERT INTO initial_collection VALUES ('eqA', 'collecting', 2)")
            with patch('watcher.requests.post') as post:
                watcher._heartbeat_worker()
            self.assertEqual(post.call_args.kwargs['json'], {'activity': 'collecting', 'initial_failures': 2, 'local_pending': 0, 'local_retrying': 0, 'local_failures': 0})
            self.assertEqual(post.call_args.kwargs['headers']['X-Equipment-Id'], 'eqA')

    def test_local_counts_include_unsubmitted_jobs_and_separate_recorded_failures(self):
        with tempfile.TemporaryDirectory() as directory:
            watcher = object.__new__(CollectionWatcher)
            watcher.state_dir = Path(directory)
            watcher.equipment = 'eqA'
            watcher.lock = threading.Lock()
            watcher.send_retries = {'job-a': 1}
            with sqlite3.connect(watcher.state_dir / 'state.sqlite3') as db:
                db.execute('CREATE TABLE jobs (equipment TEXT)')
                db.executemany('INSERT INTO jobs VALUES (?)', [('eqA',), ('eqA',), ('eqB',)])
                db.execute('CREATE TABLE capture_failures (equipment TEXT)')
                db.executemany('INSERT INTO capture_failures VALUES (?)', [('eqA',), ('eqB',)])
            self.assertEqual(watcher._local_status_counts(), {'local_pending': 2, 'local_retrying': 1, 'local_failures': 1})
