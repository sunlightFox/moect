"""Validate an exported slice before extending its left and/or right boundary."""

import hashlib
import math
import re
import sqlite3
from contextlib import closing, nullcontext
from itertools import islice
from marshal import dumps


CHANGED = '历史消息已变更或快照不完整，无法安全更新。请刷新快照后重试，或另行完整导出。'


def valid_time(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _remember(seen, item, section):
    _, row, names = item
    server = str(row['server_id'] or '')
    if not server or server == '0':
        return True
    sender = names.get(row['real_sender_id'], row['real_sender_id'])
    signature = hashlib.sha256(dumps((sender, row['local_type'], row['message_content'],
                                      row['compress_content'], row['packed_info_data']), 2)).digest()
    fresh = seen.execute('INSERT OR IGNORE INTO seen VALUES (?,?,?)', (server, signature, section)).rowcount
    if fresh or section == 'old':
        return True
    old, origin = seen.execute('SELECT signature, origin FROM seen WHERE id=?', (server,)).fetchone()
    # A newly seen ID spanning both ends makes separate update counts ambiguous.
    if old != signature or (origin == 'before' and section == 'after'):
        raise ValueError(CHANGED)
    return False


def _hash(digest, item, cancel, index):
    if cancel and index % 128 == 1:
        cancel()
    key, row, names = item
    sender = names.get(row['real_sender_id'], row['real_sender_id'])
    encoded = dumps((key[1], sender, tuple(row)), 2)
    digest.update(encoded)
    return encoded


def _snapshot(rows, digest):
    return {'rows': rows, 'digest': digest.hexdigest()}


class SourceCheck:
    """Hash all raw rows, including rows suppressed by the original export preferences."""

    def __init__(self, previous=None, *, start=None, end=None, direction='both'):
        if previous is not None and (
            not isinstance(previous, dict) or type(previous.get('rows')) is not int or previous['rows'] < 0
            or not isinstance(previous.get('digest'), str) or not re.fullmatch('[0-9a-f]{64}', previous['digest'])
        ):
            raise ValueError('归档中的消息校验信息无效，请重新完整导出。')
        if (direction not in ('both', 'before', 'after')
                or any(t is not None and not valid_time(t) for t in (start, end))
                or (start is not None and end is not None and start > end)):
            raise ValueError('归档时间范围或更新方向无效。')
        self.previous = previous
        self.start, self.direction = start, direction
        self.scanned = 0
        self.is_before = False
        self._checkpoints = {}

    @classmethod
    def from_manifest(cls, view, direction='both'):
        filters = view['filters']
        return cls(view['incremental']['source'], start=filters.get('start'), end=filters.get('end'), direction=direction)

    def checkpoint(self, direction=None):
        if not self._checkpoints:
            raise ValueError('消息扫描尚未完成。')
        return self._checkpoints[direction or self.direction].copy()

    def pending(self, rows, cancel, archive=None, session=None):
        self._checkpoints.clear()
        self.scanned = left = right = 0
        self.first_time = self.start
        full = suffix = hashlib.sha256()
        limit = self.previous['rows'] if self.previous else 0
        # Equal counts save the temporary ID index, never the history digest.
        changed = self.previous and archive.message_count(session, {}) != limit
        with closing(rows), (closing(sqlite3.connect('')) if changed else nullcontext()) as seen:
            if seen is not None:
                seen.execute('CREATE TABLE seen (id TEXT PRIMARY KEY, signature BLOB, origin TEXT) WITHOUT ROWID')
            if changed and self.start is not None and self.direction != 'after':
                # A cursor just before shard zero includes fractional and undated rows.
                boundary = (self.start, -1, 0)
                with closing(archive._raw(session, before=boundary)) as earlier:
                    for left, item in enumerate(earlier, 1):
                        if left == 1:
                            stamp = item[0][0]
                            self.first_time = stamp if valid_time(stamp) else None
                            suffix = hashlib.sha256()
                        _hash(full, item, cancel, left)
            early_digest = full.digest() if left else None
            # Read the old range once. Both directions share its ID index and digest.
            for right, item in enumerate(islice(rows, limit), 1):
                encoded = _hash(suffix, item, cancel, right)
                if left:
                    full.update(encoded)
                if seen is not None:
                    _remember(seen, item, 'old')
            if self.previous and _snapshot(right, suffix) != self.previous:
                raise ValueError(CHANGED)
            before = _snapshot(left+right, full)
            if left:
                self.is_before = True
                replay = hashlib.sha256()
                with closing(archive._raw(session, before=boundary)) as earlier:
                    for i, item in enumerate(earlier, 1):
                        _hash(replay, item, cancel, i)
                        if _remember(seen, item, 'before'):
                            self.scanned += 1
                            yield item
                if replay.digest() != early_digest:
                    raise ValueError(CHANGED)
            self.is_before = False
            if self.direction != 'before':
                for right, item in enumerate(rows, right+1):
                    encoded = _hash(suffix, item, cancel, right)
                    if left:
                        full.update(encoded)
                    if self.previous and seen is None:
                        raise ValueError(CHANGED)
                    if seen is None or _remember(seen, item, 'after'):
                        self.scanned += 1
                        yield item
        self._checkpoints = dict(before=before, after=_snapshot(right, suffix), both=_snapshot(left+right, full))
