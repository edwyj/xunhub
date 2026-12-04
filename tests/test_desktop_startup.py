import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from xunhub.desktop_startup import startup_action


class DesktopStartupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='xunhub startup ')
        self.addCleanup(folder.cleanup)
        self.project = Path(folder.name).resolve()
        self.desktop = self.project / 'publish' / 'XunHub.exe'
        self.registry = SimpleNamespace(HKEY_CURRENT_USER=object(), REG_SZ=1, KEY_SET_VALUE=2)
        key = MagicMock()
        key.__enter__.return_value = key
        self.registry.OpenKey = Mock(return_value=key)
        self.registry.CreateKeyEx = Mock(return_value=key)
        self.registry.values = {'OtherApp': 'untouched.exe'}

        def read(_, name):
            if name not in self.registry.values:
                raise FileNotFoundError
            return self.registry.values[name], self.registry.REG_SZ

        def delete(_, name):
            if name not in self.registry.values:
                raise FileNotFoundError
            del self.registry.values[name]

        self.registry.QueryValueEx = Mock(side_effect=read)
        self.registry.SetValueEx = Mock(side_effect=lambda _, name, reserved, kind, value:
                                       self.registry.values.__setitem__(name, value))
        self.registry.DeleteValue = Mock(side_effect=delete)
        scope = patch.dict('sys.modules', {'winreg': self.registry})
        scope.start()
        self.addCleanup(scope.stop)

    def action(self, *, data=None, port=18767, config=None):
        return startup_action(self.desktop, self.project, data or self.project / 'data', port, config)

    def test_toggle_is_opt_in_and_changes_only_its_entry(self):
        off = self.action()
        self.assertEqual(off.label, '开机自启')
        self.assertFalse(off.checked)
        self.registry.SetValueEx.assert_not_called()
        off.activate()
        self.assertEqual(self.registry.values['XunHub'],
                         subprocess.list2cmdline([str(self.desktop), '--background']))
        on = self.action()
        self.assertTrue(on.checked)
        on.activate()
        self.assertFalse(self.action().checked)
        self.assertEqual(self.registry.values, {'OtherApp': 'untouched.exe'})
        self.registry.OpenKey.assert_called_with(self.registry.HKEY_CURRENT_USER,
                                                 r'Software\Microsoft\Windows\CurrentVersion\Run')

    def test_custom_data_and_config_are_preserved_in_absolute_background_command(self):
        # Keep the fictional command below the Windows Run length limit.
        root = self.project.anchor
        self.project = Path(root) / 'XunHub Project'
        self.desktop = Path(root) / 'XunHub Release' / 'XunHub.exe'
        data, config = Path(root) / 'XunHub Data', Path(root) / 'config folder' / 'config.json'
        self.action(data=data, port=9821, config=config).activate()
        self.assertEqual(self.registry.values['XunHub'], subprocess.list2cmdline([
            str(self.desktop), '--background', '--project-dir', str(self.project),
            '--data-dir', str(data), '--port', '9821', '--config', str(config)]))

    def test_missing_registry_can_be_enabled_but_failed_reads_are_disabled(self):
        self.registry.OpenKey.side_effect = FileNotFoundError
        self.assertFalse(self.action().checked)
        self.assertIsNotNone(self.action().activate)
        self.registry.OpenKey.side_effect = PermissionError
        self.assertIsNone(self.action().activate)
        self.registry.SetValueEx.assert_not_called()
