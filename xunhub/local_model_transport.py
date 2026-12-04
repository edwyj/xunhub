"""Bounded loopback Chat Completions transport, independent of business schemas."""
import http.client
import ipaddress
import json
import math
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit


_MAX_RESPONSE_BYTES = 65536
_ERROR_CODES = frozenset(('invalid_input', 'invalid_model_output',
    'model_endpoint_invalid', 'model_timeout', 'model_unavailable',
    'model_http_error', 'model_invalid_json', 'model_response_too_large',
    'model_incomplete'))


class LocalModelTransportError(ValueError):
    def __init__(self, code, *, retryable=False, metadata=None, draft_content=None):
        self.code = code if type(code) is str and code in _ERROR_CODES else 'invalid_model_output'
        self.retryable = retryable is True
        self.metadata = dict(metadata or {})
        self.draft_content = draft_content
        super().__init__(self.code)


def _strict_json(value):
    def pairs(entries):
        result = {}
        for key, item in entries:
            if key in result:
                raise ValueError('duplicate')
            result[key] = item
        return result

    def nonfinite(_):
        raise ValueError('nonfinite')

    try:
        return json.loads(value, object_pairs_hook=pairs, parse_constant=nonfinite)
    except (ValueError, UnicodeError, RecursionError):
        raise LocalModelTransportError('model_invalid_json') from None


def _safe_model(value):
    return (isinstance(value, str) and 0 < len(value) <= 200 and value.strip()
            and all(32 <= ord(character) < 127 or ord(character) >= 160
                    and not 0xD800 <= ord(character) <= 0xDFFF for character in value))


class LocalModelTransport:
    def __init__(self, base_url, model, timeout_seconds=20):
        try:
            if (not isinstance(base_url, str) or len(base_url) > 2048 or
                    any(character.isspace() or ord(character) < 32 for character in base_url)
                    or '?' in base_url or '#' in base_url):
                raise ValueError()
            parsed = urlsplit(base_url)
            host = parsed.hostname
            if (parsed.scheme not in ('http', 'https') or not host or
                    parsed.username is not None or parsed.password is not None or
                    parsed.path not in ('', '/', '/v1', '/v1/') or '%' in host):
                raise ValueError()
            if host != 'localhost':
                address = ipaddress.ip_address(host)
                if not address.is_loopback:
                    raise ValueError()
            port = parsed.port if parsed.port is not None else (443 if parsed.scheme == 'https' else 80)
            if not 1 <= port <= 65535:
                raise ValueError()
        except (TypeError, ValueError):
            raise LocalModelTransportError('model_endpoint_invalid') from None
        if (not _safe_model(model) or type(timeout_seconds) not in (int, float)
                or not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 300):
            raise LocalModelTransportError('invalid_input')
        self._host, self._port, self._scheme = host, port, parsed.scheme
        self.model = model
        self.timeout_seconds = timeout_seconds

    def _addresses(self):
        if self._host == 'localhost':
            # Never involve a blocking/custom resolver for this reserved name.
            addresses = [
                (socket.AF_INET, socket.SOCK_STREAM, 0, '', ('127.0.0.1', self._port)),
                (socket.AF_INET6, socket.SOCK_STREAM, 0, '', ('::1', self._port, 0, 0)),
            ]
        else:
            address = ipaddress.ip_address(self._host)
            family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
            sockaddr = ((str(address), self._port, 0, 0) if address.version == 6
                        else (str(address), self._port))
            addresses = [(family, socket.SOCK_STREAM, 0, '', sockaddr)]
        if not addresses or any(not ipaddress.ip_address(item[4][0]).is_loopback
                                for item in addresses):
            raise LocalModelTransportError('model_endpoint_invalid')
        return addresses

    def request_json(self, payload):
        started = time.monotonic()
        deadline = started + self.timeout_seconds
        expired = threading.Event()
        connection = http.client.HTTPConnection(self._host, self._port,
                                                timeout=self.timeout_seconds)
        live_socket = [None]

        def abort():
            expired.set()
            current = live_socket[0]
            if current is not None:
                try:
                    current.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        timer = threading.Timer(self.timeout_seconds, abort)
        timer.daemon = True
        timer.start()
        response = None
        try:
            last_error = None
            for family, socktype, protocol, _, sockaddr in self._addresses():
                if expired.is_set() or time.monotonic() >= deadline:
                    raise LocalModelTransportError('model_timeout', retryable=True)
                current = socket.socket(family, socktype, protocol)
                live_socket[0] = current
                try:
                    current.settimeout(max(.001, deadline - time.monotonic()))
                    current.connect(sockaddr)
                    if not ipaddress.ip_address(current.getpeername()[0]).is_loopback:
                        raise LocalModelTransportError('model_endpoint_invalid')
                    if self._scheme == 'https':
                        current = ssl.create_default_context().wrap_socket(
                            current, server_hostname=self._host)
                        live_socket[0] = current
                    connection.sock = current
                    break
                except LocalModelTransportError:
                    current.close()
                    raise
                except OSError as error:
                    current.close()
                    last_error = error
            else:
                if last_error:
                    raise last_error
                raise LocalModelTransportError('model_unavailable', retryable=True)
            if expired.is_set():
                raise LocalModelTransportError('model_timeout', retryable=True)
            request = dict(payload, model=self.model)
            connection.request('POST', '/v1/chat/completions',
                body=json.dumps(request, ensure_ascii=False).encode('utf-8'),
                headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                         'Accept-Encoding': 'identity'})
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                raise LocalModelTransportError('model_http_error',
                    retryable=response.status >= 500 or response.status in (408, 429),
                    metadata=dict(http_status=response.status))
            content_length = response.getheader('Content-Length')
            if content_length is not None:
                try:
                    length = int(content_length)
                except ValueError:
                    raise LocalModelTransportError('model_invalid_json') from None
                if length > _MAX_RESPONSE_BYTES:
                    raise LocalModelTransportError('model_response_too_large')
                if length < 0:
                    raise LocalModelTransportError('model_invalid_json')
            body = bytearray()
            while True:
                if expired.is_set() or time.monotonic() >= deadline:
                    raise LocalModelTransportError('model_timeout', retryable=True)
                chunk = response.read1(min(8192, _MAX_RESPONSE_BYTES + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > _MAX_RESPONSE_BYTES:
                    raise LocalModelTransportError('model_response_too_large')
            if expired.is_set():
                raise LocalModelTransportError('model_timeout', retryable=True)
            outer = _strict_json(bytes(body))
            if not isinstance(outer, dict):
                raise LocalModelTransportError('invalid_model_output')
            choices = outer.get('choices')
            if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                raise LocalModelTransportError('invalid_model_output')
            choice = choices[0]
            message = choice.get('message')
            content = message.get('content') if isinstance(message, dict) else None
            usage = outer.get('usage')
            usage = ({key: value for key, value in usage.items()
                      if key in ('prompt_tokens', 'completion_tokens', 'total_tokens')
                      and type(value) is int and 0 <= value <= 2147483647}
                     if isinstance(usage, dict) else {})
            actual_model = outer.get('model')
            metadata = dict(provider='local', model=(actual_model if _safe_model(actual_model)
                else None), requested_model=self.model, model_called=True, usage=usage,
                latency_seconds=round(time.monotonic() - started, 6))
            finish = choice.get('finish_reason')
            if finish != 'stop':
                limit = request.get('max_tokens')
                raise LocalModelTransportError('model_incomplete',
                    metadata=dict(metadata,
                        finish_reason=finish if type(finish) is str and len(finish) <= 200 else None,
                        request_max_tokens=limit if type(limit) is int and 0 <= limit <= 2147483647 else None,
                        response_limit_bytes=_MAX_RESPONSE_BYTES),
                    draft_content=content if isinstance(content, str) else None)
            if not isinstance(content, str) or not content.strip():
                raise LocalModelTransportError('invalid_model_output')
            parsed = _strict_json(content)
            if not isinstance(parsed, dict):
                raise LocalModelTransportError('invalid_model_output')
            return parsed, metadata
        except LocalModelTransportError:
            raise
        except (socket.timeout, TimeoutError):
            raise LocalModelTransportError('model_timeout', retryable=True) from None
        except (OSError, http.client.HTTPException):
            code = 'model_timeout' if expired.is_set() else 'model_unavailable'
            raise LocalModelTransportError(code, retryable=True) from None
        finally:
            timer.cancel()
            if response is not None:
                response.close()
            connection.close()
            if live_socket[0] is not None:
                live_socket[0].close()
