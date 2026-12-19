import json
import os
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
        self.assertIn(b'wechat history', result.stdout)

    def test_reject_unsupported_actions(self):
        for args in [('wxwork', 'history', 'unexpected'), ('dingtalk', 'history', '--pages', '12'),
                     ('wxwork', 'send'), ('dingtalk', 'send'), ('wxwork', 'search', ''),
                     ('dingtalk', 'switch', '--restore'), ('wxwork', 'restore', '--restore'),
                     ('dingtalk', 'list', 'extra'), ('qq', 'send'),
                     ('qq', 'list', 'extra'), ('wechat', 'history', '群聊'),
                     ('wechat', 'history', '--restore', '--restore'),
                     ('wechat', 'history', '--pages', '--restore', '1'),
                     ('wechat', 'history', '--pages'), ('wechat', 'read', '--pages', '1'),
                     ('wechat', 'history', '--pages', '2', '--pages', '3'),
                     ('wechat', 'search'), ('wechat', 'search', '   '),
                     ('wechat', 'search', '--pages', '2'),
                     ('wechat', 'search', '示例', '--all', '--all'),
                     ('wechat', 'search', '示例', '--pages', '11'),
                     ('wechat', 'switch', '--restore'), ('wechat', 'switch', 'aa', 'bb'),
                     ('wechat', 'list', 'aa'), ('wechat', 'restore', '--restore'),
                     ('wechat', 'send'), ('wechat', 'switch', 'aa', '--pages', '2'),
                     *(('wechat', 'history', '--pages', v) for v in ('0', '-1', '11', '2.5', 'two'))]:
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, CLI, *args], capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(json.loads(result.stdout)['ok'])

    def test_missing_node_stops_before_desktop_access(self):
        for args in ([], ['--pages', '1'], ['--restore', '--pages', '10']):
            with self.subTest(args=args):
                result = subprocess.run(
                    [sys.executable, CLI, 'wechat', 'history', *args],
                    env=dict(os.environ, QQCLI_NODE=str(CLI.parent / 'missing-test-node.exe')),
                    capture_output=True)
                self.assertEqual(result.returncode, 2)
                self.assertIn('QQCLI_NODE', json.loads(result.stdout)['error'])
