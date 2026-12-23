"""Build a checkpoint from a verified prefix of an older Moect HTML export."""
import json
import re
from contextlib import closing

from wx4.game_emojis import from_hash
from .export_options import is_system_message
from .exporting import file_references
from .incremental_source import CHANGED, SourceCheck

INVALID = '旧归档的消息分片不完整或格式无效，请使用原始 HTML 归档。'
UNCONFIRMED = '旧归档中没有足以确认账号归属的消息，请用当前版本重新导出该会话。'
IDENTITY = ('session', 'shard', 'local_id', 'server_id', 'create_time', 'sender_wxid', 'type', 'raw_type', 'kind')


def _saved(path, manifest, cancel):
    """Read one bounded data chunk at a time. Never load the viewer or execute JavaScript."""
    total = 0
    for chunk in manifest['chunks']:
        cancel()
        file = path.parent/chunk['file']
        try:
            if file.stat().st_size > 64 * 1024**2:
                raise ValueError(INVALID)
            text = file.read_text(encoding='utf-8-sig').strip()
            if not text.startswith('window.__wxChunk=[') or not text.endswith('];'):
                raise ValueError(INVALID)
            rows = json.loads(text[len('window.__wxChunk='):-1])
        except (OSError, ValueError, RecursionError):
            raise ValueError(INVALID) from None
        if not 0 < len(rows) == chunk['count'] <= 500 or not all(isinstance(r, dict) for r in rows):
            raise ValueError(INVALID)
        total += len(rows)
        yield from rows
    if not total or total != manifest['count']:
        raise ValueError(INVALID)


def _compare(saved, message, include_system):
    # Contact names, avatars and downloaded resources are not stable snapshot identifiers.
    if saved.get('is_sender') is not message['is_sender'] or any(
            key not in saved or saved[key] != message[key] for key in IDENTITY):
        raise ValueError(CHANGED)
    extra, text = message['extra'], message['text']
    if message['kind'] == 'emoji' and not extra.get('game_emoji'):
        # Older dice/hand games can be identified only when enriching the media hints.
        for digest in message['_media']['hashes']:
            if game := from_hash(digest):
                extra = dict(extra, game_emoji=game)
                text = '[' + game['label'] + ']'
                break
    if not include_system and message['kind'] == 'quote' and not saved.get('quote'):
        extra.pop('reply', None)
    if saved.get('text') != text or saved.get('extra') != extra:
        raise ValueError(CHANGED)


def upgrade(path, manifest, archive, cancel, filenames=None):
    """Return the raw-row checkpoint without modifying the archive or consuming new messages."""
    session = manifest['session']
    filters = manifest['filters']
    include_system = manifest['export_options']['include_system_messages']
    private = archive.data.session_category(session) == 'friend'

    def prefix():
        confirmed = False
        source = archive._raw(session, start=filters.get('start'), end=filters.get('end'))
        with closing(source), closing(_saved(path, manifest, cancel)) as saved:
            previous = next(saved, None)
            for key, row, names in source:
                cancel()
                message = archive.data._build_msg(row, names, session, key[1], for_export=True)
                if not include_system and is_system_message(message):
                    yield key, row, names
                    continue
                if previous is None:
                    break
                _compare(previous, message, include_system)
                if filenames is not None and any(item[key] not in filenames for item, key in file_references(previous)):
                    raise ValueError('旧归档的附件不完整，请恢复原始归档后重试。')
                # Group messages may appear in many accounts. An incoming private
                # message with the same server ID also identifies the recipient.
                if message['is_sender'] or (private and message['sender_wxid'] == session
                                            and re.fullmatch(r'[1-9][0-9]{0,19}', message['server_id'])):
                    confirmed = True
                yield key, row, names
                previous = next(saved, None)
                if previous is None and include_system:
                    break
            if previous is not None:
                raise ValueError(CHANGED)
            if not confirmed:
                raise ValueError(UNCONFIRMED)

    check = SourceCheck()
    for _ in check.pending(prefix(), cancel):
        pass
    return check.checkpoint()
