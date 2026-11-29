import json
import os
import tempfile
import unittest
from pathlib import Path

from avito_worker.socket_diagnostics import DiagnosticLog, frame_summary


class SocketDiagnosticsTests(unittest.TestCase):
    def test_frame_only_contains_allowlisted_keys_no_values(self):
        payload = '{"jsonrpc":"2.0","method":"secret-method","params":{"text":"private-message"},"buyer-name":"private-name"}'
        summary = frame_summary('received', {'payloadData': payload})
        self.assertEqual(summary['json_fields'], ['jsonrpc', 'method', 'params'])
        encoded = json.dumps(summary)
        for private in ('secret-method', 'private-message', 'private-name', 'buyer-name'):
            self.assertNotIn(private, encoded)
        self.assertFalse(frame_summary('sent', {'payloadData': '{not json'})['json_object'])

    def test_private_file_and_bounded_retention(self):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d) / 'logs'
            first = DiagnosticLog(directory, 24)
            first.write({'kind': 'observation_started'})
            first.close()
            self.assertEqual(first.path.stat().st_mode & 0o777, 0o600)
            os.utime(first.path, (1, 1))
            second = DiagnosticLog(directory, 24)
            self.assertFalse(first.path.exists())
            for _ in range(3000):
                second.write({'kind': 'frame', 'direction': 'received', 'json_fields': []})
            self.assertGreater(second.dropped, 0)
            second.close()
            self.assertLessEqual(second.path.stat().st_size, 256 * 1024)

    def test_shared_directory_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'shared'
            path.mkdir(mode=0o755)
            with self.assertRaises(PermissionError):
                DiagnosticLog(path)
