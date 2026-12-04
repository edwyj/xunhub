"""Opt-in registration of the Windows desktop app for the current user."""

from pathlib import Path
from subprocess import list2cmdline

from .desktop_notify import TrayAction


_RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
_VALUE_NAME = 'XunHub'
_RUN_COMMAND_LIMIT = 260


def _startup_command(window, project, data_dir, port, config_path):
    args = [str(window), '--background']
    if not window.is_relative_to(project):
        args += ['--project-dir', str(project)]
    if data_dir != project / 'data':
        args += ['--data-dir', str(data_dir)]
    if port != 18767:
        args += ['--port', str(port)]
    if config_path is not None:
        args += ['--config', str(Path(config_path).resolve())]
    return list2cmdline(args)


def _registered(registry):
    try:
        with registry.OpenKey(registry.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, _ = registry.QueryValueEx(key, _VALUE_NAME)
    except FileNotFoundError:
        return False
    return isinstance(value, str) and bool(value)


def _set_registered(registry, command, enabled):
    try:
        if enabled:
            with registry.CreateKeyEx(registry.HKEY_CURRENT_USER, _RUN_KEY, 0, registry.KEY_SET_VALUE) as key:
                registry.SetValueEx(key, _VALUE_NAME, 0, registry.REG_SZ, command)
        else:
            try:
                with registry.OpenKey(registry.HKEY_CURRENT_USER, _RUN_KEY, 0, registry.KEY_SET_VALUE) as key:
                    registry.DeleteValue(key, _VALUE_NAME)
            except FileNotFoundError:
                pass
    except OSError:
        return '无法修改开机自启，请检查 Windows 启动设置。'
    return '开机自启已开启，登录 Windows 后启动到托盘。' if enabled else '开机自启已关闭。'


def startup_action(window, project, data_dir, port, config_path):
    import winreg

    try:
        registered = _registered(winreg)
    except OSError:
        return TrayAction('开机自启（状态未知）', None)
    command = _startup_command(window, project, data_dir, port, config_path)
    if not registered and len(command.encode('utf-16-le')) // 2 > _RUN_COMMAND_LIMIT:
        return TrayAction('开机自启（启动路径过长）', None)
    return TrayAction('开机自启', lambda: _set_registered(winreg, command, not registered), registered)
