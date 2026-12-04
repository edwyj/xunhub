"""Helper CLI: resolve WeChat image keys and decrypt one local image.

The web server never opens the client process; it runs this module as a
short-lived child so key scanning and decryption stay outside the always-on
process. Keys are never printed, written or returned beyond this process.
"""
import argparse
import json
import os
import sys
from pathlib import Path

from .media_key import ImageKeySource, KeyScanError, derive_xor_key
from .wechat_dat import DatError, container_kind, decrypt_wechat_dat
from .wechat_hardlink import read_image_bindings


def default_out_root():
    base = Path(os.environ.get('LOCALAPPDATA') or Path.home())
    return base / 'XunHub' / 'media-tmp'


def run_decrypt(account_dir, dat_path, out_path, *, out_root=None, keys=None, key_resolver=None):
    """Decrypt one container into ``out_path``; returns a safe status dict."""
    account = Path(account_dir).expanduser().resolve()
    dat = Path(dat_path).expanduser().resolve()
    out = Path(out_path).expanduser().resolve()
    root = (Path(out_root) if out_root is not None else default_out_root()).resolve()
    if not dat.is_relative_to(account) or not out.is_relative_to(root):
        return {'status': 'invalid_path'}
    try:
        data = dat.read_bytes()
    except OSError:
        return {'status': 'missing'}
    kind = container_kind(data)
    if kind is None:
        return {'status': 'unsupported'}
    if kind == 'v2':
        if keys is None:
            resolver = key_resolver or (lambda probe: ImageKeySource(account).resolve(probe))
            try:
                keys = resolver(data[15:31])
            except KeyScanError:
                return {'status': 'key_unavailable'}
            if keys is None:
                return {'status': 'key_unavailable'}
        aes_key, xor_key = keys
    else:
        aes_key, xor_key = None, derive_xor_key(account)
    try:
        plain = decrypt_wechat_dat(data, aes_key=aes_key, xor_key=xor_key)
    except DatError as error:
        return {'status': error.code}
    try:
        root.mkdir(parents=True, exist_ok=True)
        out.write_bytes(plain)
    except OSError:
        return {'status': 'write_failed'}
    return {'status': 'ok', 'bytes': len(plain)}


def serve(account_dir, *, instream=None, outstream=None, key_source=None, out_root=None,
          names_loader=None):
    """JSON-line loop; the injected key source (if any) caches the key in-process."""
    instream = instream if instream is not None else sys.stdin
    outstream = outstream if outstream is not None else sys.stdout
    account = Path(account_dir).expanduser().resolve()
    source = key_source if key_source is not None else ImageKeySource(account)
    root = Path(out_root) if out_root is not None else default_out_root()
    for line in instream:
        try:
            request = json.loads(line)
        except (TypeError, ValueError):
            request = None
        if request is None or not isinstance(request, dict):
            result = {'status': 'invalid_request'}
        elif request.get('action') == 'names':
            wanted = request.get('md5s')
            loader = names_loader or (lambda account, md5s: read_image_bindings(account, md5s))
            try:
                bindings = loader(account, wanted if isinstance(wanted, list) else None)
            except Exception:
                bindings = None
            if not isinstance(bindings, dict):
                result = {'status': 'names_unavailable'}
            else:
                if isinstance(wanted, list):
                    keep = {value.lower() for value in wanted if isinstance(value, str)}
                    bindings = {key: value for key, value in bindings.items() if key in keep}
                if len(bindings) > 512:
                    bindings = dict(list(bindings.items())[:512])
                result = {'status': 'ok', 'bindings': bindings}
        else:
            try:
                dat = request['dat']
                out = request['out']
                if not isinstance(dat, str) or not isinstance(out, str):
                    raise ValueError
            except (TypeError, ValueError, KeyError):
                result = {'status': 'invalid_request'}
                dat = out = None
            if dat is None:
                pass
            else:
                resolver = (lambda probe: source.resolve(probe, force=True)) if request.get('force')                     else source.resolve
                result = run_decrypt(account, dat, out, out_root=root, keys=None,
                                     key_resolver=resolver)
        outstream.write(json.dumps(result, ensure_ascii=False) + '\n')
        outstream.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(prog='xunhub.wechat_media')
    commands = parser.add_subparsers(dest='command', required=True)
    decrypt = commands.add_parser('decrypt')
    decrypt.add_argument('--account-dir', required=True)
    decrypt.add_argument('--dat', required=True)
    decrypt.add_argument('--out', required=True)
    server = commands.add_parser('serve')
    server.add_argument('--account-dir', required=True)
    args = parser.parse_args(argv)
    if args.command == 'serve':
        serve(args.account_dir)
        return 0
    result = run_decrypt(args.account_dir, args.dat, args.out)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get('status') == 'ok' else 1


if __name__ == '__main__':
    sys.exit(main())
