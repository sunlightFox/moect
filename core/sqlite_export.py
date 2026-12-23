"""Write a filtered, plaintext SQLite archive readable by Chatlog Web."""

import hashlib
import json
import re
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path
from xml.sax.saxutils import escape

from .export_options import is_system_message
from .archive_packaging import archive_files
from .streaming import json_line


SCHEMA = """
    CREATE TABLE contact(username TEXT PRIMARY KEY, nick_name TEXT);
    CREATE TABLE SessionTable(username TEXT PRIMARY KEY, session_title TEXT, last_timestamp INTEGER);
    CREATE TABLE Name2Id(user_name TEXT NOT NULL UNIQUE);
    CREATE TABLE SendInfo(chat_name_id INTEGER NOT NULL, msg_local_id INTEGER NOT NULL,
                          PRIMARY KEY(chat_name_id, msg_local_id));
"""
MESSAGE_COLUMNS = """local_id INTEGER PRIMARY KEY, server_id TEXT, sort_seq INTEGER,
                     real_sender_id INTEGER, create_time INTEGER, local_type INTEGER, message_content TEXT,
                     full_message_content TEXT"""
MEDIA_TYPES = {'image': (3, 'image'), 'emoji': (3, 'image'), 'voice': (34, 'audio'),
               'video': (43, 'video'), 'file': (49, 'file')}
ARCHIVE_NAME = 'chatlog.db'
LINK_INDEX = '.sqlite-media-links.jsonl'
CHATLOG_TEXT_BYTES = 1024**2
CHATLOG_MEDIA_FILE_BYTES = 128 * 1024**2
CHATLOG_MEDIA_BATCH_BYTES = 512 * 1024**2
CHATLOG_MEDIA_BATCH_FILES = 200


def message_table(username):
    return 'Msg_' + hashlib.md5(username.encode('utf-8'), usedforsecurity=False).hexdigest()


def message_body(message, readable_text):
    kind = message.get('kind')
    if is_system_message(message):
        return 10000, escape(message.get('text') or '')
    if kind in MEDIA_TYPES:
        message_type, resource_kind = MEDIA_TYPES[kind]
        candidates = [resource for resource in message.get('resources', ())
                      if resource.get('kind') == resource_kind and resource.get('status') == 'available']
        resource = next((item for item in candidates if item.get('role') == 'main'), candidates[0] if candidates else None)
        if kind == 'emoji' and not resource:
            return 1, readable_text(message)
        extra = message.get('extra') or {}
        fields = []
        if kind == 'file':
            name = extra.get('filename') or (resource or {}).get('name') or '文件'
            size = extra.get('filesize') or (resource or {}).get('size')
            fields.extend(('<type>6</type>', f'<title>{escape(name)}</title>'))
            if size is not None:
                fields.append(f'<totallen>{escape(str(size))}</totallen>')
        elif kind == 'voice' and extra.get('voice_length'):
            fields.append(f'<voicelength>{escape(str(extra["voice_length"]))}</voicelength>')
        if resource:
            fields.append(f'<md5>{Path(resource["path"]).stem}</md5>')
        if notice := message.get('resource_notice'):
            fields.append(f'<des>{escape(notice)}</des>')
        return message_type, '<msg><appmsg>' + ''.join(fields) + '</appmsg></msg>'
    return 1, readable_text(message)


def embedded_links(message, body, readable_text):
    # Mark only generated paths, preserving character offsets even in indented quotes.
    # Literal copies in user text are identical in both renderings and stay untouched.
    paths = []

    def mark(path):
        paths.append(path)
        return '!' + path[1:]

    marked = readable_text(message, path_format=mark)
    offsets = (m.start() for m in re.finditer('media/', body) if marked[m.start()] == '!')
    return list(zip(offsets, paths, strict=True))


def write_sqlite_session(path, session, records, readable_text, progress, cancel):
    """A separate database per worker keeps SQLite writes independent."""
    username = session['username']
    table = message_table(username)
    count, latest = 0, None
    links = None
    with closing(sqlite3.connect(path)) as db, db, ExitStack() as files:
        db.executescript(SCHEMA + f'CREATE TABLE {table} ({MESSAGE_COLUMNS});')
        db.execute('INSERT INTO contact VALUES (?, ?)', (username, session['display']))
        senders = {}
        talker_id = db.execute('INSERT INTO Name2Id VALUES (?)', (username,)).lastrowid
        senders[username] = talker_id
        for count, message in enumerate(records, 1):
            cancel()
            sender = message.get('sender_wxid')
            if sender and sender not in senders:
                db.execute('INSERT INTO contact VALUES (?, ?)', (sender, message.get('sender') or sender))
                senders[sender] = db.execute('INSERT INTO Name2Id VALUES (?)', (sender,)).lastrowid
            message_type, body = message_body(message, readable_text)
            if message_type == 1 and 'media/' in body:
                references = embedded_links(message, body, readable_text)
                if references:
                    if links is None:
                        links = files.enter_context((path.parent/LINK_INDEX).open('w', encoding='utf-8'))
                    links.write(json_line([username, count, references]))
            visible, full = preview_large_body(body)
            latest = message['create_time']
            db.execute(f'INSERT INTO {table} VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                       (count, str(message.get('server_id') or ''), count, senders.get(sender), latest,
                        message_type, visible, full))
            if message.get('is_sender'):
                db.execute('INSERT INTO SendInfo VALUES (?, ?)', (talker_id, count))
            if count % 200 == 0:
                progress(count)
        db.execute('INSERT INTO SessionTable VALUES (?, ?, ?)', (username, session['display'], latest))
    return count


def preview_large_body(body):
    """Keep oversized messages readable in Chatlog Web and retain their full text."""
    if len(body) > CHATLOG_TEXT_BYTES // 4:
        data = body.encode('utf-8')
        if len(data) > CHATLOG_TEXT_BYTES:
            return data[:64 * 1024].decode('utf-8', 'ignore') + '\n…（正文过长，数据库保留了原文）', body
    return body, None


def merge_sqlite_exports(folder, records, cancel):
    """Collect the worker databases and media into one importable folder."""
    path = folder/ARCHIVE_NAME

    def sqlite_cancel():
        try:
            cancel()
        except Exception:
            return 1
        return 0

    with closing(sqlite3.connect(path.as_uri(), uri=True)) as db:
        db.executescript(SCHEMA)
        db.set_progress_handler(sqlite_cancel, 10000)
        for record in records:
            cancel()
            source = Path(record['path'])
            table = message_table(record['sqlite_session'])
            db.execute('ATTACH DATABASE ? AS fragment', (source.as_uri() + '?mode=ro',))
            try:
                with db:
                    db.execute('INSERT OR IGNORE INTO main.contact SELECT * FROM fragment.contact')
                    db.execute('INSERT INTO main.SessionTable SELECT * FROM fragment.SessionTable')
                    db.execute('INSERT OR IGNORE INTO main.Name2Id SELECT user_name FROM fragment.Name2Id')
                    db.execute(f'CREATE TABLE main.{table} ({MESSAGE_COLUMNS})')
                    db.execute(f'''INSERT INTO main.{table}
                        SELECT m.local_id, m.server_id, m.sort_seq, dest.rowid, m.create_time, m.local_type,
                               m.message_content, m.full_message_content
                        FROM fragment.{table} m
                        LEFT JOIN fragment.Name2Id orig ON orig.rowid = m.real_sender_id
                        LEFT JOIN main.Name2Id dest ON dest.user_name = orig.user_name''')
                    db.execute('''INSERT INTO main.SendInfo
                        SELECT dest.rowid, s.msg_local_id FROM fragment.SendInfo s
                        JOIN fragment.Name2Id orig ON orig.rowid = s.chat_name_id
                        JOIN main.Name2Id dest ON dest.user_name = orig.user_name''')
            except sqlite3.OperationalError:
                cancel()
                raise
            finally:
                db.execute('DETACH DATABASE fragment')
            for name in ('resource-report.jsonl', LINK_INDEX):
                session_report = source.parent/name
                if not session_report.is_file():
                    continue
                with session_report.open('rb') as rows, (folder/name).open('ab') as report:
                    while chunk := rows.read(1024 * 1024):
                        cancel()
                        report.write(chunk)
            media = source.parent/'media'
            if media.is_dir():
                for media_file, _ in archive_files(media, cancel):
                    destination = folder/media_file.relative_to(source.parent)
                    if not destination.exists():
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        media_file.replace(destination)
    return path


def arrange_sqlite_media(folder, cancel):
    """Use Chatlog Web's folder limits, with standalone files outside its import folders."""
    folder = folder.resolve()
    media = folder/'media'
    links = folder/LINK_INDEX
    if not media.is_dir():
        links.unlink(missing_ok=True)
        return
    attachable, standalone = [], []
    for path, size in archive_files(media, cancel):
        target = attachable if 0 < size <= CHATLOG_MEDIA_FILE_BYTES and path.parent.name != 'original' else standalone
        target.append((path, size))

    split = len(attachable) > CHATLOG_MEDIA_BATCH_FILES or sum(size for _, size in attachable) > CHATLOG_MEDIA_BATCH_BYTES
    changes = {}
    original_folders = set()

    def move(path, parent):
        cancel()
        target = parent/path.relative_to(media)
        target.parent.mkdir(parents=True, exist_ok=True)
        path.replace(target)
        changes[path.relative_to(folder).as_posix()] = target.relative_to(folder).as_posix()
        original_folders.add(path.parent)

    for path, _ in standalone:
        move(path, folder/'media-extra')
    if split:
        batch, files, used = 1, 0, 0
        for path, size in sorted(attachable):
            if files == CHATLOG_MEDIA_BATCH_FILES or used + size > CHATLOG_MEDIA_BATCH_BYTES:
                batch, files, used = batch + 1, 0, 0
            move(path, media/f'{batch:03d}')
            files += 1
            used += size

    for directory in original_folders:
        if not any(directory.iterdir()):
            directory.rmdir()
    if not any(media.iterdir()):
        media.rmdir()
    if links.is_file():
        if changes:
            with closing(sqlite3.connect(folder/ARCHIVE_NAME)) as db, db, links.open(encoding='utf-8') as rows:
                for line in rows:
                    cancel()
                    username, local_id, references = json.loads(line)
                    if not any(original in changes for _, original in references):
                        continue
                    table = message_table(username)
                    body, = db.execute(f'SELECT coalesce(full_message_content, message_content) FROM {table} WHERE local_id=?',
                                       (local_id,)).fetchone()
                    parts, start = [], 0
                    for offset, original in references:
                        parts.extend((body[start:offset], changes.get(original, original)))
                        start = offset + len(original)
                    parts.append(body[start:])
                    visible, full = preview_large_body(''.join(parts))
                    db.execute(f'UPDATE {table} SET message_content=?, full_message_content=? WHERE local_id=?',
                               (visible, full, local_id))
        links.unlink()
    report = folder/'resource-report.jsonl'
    if changes and report.is_file():
        updated = report.with_suffix('.tmp')
        with report.open(encoding='utf-8') as source, updated.open('w', encoding='utf-8') as target:
            for line in source:
                cancel()
                row = json.loads(line)
                for resource in row['resources']:
                    resource['path'] = changes.get(resource['path'], resource['path'])
                target.write(json_line(row))
        updated.replace(report)
