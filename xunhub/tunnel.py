"""Own a fixed loopback SSH forward; never adopt or terminate another listener."""
import os
import re
import socket
import subprocess


class OwnedSshTunnel:
    def __init__(self, destination, local_port, remote_port, *, process_factory=None):
        if (not isinstance(destination, str)
                or destination.startswith('-')
                or not re.fullmatch(r'(?:[A-Za-z0-9_.-]+@)?[A-Za-z0-9][A-Za-z0-9_.-]*', destination)):
            raise ValueError('SSH目标须为明确的主机或user@host')
        if any(isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535
               for port in (local_port, remote_port)):
            raise ValueError('SSH转发端口无效')
        self.destination, self.local_port, self.remote_port = destination, local_port, remote_port
        self.process_factory = process_factory or subprocess.Popen
        self.process = None

    def start(self):
        if self.process is not None:
            raise RuntimeError('隧道已启动')
        # ExitOnForwardFailure also protects the gap after this preflight check.
        # An existing external tunnel must be configured without SSH ownership.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if os.name == 'nt':
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(('127.0.0.1', self.local_port))
        command = ['ssh.exe' if os.name == 'nt' else 'ssh', '-N', '-o', 'BatchMode=yes',
                   '-o', 'ExitOnForwardFailure=yes', '-o', 'ConnectTimeout=8',
                   '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3',
                   '-L', f'127.0.0.1:{self.local_port}:127.0.0.1:{self.remote_port}', self.destination]
        self.process = self.process_factory(command, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        return self.process

    def stop(self):
        process, self.process = self.process, None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=1)
