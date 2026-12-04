"""Extract conservative observations from an already selected QQ message root.

QQNT exposes rendered groups rather than platform message records. Runtime IDs
remain local UI cursors. This parser does not infer senders or original times,
download media, or claim to reconstruct history outside the loaded UI tree.
"""


def _classes(node):
    return set(node.class_name().split())


def _walk(node):
    yield node
    for child in node.children():
        yield from _walk(child)


def _content_roots(node):
    if 'msg-content-container' in _classes(node):
        yield node
        return
    for child in node.children():
        yield from _content_roots(child)


def _body_texts(node):
    if 'message__timestamp' in _classes(node):
        return
    if node.element_info.control_type == 'Text':
        value = node.window_text()
        if value.strip():
            yield value
    for child in node.children():
        yield from _body_texts(child)


def extract_qq_rows(message_root):
    """Return ``(rows, media_ids)`` without reading beyond the supplied root.

    Rows are ``(str(runtime_id_tuple), body_text)``. An explicitly identified
    picture/file/video survives even when its body has no accessible Text. QQ
    emoji classes do not count as unread attachments. Quoted content is kept
    as evidence; callers must still treat it as partial, potentially old text.
    """
    rows, media = [], set()
    for item in message_root.children(control_type='Group'):
        if any('gray-tip-message' in _classes(node) for node in _walk(item)):
            continue
        scopes = list(_content_roots(item)) or [item]
        text = '\n'.join(value for scope in scopes for value in _body_texts(scope))
        has_media = any(
            _classes(node) & {'pic-element', 'file-element', 'video-element'}
            for scope in scopes for node in _walk(scope)
        )
        if not text and not has_media:
            continue
        identity = str(tuple(item.element_info.runtime_id))
        rows.append((identity, text))
        if has_media:
            media.add(identity)
    return rows, media
