import json
import subprocess
import sys
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / 'windows-chat-cli/scripts/chat.py'


class CliTests(unittest.TestCase):
    def test_help(self):
        result = subprocess.run([sys.executable, CLI, '--help'], capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn(b'qq', result.stdout)

    def test_reject_unsupported_actions(self):
        for args in [('wechat', 'history'), ('qq', 'send'), ('qq', 'list', 'extra')]:
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, CLI, *args], capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(json.loads(result.stdout)['ok'])
