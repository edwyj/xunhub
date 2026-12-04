"""Display names from an already decoded WeChat contact database."""

import re
import sqlite3

from .protobuf_wire import WireError, read_field


SENDER_NAME_RANKS = {'contact_nickname': 1, 'contact_remark': 2, 'group_nickname': 3}
_ROOM_BUFFER_LIMIT = 2 * 1024 * 1024


def _name(value):
    if not isinstance(value, str) or re.search(r'[\x00-\x1f\x7f]', value):
        return ''
    label = value.strip()
    return label if len(label) <= 200 else ''


def _strings(data, wanted):
    offset = 0
    while offset < len(data):
        number, wire, value, offset = read_field(data, offset)
        if wire == 2 and number in wanted:
            yield number, value


def _group_names(data, actors):
    # WeChat 4.x chat_room.ext_buffer: repeated field 1 is a room member.
    # Member fields 1 and 2 are the username and optional room display name.
    # https://github.com/Jiacheng6/wechatauto-bot/blob/main/docs/TROUBLESHOOTING.md
    names, ambiguous = {}, set()
    if not isinstance(data, bytes) or len(data) > _ROOM_BUFFER_LIMIT:
        return names
    try:
        for _, member in _strings(data, {1}):
            fields = {}
            for field, value in _strings(member, {1, 2}):
                if field in fields:
                    fields = {}
                    break
                fields[field] = value
            try:
                username = fields.get(1, b'').decode('ascii')
                if username not in actors:
                    continue
                name = _name(fields.get(2, b'').decode('utf-8'))
            except UnicodeError:
                continue
            if name and username in names and name != names[username]:
                ambiguous.add(username)
            elif name:
                names[username] = name
    except WireError:
        return {}
    return {username: name for username, name in names.items() if username not in ambiguous}


def contact_labels(connection, lookups):
    """Read labels just for the requested (room or None, username) keys."""
    labels, rooms = {}, {}
    contacts = set()
    for room, username in lookups:
        if room is None:
            contacts.add(username)
        else:
            rooms.setdefault(room, set()).add(username)

    for table in ('contact', 'stranger'):
        if not contacts:
            break
        columns = {column[1] for column in connection.execute(f'PRAGMA table_info("{table}")')}
        if 'username' not in columns or not {'nick_name', 'remark'}.intersection(columns):
            continue
        remark = 'remark' if 'remark' in columns else 'NULL'
        nickname = 'nick_name' if 'nick_name' in columns else 'NULL'
        usernames = sorted(contacts)
        for start in range(0, len(usernames), 500):
            batch = usernames[start:start + 500]
            placeholders = ','.join('?' for _ in batch)
            for username, alias, nick in connection.execute(
                    f'SELECT username,{remark},{nickname} FROM "{table}" WHERE username IN ({placeholders})', batch):
                if name := _name(alias):
                    labels[None, username] = name, 'contact_remark'
                elif name := _name(nick):
                    labels[None, username] = name, 'contact_nickname'
        contacts.difference_update(username for room, username in labels)

    if rooms:
        columns = {column[1] for column in connection.execute('PRAGMA table_info("chat_room")')}
        if {'username', 'ext_buffer'} <= columns:
            for room, actors in rooms.items():
                try:
                    rows = connection.execute(
                        'SELECT ext_buffer FROM chat_room WHERE username=? AND length(ext_buffer)<=? LIMIT 2',
                        (room, _ROOM_BUFFER_LIMIT)).fetchall()
                except sqlite3.Error:
                    continue
                if len(rows) == 1:
                    names = _group_names(rows[0][0], actors)
                    labels.update({(room, actor): (name, 'group_nickname') for actor, name in names.items()})
    return labels
