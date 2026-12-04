import os
import socket
import subprocess
import unittest
from unittest.mock import Mock


class OwnedTunnelTests(unittest.TestCase):
    def tunnel_type(self):
        import xunhub
        from importlib.util import find_spec
        self.assertIsNotNone(find_spec('xunhub.tunnel'), 'runtime has no owned SSH tunnel')
        from xunhub.tunnel import OwnedSshTunnel
        return OwnedSshTunnel

    def test_busy_external_port_is_not_taken_over_and_starts_no_process(self):
        tunnel_type = self.tunnel_type()
        factory = Mock()
        with socket.socket() as external:
            external.bind(('127.0.0.1', 0))
            external.listen()
            tunnel = tunnel_type('fictional@host', external.getsockname()[1], 3101,
                                 process_factory=factory)
            with self.assertRaises(OSError):
                tunnel.start()
            with socket.create_connection(external.getsockname(), timeout=1):
                pass
        factory.assert_not_called()

    def test_only_fixed_loopback_ssh_arguments_are_executed_without_shell(self):
        tunnel_type = self.tunnel_type()
        process = Mock()
        process.poll.return_value = None
        factory = Mock(return_value=process)
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1', 0))
            port = reserve.getsockname()[1]
        tunnel = tunnel_type('fictional@host', port, 3101, process_factory=factory)
        try:
            self.assertIs(tunnel.start(), process)
            args, kwargs = factory.call_args
            self.assertEqual(args[0][-3:], ['-L', f'127.0.0.1:{port}:127.0.0.1:3101', 'fictional@host'])
            self.assertIn('BatchMode=yes', args[0])
            self.assertIn('ExitOnForwardFailure=yes', args[0])
            self.assertNotIn('shell', kwargs)
            self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
            self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
            if os.name == 'nt':
                self.assertEqual(kwargs['creationflags'], subprocess.CREATE_NO_WINDOW)
        finally:
            tunnel.stop()
        process.terminate.assert_called_once()
        process.wait.assert_called_once()
        tunnel.stop()
        process.terminate.assert_called_once()

    def test_rejects_option_or_shell_like_destination_before_start(self):
        tunnel_type = self.tunnel_type()
        for value in ['', '-oProxyCommand=evil', '-x@host', 'host name', 'u@host;evil', 'host\nother', 'user@']:
            with self.subTest(destination=value):
                with self.assertRaises(ValueError):
                    tunnel_type(value, 3101, 3101)
        for port in [0, -1, 65536, True]:
            with self.subTest(port=port):
                with self.assertRaises(ValueError):
                    tunnel_type('host', port, 3101)


if __name__ == '__main__':
    unittest.main()
