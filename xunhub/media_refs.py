"""Resolve a MediaRef to exactly one local file inside a bound account directory.

Resolution never guesses: a missing index name, an ambiguous match, a symlink
or a path escaping the account directory all resolve to a non-ready status.
Only QQ images are located by content md5; WeChat images use the file name the
collector obtained from the hardlink index.
"""
from dataclasses import dataclass
from pathlib import Path

_ORIGINAL_LIMIT = 20 * 1024 * 1024
_THUMB_LIMIT = 512 * 1024
QQ_EXTENSIONS = ('jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp')


@dataclass(frozen=True)
class MediaLookup:
    status: str
    path: Path | None = None
    size: int | None = None
    tier: str | None = None


def _safe_file(path, root, limit):
    try:
        if path.is_symlink() or not path.is_file():
            return None
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root.resolve()):
            return None
        size = resolved.stat().st_size
    except (OSError, RuntimeError):
        return None
    if size <= 0:
        return None
    if size > limit:
        return 'too_large'
    return resolved, size


def _resolve_qq(media, account_dir):
    if not account_dir:
        return MediaLookup('missing')
    root = Path(account_dir)
    pic = root / 'nt_qq' / 'nt_data' / 'Pic'
    if not pic.is_dir():
        return MediaLookup('missing')
    originals = []
    for path in pic.glob(f'*/Ori/{media.md5}.*'):
        if path.suffix.lower().lstrip('.') in QQ_EXTENSIONS:
            found = _safe_file(path, root, _ORIGINAL_LIMIT)
            if found == 'too_large':
                return MediaLookup('too_large')
            if found:
                originals.append(found)
    unique = {(str(real), size) for real, size in originals}
    if len(unique) > 1:
        return MediaLookup('ambiguous')
    if unique:
        real, size = unique.pop()
        return MediaLookup('ready', Path(real), size, 'original')
    for suffix in ('_720.jpg', '_0.jpg'):
        for path in pic.glob(f'*/Thumb/{media.md5}{suffix}'):
            found = _safe_file(path, root, _THUMB_LIMIT)
            if found == 'too_large':
                return MediaLookup('too_large')
            if found:
                return MediaLookup('thumb_only', found[0], found[1], 'thumb')
    return MediaLookup('missing')


def _resolve_wechat(media, account_dir):
    if not account_dir or not media.file_name:
        return MediaLookup('missing')
    root = Path(account_dir)
    attach = root / 'msg' / 'attach'
    if not attach.is_dir():
        return MediaLookup('missing')
    base = attach / media.container if media.container else None
    name = media.file_name
    limit = _THUMB_LIMIT if name.endswith('_t.dat') else _ORIGINAL_LIMIT
    matches = []
    if base is None or not base.is_dir():
        return MediaLookup('missing')
    for path in list(base.glob(f'*/Img/{name}')) + list(base.glob(f'*/{name}')):
        found = _safe_file(path, root, limit)
        if found == 'too_large':
            return MediaLookup('too_large')
        if found:
            matches.append(found)
    unique = {(str(real), size) for real, size in matches}
    if len(unique) > 1:
        return MediaLookup('ambiguous')
    if not unique:
        return MediaLookup('missing')
    real, size = unique.pop()
    if name.endswith('_h.dat'):
        return MediaLookup('ready', Path(real), size, 'original')
    if name.endswith('_t.dat'):
        return MediaLookup('thumb_only', Path(real), size, 'thumb')
    return MediaLookup('preview_only', Path(real), size, 'mid')


def resolve_media(media, *, qq_account_dir=None, wechat_account_dir=None):
    if not isinstance(media, type(None)) and getattr(media, 'kind', None) != 'image':
        return MediaLookup('unsupported')
    if media is None:
        return MediaLookup('missing')
    if media.platform == 'qq':
        return _resolve_qq(media, qq_account_dir)
    if media.platform == 'wechat':
        return _resolve_wechat(media, wechat_account_dir)
    return MediaLookup('unsupported')
