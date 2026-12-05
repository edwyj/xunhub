"""Account discovery sees only folder names and structure under temporary roots."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from xunhub.account_discovery import discover, validate


PROJECT_ROOT = Path(__file__).resolve().parent.parent


class AccountDiscoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def qq_account(self, parent, name='123456'):
        account = parent / name
        (account / 'nt_qq' / 'nt_db').mkdir(parents=True)
        (account / 'nt_qq' / 'nt_db' / 'nt_msg.db').write_bytes(b'')
        return account

    def wechat_account(self, parent, name='wxid_example'):
        account = parent / name
        (account / 'db_storage').mkdir(parents=True)
        return account

    def test_unique_qq_candidate(self):
        root = self.root / 'qq'
        account = self.qq_account(root)
        self.assertEqual(discover('qq', roots=[root]),
                         [{'path': str(account), 'account': '123456'}])

    def test_unique_wechat_candidate_in_both_root_layouts(self):
        new_layout = self.root / 'xwechat_files'
        old_layout = self.root / 'WeChat Files'
        new_account = self.wechat_account(new_layout, 'wxid_new')
        old_account = self.wechat_account(old_layout, 'wxid_old')
        self.assertEqual(discover('wechat', roots=[new_layout]),
                         [{'path': str(new_account), 'account': 'wxid_new'}])
        self.assertEqual(discover('wechat', roots=[old_layout]),
                         [{'path': str(old_account), 'account': 'wxid_old'}])

    def test_multiple_candidates_are_ordered_by_account(self):
        root = self.root / 'qq'
        for name in ('333', '111', '222'):
            self.qq_account(root, name)
        self.assertEqual([item['account'] for item in discover('qq', roots=[root])],
                         ['111', '222', '333'])

    def test_missing_roots_are_skipped(self):
        self.assertEqual(discover('qq', roots=[self.root / 'missing']), [])
        self.assertEqual(discover('wechat', roots=[self.root / 'missing']), [])

    def test_empty_root_finds_nothing(self):
        root = self.root / 'qq'
        root.mkdir()
        self.assertEqual(discover('qq', roots=[root]), [])

    def test_qq_leaf_name_must_be_ascii_digits(self):
        root = self.root / 'qq'
        self.qq_account(root, 'account-123')
        self.qq_account(root, '１２３')
        self.assertEqual(discover('qq', roots=[root]), [])

    def test_qq_requires_nt_msg_db_file(self):
        root = self.root / 'qq'
        (root / '123456' / 'nt_qq' / 'nt_db').mkdir(parents=True)
        self.assertEqual(discover('qq', roots=[root]), [])

    def test_qq_nt_msg_db_must_not_be_a_directory(self):
        root = self.root / 'qq'
        (root / '123456' / 'nt_qq' / 'nt_db' / 'nt_msg.db').mkdir(parents=True)
        self.assertEqual(discover('qq', roots=[root]), [])

    def test_wechat_db_storage_must_not_be_a_file(self):
        root = self.root / 'wechat'
        account = root / 'wxid_example'
        account.mkdir(parents=True)
        (account / 'db_storage').write_bytes(b'')
        self.assertEqual(discover('wechat', roots=[root]), [])

    def test_symlinked_candidate_is_skipped(self):
        root = self.root / 'qq'
        root.mkdir()
        target = self.qq_account(self.root / 'elsewhere', '123456')
        link = root / '123456'
        try:
            os.symlink(target, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symbolic links are not available on this system')
        self.assertEqual(discover('qq', roots=[root]), [])

    def test_duplicate_paths_across_roots_are_deduplicated(self):
        root = self.root / 'qq'
        self.qq_account(root)
        self.assertEqual(len(discover('qq', roots=[root, root])), 1)

    def test_validate_accepts_one_selected_account(self):
        account = self.qq_account(self.root / 'qq')
        self.assertEqual(validate('qq', str(account)), '123456')
        wechat = self.wechat_account(self.root / 'wechat', 'wxid_example')
        self.assertEqual(validate('wechat', str(wechat)), 'wxid_example')

    def test_validate_rejects_invalid_selection(self):
        empty = self.root / 'empty'
        empty.mkdir()
        with self.assertRaises(ValueError):
            validate('qq', str(empty))
        with self.assertRaises(ValueError):
            validate('qq', str(self.root / 'missing'))
        wechat = self.wechat_account(self.root / 'wechat', 'wxid_example')
        with self.assertRaises(ValueError):
            validate('qq', str(wechat))
        with self.assertRaises(ValueError):
            validate('unknown', str(wechat))

    def test_cli_validates_one_path(self):
        account = self.qq_account(self.root / 'qq')
        result = subprocess.run(
            [sys.executable, '-B', '-m', 'xunhub.account_discovery', 'qq', '--json', '--path', str(account)],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            'client': 'qq', 'path': str(account), 'account': '123456'})

    def test_cli_emits_json_for_temporary_home(self):
        documents = self.root / 'Documents'
        account = self.qq_account(documents / 'Tencent Files')
        environment = dict(os.environ)
        environment['USERPROFILE'] = str(self.root)
        environment['HOME'] = str(self.root)
        environment['PYTHONDONTWRITEBYTECODE'] = '1'
        result = subprocess.run(
            [sys.executable, '-B', '-m', 'xunhub.account_discovery', 'qq', '--json'],
            cwd=PROJECT_ROOT, env=environment, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(set(payload), {'client', 'candidates'})
        self.assertEqual(payload['client'], 'qq')
        self.assertEqual(payload['candidates'], [{'path': str(account), 'account': '123456'}])
        for item in payload['candidates']:
            self.assertEqual(set(item), {'account', 'path'})
            self.assertTrue(Path(item['path']).is_relative_to(self.root))


if __name__ == '__main__':
    unittest.main()
