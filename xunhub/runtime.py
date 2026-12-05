"""Own one local web server and explicitly configured background readers.

No client is opened or logged in here. Background readers retain their own
checkpoints; interruptions are never represented as complete coverage.
"""
import argparse
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from dataclasses import dataclass
from io import TextIOWrapper
from pathlib import Path

from .config import ROOT, Settings
from .store import Store
from .window_reader import collector_key


class AlreadyRunning(RuntimeError):
    pass


class PortInUse(RuntimeError):
    pass


class InstanceLock:
    """An OS lock, not a stale PID claim. Closing the process releases it."""
    def __init__(self, path, port):
        self.path, self.port, self.file = Path(path), port, None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        file = self.path.open('a+b')
        if file.seek(0, 2) == 0:
            file.write(b'\0')
            file.flush()
        file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            file.close()
            raise AlreadyRunning('此数据目录已有 XunHub 正在运行，请使用现有窗口。') from error
        self.file = file
        file.seek(0)
        file.truncate()
        file.write(json.dumps({'pid': os.getpid(), 'port': self.port}).encode())
        file.flush()
        return self

    def __exit__(self, *args):
        if self.file:
            self.file.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_UN)
            self.file.close()
            self.file = None


def bind_loopback(port, *, retries=0, retry_delay=0.5):
    for attempt in range(retries + 1):
        bound = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == 'nt':
                bound.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            bound.bind(('127.0.0.1', port))
            bound.listen(128)
            return bound
        except OSError as error:
            bound.close()
            if attempt < retries:
                time.sleep(retry_delay)
                continue
            raise PortInUse(f'本机端口 {port} 已被占用，未启动采集器；请先检查占用程序。（{error}）') from error


@dataclass(frozen=True)
class Source:
    platform: str
    chat: str

    @property
    def key(self):
        return collector_key(self.platform, self.chat)


@dataclass(frozen=True)
class BackgroundSource:
    key: str
    platform: str
    chat: str


def selected_sources(settings):
    sources = []
    for platform, names in [('wechat', settings.wechat_chats),
                            ('qq', settings.qq_group_names + list(settings.qq_groups.values()))]:
        for chat in dict.fromkeys(names):
            if chat.strip():
                sources.append(Source(platform, chat))
    return sources


class _OwnedProcessJob:
    """Windows kills only attached children if this parent is forcibly closed."""
    def __init__(self):
        self.handle = None
        self.closed = False
        if os.name != 'nt':
            return
        import ctypes
        from ctypes import wintypes
        class BasicLimits(ctypes.Structure):
            _fields_ = [('per_process_time', ctypes.c_longlong), ('per_job_time', ctypes.c_longlong),
                ('flags', wintypes.DWORD), ('minimum_working_set', ctypes.c_size_t),
                ('maximum_working_set', ctypes.c_size_t), ('active_process_limit', wintypes.DWORD),
                ('affinity', ctypes.c_size_t), ('priority_class', wintypes.DWORD),
                ('scheduling_class', wintypes.DWORD)]
        class IOCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in
                ('read_ops', 'write_ops', 'other_ops', 'read_bytes', 'write_bytes', 'other_bytes')]
        class ExtendedLimits(ctypes.Structure):
            _fields_ = [('basic', BasicLimits), ('io', IOCounters),
                ('process_memory', ctypes.c_size_t), ('job_memory', ctypes.c_size_t),
                ('peak_process_memory', ctypes.c_size_t), ('peak_job_memory', ctypes.c_size_t)]
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.SetInformationJobObject.restype = wintypes.BOOL
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        self.kernel = kernel
        handle = kernel.CreateJobObjectW(None, None)
        if not handle:
            raise OSError(ctypes.get_last_error(), '无法建立受管子进程范围')
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            kernel.CloseHandle(handle)
            raise OSError(ctypes.get_last_error(), '无法设置子进程退出保护')
        self.handle = handle

    def attach(self, process):
        if self.closed:
            raise RuntimeError('子进程管理器已关闭')
        if not self.handle:
            return
        import ctypes
        handle = self.kernel.OpenProcess(0x0100 | 0x0001, False, process.pid)
        try:
            if not handle or not self.kernel.AssignProcessToJobObject(self.handle, handle):
                raise OSError(ctypes.get_last_error(), '无法保护读取子进程的退出')
        finally:
            if handle:
                self.kernel.CloseHandle(handle)

    def close(self):
        self.closed = True
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class CollectorSupervisor:
    def __init__(self, settings, data_dir, config_path=None, *, command_builder=None,
                 retry_initial=2, retry_max=30, shutdown_grace=3, heartbeat_timeout=60,
                 sources=None):
        self.sources = selected_sources(settings) if sources is None else sources
        self.data_dir = Path(data_dir).resolve()
        self.config_path = str(Path(config_path).resolve()) if config_path else None
        self.store = Store(self.data_dir / 'xunhub.sqlite3')
        self.command_builder = command_builder or self._command
        self.retry_initial, self.retry_max, self.shutdown_grace = retry_initial, retry_max, shutdown_grace
        if heartbeat_timeout <= 0:
            raise ValueError('采集心跳超时必须大于零')
        self.heartbeat_timeout = heartbeat_timeout
        self.stop_event = threading.Event()
        self._mutex = threading.Lock()
        self._children, self._stop_files, self._threads = {}, {}, []
        self._job = _OwnedProcessJob()
        self._started = False

    @property
    def children(self):
        with self._mutex:
            return dict(self._children)

    def _command(self, source, stop_file):
        command = [sys.executable, '-m', 'xunhub.window_reader', source.platform,
                   '--chat', source.chat, '--data-dir', str(self.data_dir), '--run',
                   '--stop-file', str(stop_file)]
        if self.config_path:
            command.extend(['--config', self.config_path])
        return command

    def start(self):
        if self._started:
            raise RuntimeError('采集管理器已启动')
        self._started = True
        control = self.data_dir / 'runtime-control'
        control.mkdir(parents=True, exist_ok=True)
        for source in self.sources:
            thread = threading.Thread(target=self._observe, args=(source, control), daemon=True,
                                      name='xunhub-' + source.key)
            self._threads.append(thread)
            thread.start()

    def _stop_owned(self, process, stop_file):
        cooperative = True
        try:
            stop_file.touch(exist_ok=True)
        except OSError:
            cooperative = False
        try:
            process.wait(timeout=self.shutdown_grace if cooperative else 0)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)

    def _write_state(self, source, state, detail):
        try:
            self.store.collector_state(source.key, state, detail)
            return True
        except (sqlite3.Error, OSError):
            print('无法保存采集状态；当前覆盖未知，将在退避后重新尝试。', file=sys.stderr)
            return False

    def _heartbeat_token(self, source):
        try:
            return next((row['updated_at'] for row in self.store.list_collectors()
                         if row['id'] == source.key), None)
        except (sqlite3.Error, OSError):
            # A failed read is no evidence that the child is still making progress.
            return None

    def _start_dependency(self, source, job):
        return None

    def _dependency_alive(self, dependency):
        return True

    def _stop_dependency(self, dependency):
        pass

    def _observe(self, source, control):
        delay = self.retry_initial
        while not self.stop_event.is_set():
            process = None
            dependency = None
            attempt_job = None
            interruption = '读取已中断'
            stop_file = control / (uuid.uuid4().hex + '.stop')
            started = time.monotonic()
            try:
                if not self._write_state(source, 'starting',
                    '正在启动选定读取器；此前中断覆盖未知'):
                    raise RuntimeError('尚未保存启动状态')
                heartbeat = self._heartbeat_token(source)
                last_progress = time.monotonic()
                attempt_job = _OwnedProcessJob()
                dependency = self._start_dependency(source, attempt_job)
                if not self._dependency_alive(dependency):
                    raise RuntimeError('后台依赖未启动')
                process = subprocess.Popen(self.command_builder(source, stop_file), cwd=ROOT,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                self._job.attach(process)
                # Descendants inherit both jobs. Closing just this attempt's job
                # also removes hung OCR/capture helpers without touching other sources.
                attempt_job.attach(process)
                with self._mutex:
                    self._children[source.key] = process
                    self._stop_files[source.key] = stop_file
                interval = min(0.5, self.heartbeat_timeout / 4)
                while process.poll() is None and not self.stop_event.wait(interval):
                    if not self._dependency_alive(dependency):
                        interruption = '后台隧道已中断'
                        break
                    current = self._heartbeat_token(source)
                    if current is not None and current != heartbeat:
                        heartbeat = current
                        last_progress = time.monotonic()
                    if time.monotonic() - last_progress >= self.heartbeat_timeout:
                        interruption = '采集心跳超时或无法核对，读取可能已挂起'
                        self._write_state(source, 'recovering',
                            interruption + '；正在回收该来源读取器及辅助进程，中断期间可能漏采')
                        break
                if process.poll() is None:
                    self._stop_owned(process, stop_file)
                elif not self.stop_event.is_set():
                    interruption = f'读取器已退出（代码{process.returncode}）'
            except Exception as error:
                interruption = '读取器或受管依赖启动失败（' + type(error).__name__ + '）'
                if process and process.poll() is None:
                    self._stop_owned(process, stop_file)
            finally:
                try:
                    self._stop_dependency(dependency)
                except (OSError, subprocess.TimeoutExpired):
                    pass  # The owning Job still reaps this attempt on Windows.
                finally:
                    if attempt_job:
                        attempt_job.close()
                with self._mutex:
                    self._children.pop(source.key, None)
                    self._stop_files.pop(source.key, None)
                try:
                    stop_file.unlink(missing_ok=True)
                except OSError:
                    pass
            if self.stop_event.is_set():
                break
            if time.monotonic() - started >= 60:
                delay = self.retry_initial
            self._write_state(source, 'recovering',
                f'{interruption}，将在{delay:g}秒后重试；中断期间及重新建立基线之前可能漏采')
            if self.stop_event.wait(delay):
                break
            delay = min(self.retry_max, delay * 2)
        self._write_state(source, 'stopped', '统一运行器已停止；停止期间覆盖未知')

    def stop(self):
        self.stop_event.set()
        with self._mutex:
            stop_files = list(self._stop_files.values())
        for stop_file in stop_files:
            try:
                stop_file.touch(exist_ok=True)
            except OSError:
                pass  # The owning worker still terminates its child within the bound.
        deadline = time.monotonic() + self.shutdown_grace + 3
        for thread in self._threads:
            thread.join(max(0, deadline - time.monotonic()))
        self._job.close()


class BackgroundSupervisor(CollectorSupervisor):
    """One QQ connection for its whitelist; one process for WeChat scopes."""
    def __init__(self, settings, data_dir, config_path=None, **kwargs):
        self.settings = settings
        sources = []
        if settings.qq_background.enabled:
            sources.append(BackgroundSource('qq_background', 'qq', 'QQ后台'))
        if settings.qq_database.enabled:
            sources.append(BackgroundSource('qq_database', 'qq', 'QQ本机接收'))
        if settings.wechat_database.enabled:
            sources.append(BackgroundSource('wechat_background', 'wechat', '微信数据库后台'))
        super().__init__(settings, data_dir, config_path, sources=sources, **kwargs)

    def _command(self, source, stop_file):
        common = ['--data-dir', str(self.data_dir), '--stop-file', str(stop_file)]
        if source.key == 'qq_database':
            command = [sys.executable, '-m', 'xunhub.qq_reader', *common]
            if self.config_path:
                command.extend(['--config', self.config_path])
            return command
        if source.platform == 'qq':
            backend = self.settings.qq_background
            command = [sys.executable, '-m', 'xunhub.qq_background', '--url', backend.url,
                       '--poll-seconds', str(backend.poll_seconds), *common]
            if self.config_path:
                command.extend(['--config', self.config_path])
            if backend.token_file:
                command.extend(['--token-file', backend.token_file])
            return command
        return [sys.executable, '-m', 'xunhub.wechat_reader',
                '--binding-file', self.settings.wechat_database.binding_file, *common]

    def _start_dependency(self, source, job):
        backend = self.settings.qq_background
        if source.key != 'qq_background' or not backend.ssh_destination:
            return None
        from .tunnel import OwnedSshTunnel
        tunnel = OwnedSshTunnel(backend.ssh_destination, backend.ssh_local_port, backend.ssh_remote_port)
        try:
            process = tunnel.start()
            self._job.attach(process)
            job.attach(process)
            return tunnel
        except Exception:
            tunnel.stop()
            raise

    def _dependency_alive(self, dependency):
        return dependency is None or dependency.process.poll() is None

    def _stop_dependency(self, dependency):
        if dependency is not None:
            dependency.stop()


def main(argv=None):
    # Preserve the stream encoding without letting translated diagnostics abort the runtime.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(errors='backslashreplace')

    parser = argparse.ArgumentParser(description='启动 XunHub 网页、桌面提醒和已配置后台')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--data-dir', default=str(ROOT / 'data'))
    parser.add_argument('--config', default=None)
    parser.add_argument('--no-browser', action='store_true', help='启动时不自动打开界面')
    parser.add_argument('--desktop-window', type=Path, help='从托盘打开的 XunHub 桌面程序路径')
    parser.add_argument('--desktop-log', type=Path, help='统一运行器当前会话的日志文件路径')
    parser.add_argument('--legacy-ui', action='store_true', help='仅实验：改用旧窗口/OCR读取')
    parser.add_argument('--duration', type=float, default=None, help='运行指定秒数后全部停止，用于有界验证')
    control = parser.add_mutually_exclusive_group()
    control.add_argument('--stop', action='store_true', help='请求停止此数据目录的统一运行器')
    control.add_argument('--setup-model-state', choices=('read', 'reset'), help=argparse.SUPPRESS)
    parser.add_argument('--stop-file', default=None, help='停止标记路径，默认为数据目录下的 runtime.stop')
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535 or (args.duration is not None and args.duration < 1):
        parser.error('端口范围为1到65535；有界运行至少1秒')
    done = threading.Event()
    resources = ExitStack()
    desktop_started = False
    reload_requested = False
    try:
        desktop_data_dir = Path(args.data_dir).absolute()
        data_dir = desktop_data_dir.resolve()
        if args.setup_model_state:
            database = data_dir / 'xunhub.sqlite3'
            settings_store = None
            if database.is_file():
                from .model_settings import ModelSettingsStore
                settings_store = ModelSettingsStore(Store(database))
            if args.setup_model_state == 'read':
                override = settings_store.load().get('model_enabled') if settings_store is not None else None
                print(json.dumps(override))
            elif settings_store is not None:
                settings_store.reset(['model_enabled'])
            return 0
        stop_file = Path(args.stop_file).resolve() if args.stop_file else data_dir / 'runtime.stop'
        reload_file = data_dir / 'runtime.reload'
        if args.stop:
            # A stop request opens no client, database, instance lock or port.
            stop_file.parent.mkdir(parents=True, exist_ok=True)
            stop_file.touch(exist_ok=True)
            print('已请求停止此数据目录的 XunHub。')
            return 0
        desktop_window = args.desktop_window.resolve() if args.desktop_window else None
        if desktop_window is not None and not desktop_window.is_file():
            parser.error('找不到指定的 XunHub 桌面程序')
        resources.enter_context(InstanceLock(data_dir / 'runtime.lock', args.port))
        # Only a new owner may discard a previous run's request. A second
        # launcher must never clear a request while the first is stopping.
        stop_file.unlink(missing_ok=True)
        reload_file.unlink(missing_ok=True)
        if args.desktop_log is not None:
            log = resources.enter_context(args.desktop_log.open('w', encoding='utf-8', buffering=1))
            resources.enter_context(redirect_stdout(log))
            resources.enter_context(redirect_stderr(log))

        import uvicorn
        from .app import create_app
        from .desktop_identity import signal_desktop_window_stop
        from .desktop_notify import DesktopNotifier, TrayAction
        from .desktop_startup import startup_action
        settings = Settings.load(args.config)
        bound = bind_loopback(args.port, retries=10 if desktop_window is not None else 0, retry_delay=0.5)
        resources.callback(bound.close)
        app = create_app(Path(args.data_dir), settings, desktop_host=desktop_window is not None)
        supervisor_type = CollectorSupervisor if args.legacy_ui else BackgroundSupervisor
        supervisor = supervisor_type(settings, args.data_dir, args.config)
        resources.callback(supervisor.stop)
        # A reset Windows transport can fail to detach from asyncio's
        # server. Bound HTTP draining so lifespan/readers still get cleanup.
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=args.port,
            access_log=False, timeout_graceful_shutdown=2))

        def open_desktop(mode):
            if done.is_set():
                return None
            command = [str(desktop_window), mode, '--port', str(args.port), '--project-dir', str(ROOT),
                       '--data-dir', str(desktop_data_dir)]
            if args.config is not None:
                command.extend(('--config', args.config))
            try:
                subprocess.Popen(command, cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            except OSError:
                return '无法打开 XunHub 桌面窗口，请检查桌面程序是否可用。'
            return None

        def open_interface():
            if done.is_set():
                return
            if desktop_window is None:
                webbrowser.open(f'http://127.0.0.1:{args.port}')
                return
            if error := open_desktop('--window-only'):
                print(error, file=sys.stderr)

        def exit_runtime():
            server.should_exit = True

        def desktop_tray_actions():
            if os.name == 'nt' and desktop_window is not None:
                yield startup_action(desktop_window, ROOT, desktop_data_dir, args.port, args.config)
            yield from app.state.desktop_digest_actions()

        notifier = DesktopNotifier(args.data_dir, on_activate=open_interface,
            on_exit=exit_runtime if desktop_window is not None else None,
            extra_tray_actions=desktop_tray_actions)
        resources.callback(notifier.stop)

        def stop_when_requested():
            nonlocal reload_requested
            while not done.wait(0.1):
                try:
                    reloading = reload_file.exists()
                    requested = stop_file.exists()
                except OSError:
                    print('无法核对停止请求，正在结束统一运行器。', file=sys.stderr)
                    reloading = False
                    requested = True
                if reloading:
                    # A desktop-initiated reload restarts the backend while the
                    # existing WebView window stays open.
                    reload_requested = True
                    try:
                        reload_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                    exit_runtime()
                    return
                if requested:
                    exit_runtime()
                    return
        stop_thread = threading.Thread(target=stop_when_requested, daemon=True,
                                       name='xunhub-runtime-stop')
        stop_thread.start()
        resources.callback(stop_thread.join, timeout=0.3)
        if args.duration:
            timer = threading.Timer(args.duration, exit_runtime)
            timer.daemon = True
            timer.start()
            resources.callback(timer.cancel)
        if not args.no_browser:
            def open_when_ready():
                while not done.wait(0.1):
                    if server.started:
                        open_interface()
                        return
            interface_thread = threading.Thread(target=open_when_ready, daemon=True,
                                                name='xunhub-runtime-open')
            interface_thread.start()
            resources.callback(interface_thread.join, timeout=0.3)
        supervisor.start()
        notifier.start()
        desktop_started = desktop_window is not None
        stop_hint = ('可通过系统托盘退出 XunHub。' if desktop_started else
                     '按 Ctrl+C、运行 stop.cmd 或关闭此窗口结束全部读取。')
        print(f'XunHub 已启动，正在管理 {len(supervisor.sources)} 个选定来源。{stop_hint}')
        server.run(sockets=[bound])
        return 0
    except (AlreadyRunning, PortInUse) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        # Validation and endpoint exceptions may embed private configuration.
        print('XunHub 启动或运行失败，请检查本地配置与存储。错误类型：' +
              type(error).__name__, file=sys.stderr)
        return 1
    finally:
        with resources:
            done.set()
            if desktop_started and server.started and not reload_requested:
                signal_desktop_window_stop(desktop_data_dir)


if __name__ == '__main__':
    raise SystemExit(main())
