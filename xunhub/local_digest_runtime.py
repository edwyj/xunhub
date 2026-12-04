"""Own one CPU-only llama.cpp child, loading it only while digest work exists.

The request lock serializes generation; a separate lifecycle lock lets close()
terminate the owned child even while a request is waiting on the provider.
"""
import http.client
import math
import os
from pathlib import Path
import socket
import subprocess
from threading import Event, Lock, RLock, Timer
import time

import psutil

from .local_model_transport import LocalModelTransport, LocalModelTransportError


class ManagedDigestTransport:
    def __init__(self, server_file, model_file, model, *, threads=2, idle_seconds=30,
                 startup_seconds=45, timeout_seconds=35, log_path=None):
        try:
            if (type(threads) is not int or not 1 <= threads <= 16
                    or any(type(value) not in (int, float) or not math.isfinite(value)
                           or not 0 < value <= limit for value, limit in (
                               (idle_seconds, 86400), (startup_seconds, 300), (timeout_seconds, 300)))
                    or any(not isinstance(value, (str, os.PathLike)) or not str(value).strip()
                           for value in (server_file, model_file))):
                raise ValueError()
            self.server_file = Path(server_file).expanduser().absolute()
            self.model_file = Path(model_file).expanduser().absolute()
            self.log_path = Path(log_path).expanduser().absolute() if log_path is not None else None
            # Constructor validation performs neither file existence checks nor I/O.
            LocalModelTransport('http://127.0.0.1', model, timeout_seconds)
        except (TypeError, ValueError, OSError):
            raise LocalModelTransportError('invalid_input') from None
        self.model, self.threads = model, threads
        self.idle_seconds, self.startup_seconds = idle_seconds, startup_seconds
        self.timeout_seconds = timeout_seconds
        self._requests = Lock()
        self._lifecycle = RLock()
        self._closed = Event()
        self._process = self._job = self._transport = self._port = None
        self._idle_timer = None
        self._idle_generation = 0

    def reconfigure(self, *, threads=None, idle_seconds=None):
        """Apply new limits now: terminate the owned child; next request reloads."""
        with self._lifecycle:
            if self._closed.is_set():
                raise LocalModelTransportError('model_unavailable')
            if threads is not None and (type(threads) is not int or not 1 <= threads <= 16):
                raise LocalModelTransportError('invalid_input')
            if idle_seconds is not None and (type(idle_seconds) not in (int, float)
                                             or not 5 <= idle_seconds <= 120):
                raise LocalModelTransportError('invalid_input')
            self._shutdown()
            if threads is not None:
                self.threads = threads
            if idle_seconds is not None:
                self.idle_seconds = idle_seconds

    def discard_dead_child(self):
        """Release a child that has already exited (e.g. after sleep/resume)."""
        with self._lifecycle:
            if self._process is not None and self._process.poll() is not None:
                self._shutdown()

    def _cancel_idle(self):
        self._idle_generation += 1
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _shutdown(self):
        """Lifecycle lock required. Never lose an unconfirmed child handle."""
        self._cancel_idle()
        process, job = self._process, self._job
        self._transport = None
        try:
            if process is not None and process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                    except OSError:
                        pass
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        pass
        finally:
            # On Windows this also reaps descendants, including abrupt-parent
            # shutdown. The job contains only this explicitly created child.
            if job is not None:
                job.close()
        if process is not None:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._closed.set()
                raise LocalModelTransportError('model_unavailable',
                    metadata={'cleanup_unknown': True}) from None
        self._process = self._job = self._port = None

    def close(self):
        """Permanently reject new work and interrupt the current owned provider."""
        self._closed.set()
        with self._lifecycle:
            self._shutdown()

    def _listener_owned(self, process, port):
        if self._closed.is_set() or process.poll() is not None:
            return False
        try:
            connections = psutil.Process(process.pid).net_connections(kind='tcp')
            owned = any(connection.status == psutil.CONN_LISTEN
                        and connection.laddr.ip == '127.0.0.1'
                        and connection.laddr.port == port for connection in connections)
        except (psutil.Error, OSError):
            raise LocalModelTransportError('model_unavailable', retryable=True) from None
        return owned and process.poll() is None and not self._closed.is_set()

    def _spawn(self):
        """Lifecycle lock required; file checks deliberately happen on demand."""
        if not self.server_file.is_file() or not self.model_file.is_file():
            raise LocalModelTransportError('model_unavailable', retryable=True)
        # The mapped weights are only part of the live working set. Keep
        # additional room for context and inference buffers before loading.
        if psutil.virtual_memory().available < self.model_file.stat().st_size + 768 * 1024 ** 2:
            raise LocalModelTransportError('model_unavailable', retryable=True,
                                           metadata={'resource_pressure': True})
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reserved:
            if os.name == 'nt':
                reserved.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            reserved.bind(('127.0.0.1', 0))
            port = reserved.getsockname()[1]
        command = [str(self.server_file), '--model', str(self.model_file), '--alias', self.model,
            '--host', '127.0.0.1', '--port', str(port), '--threads', str(self.threads),
            '--threads-batch', str(self.threads), '--gpu-layers', '0', '--parallel', '1',
            '--ctx-size', '2048', '--reasoning', 'off', '--no-mmproj', '--offline',
            '--no-webui', '--no-cache-prompt', '--cache-ram', '0', '--fit', 'off']
        environment = {key: value for key, value in os.environ.items()
                       if not key.upper().startswith('LLAMA_')}
        environment.update(CUDA_VISIBLE_DEVICES='-1', HIP_VISIBLE_DEVICES='-1',
                           ROCR_VISIBLE_DEVICES='-1', HF_HUB_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1')
        flags = (subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
                 if os.name == 'nt' else 0)
        # Reuse the runtime's kill-on-parent-exit Windows Job implementation.
        from .runtime import _OwnedProcessJob
        self._job = _OwnedProcessJob()
        log = None
        try:
            if self.log_path is not None:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                log = self.log_path.open('ab')
            self._process = subprocess.Popen(command, cwd=self.server_file.parent,
                stdin=subprocess.DEVNULL, stdout=log if log is not None else subprocess.DEVNULL,
                stderr=subprocess.STDOUT, env=environment, creationflags=flags)
            self._job.attach(self._process)
            self._port = port
            self._transport = LocalModelTransport(f'http://127.0.0.1:{port}', self.model,
                                                  self.timeout_seconds)
        finally:
            if log is not None:
                log.close()

    def _wait_ready(self, process, port):
        deadline = time.monotonic() + self.startup_seconds
        while not self._closed.is_set():
            if process.poll() is not None:
                raise LocalModelTransportError('model_unavailable', retryable=True)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LocalModelTransportError('model_timeout', retryable=True,
                                              metadata={'phase': 'startup'})
            # Port selection and binding are separate OS operations. Never
            # trust a successful health response without the child's listener.
            if self._listener_owned(process, port):
                connection = http.client.HTTPConnection('127.0.0.1', port, timeout=min(1, remaining))
                try:
                    connection.request('GET', '/health')
                    with connection.getresponse() as response:
                        if response.status == 200 and self._listener_owned(process, port):
                            return
                except (OSError, http.client.HTTPException):
                    pass
                finally:
                    connection.close()
            self._closed.wait(min(.2, max(0, deadline - time.monotonic())))
        raise LocalModelTransportError('model_unavailable')

    def _release_idle(self, generation):
        with self._lifecycle:
            if generation != self._idle_generation or self._closed.is_set():
                return
            try:
                self._shutdown()
            except Exception:
                # Keep the unconfirmed child handle for a later close(), and
                # refuse further starts instead of risking another process.
                self._closed.set()

    def request_json(self, payload):
        """Return the shared transport's (JSON object, metadata) pair."""
        if type(payload) is not dict:
            raise LocalModelTransportError('invalid_input')
        with self._requests:
            process = None
            try:
                with self._lifecycle:
                    if self._closed.is_set():
                        raise LocalModelTransportError('model_unavailable')
                    self._cancel_idle()
                    if self._process is not None and self._process.poll() is not None:
                        self._shutdown()
                    started = self._process is None
                    if started:
                        self._spawn()
                    process, port, transport = self._process, self._port, self._transport
                if started:
                    self._wait_ready(process, port)
                if not self._listener_owned(process, port):
                    raise LocalModelTransportError('model_unavailable', retryable=True)
                result = transport.request_json(payload)
                with self._lifecycle:
                    if self._closed.is_set() or self._process is not process:
                        raise LocalModelTransportError('model_unavailable')
                    self._idle_generation += 1
                    self._idle_timer = Timer(self.idle_seconds, self._release_idle,
                                             args=(self._idle_generation,))
                    self._idle_timer.daemon = True
                    self._idle_timer.start()
                return result
            except BaseException as error:
                with self._lifecycle:
                    # Also clean partial starts where spawn() never returned.
                    if self._process is process or process is None:
                        self._shutdown()
                if isinstance(error, LocalModelTransportError):
                    raise
                if isinstance(error, (OSError, ValueError, psutil.Error)):
                    raise LocalModelTransportError('model_unavailable', retryable=True) from None
                raise
