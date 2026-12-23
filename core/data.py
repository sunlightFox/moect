"""Read-only, bounded message access across WeChat 4.x database shards."""
import heapq
import itertools
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path
from wx4.reader import Wx4Data, backup_uri, database_files, message_db_name
from .avatars import AvatarStore

FIELDS = ('local_id', 'server_id', 'local_type', 'sort_seq', 'real_sender_id',
          'create_time', 'message_content', 'compress_content', 'packed_info_data')

# Match SQLite's native ORDER BY across shards, including damaged timestamps.
_TIME_ORDER = {type(None): 0, int: 1, float: 1, str: 2, bytes: 3}


def message_projection(connection, table):
    with closing(connection.execute(f'PRAGMA table_info("{table}")')) as schema:
        columns = {row[1] for row in schema}
    return columns, ','.join(f'"{name}"' if name in columns else f'NULL AS "{name}"' for name in FIELDS)


def time_bounds(start, end):
    conditions, args = [], []
    if start is not None:
        conditions.append('create_time >= ?')
        args.append(start)
    if end is not None:
        conditions.append('create_time <= ?')
        args.append(end)
    return conditions, args


class Archive:
    def __init__(self, library, *, cache_root=None, identity_from=None, session_ids=None):
        self.session_ids = session_ids
        self.data = Wx4Data(library['root'], library.get('wxid', ''),
                            account_dir=library.get('account_dir'), identity_from=identity_from)
        try:
            self.data.cache_root = cache_root or library.get('storage_root')
            for con in self.data._conns.values():
                if con:
                    con.execute('PRAGMA query_only=ON')
            self.avatars = AvatarStore.for_archive(self.data)
        except BaseException:
            self.data.close()
            raise

    def profile(self):
        me=self.data.me
        return {'name':me.get('nick_name') or me.get('remark') or '微信用户',
                'wxid':self.data.wxid, 'alias':me.get('alias') or self.data.wxid,
                'avatar_url':self.avatars.ui(self.data.wxid)}

    def close(self):
        self.data.close()

    def sessions(self):
        rows = []
        for row in self.data.sessions():
            username = row['username']
            if self.data.has_messages(username):
                row['category'] = self.data.session_category(username)
                if row['is_group']:
                    row['member_count'] = self.data.rooms.get(username, {}).get('_member_count', 0)
                row['has_messages'] = True
                row['avatar_url'] = self.avatars.reference(username)
                rows.append(row)
        return rows

    def has_session(self, username):
        if not isinstance(username, str) or not username:
            return False
        if self.session_ids is not None and username in self.session_ids:
            return self.data.has_messages(username)
        return any(row['username'] == username and self.data.has_messages(username)
                   for row in self.data.sessions())

    def _raw(self, session, descending=False, before=None, start=None, end=None):
        table = self.data.msg_table_for(session)
        if before is not None:
            ts, old_shard, local_id = before
            # Cursors carry integers only. Recover an unknown time at the page boundary.
            if ts == 0 and type(old_shard) is int and 0 <= old_shard < len(self.data.msg_dbs):
                origin = self.data.msg_dbs[old_shard]
                if table in self.data.tables_of(origin):
                    pivot = origin.execute(f'SELECT create_time FROM "{table}" WHERE local_id = ?', (local_id,)).fetchone()
                    if pivot is not None:
                        ts = pivot[0]
        streams = []
        with ExitStack() as cursors:
            for shard, con in enumerate(self.data.msg_dbs):
                if table not in self.data.tables_of(con):
                    continue
                cols, select = message_projection(con, table)
                if not {'local_id', 'create_time', 'message_content'} <= cols:
                    raise ValueError('消息表结构不受支持，请保留原始数据并更新适配层。')
                clauses, args = time_bounds(start, end)
                if before is not None:
                    clauses.append('((create_time IS NULL AND ? IS NOT NULL) OR create_time < ? '
                                   'OR (create_time IS ? AND (?, local_id) < (?, ?)))')
                    args.extend([ts, ts, ts, shard, old_shard, local_id])
                where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
                order = 'DESC' if descending else 'ASC'
                cursor = cursors.enter_context(closing(con.execute(
                    f'SELECT {select} FROM "{table}"{where} ORDER BY create_time {order}, local_id {order}', args)))
                names = self.data._name2id(con)
                def stream(cur=cursor, s=shard, ns=names):
                    for row in cur:
                        yield ((row['create_time'], s, row['local_id'] or 0), row, ns)
                streams.append(stream())
            yield from heapq.merge(*streams, key=lambda item: (_TIME_ORDER[type(item[0][0])], item[0]), reverse=descending)

    def messages(self, session, options=None, descending=False, before=None, cancel=None, on_scan=None, *, for_export=False, source_check=None):
        options = options or {}
        query = options.get('query', '').strip().casefold()
        kind = options.get('kind', 'all')
        start = source_check.start if source_check and source_check.start is not None else options.get('start')
        rows = self._raw(session, descending, before, start, options.get('end'))
        if source_check is not None:
            rows = source_check.pending(rows, cancel, self, session)
        scanned = 0
        with closing(rows):
            for sort_key, row, names in rows:
                if cancel:
                    cancel()
                if on_scan is not None:
                    on_scan(scanned)
                    scanned += 1
                msg = self.data._build_msg(row, names, session, sort_key[1], for_export=for_export)
                if kind != 'all' and msg.get('kind') != kind:
                    continue
                if query and query not in (msg.get('text', '') + ' ' + msg.get('sender', '')).casefold():
                    continue
                if not for_export:
                    ts, shard, local_id = sort_key
                    msg['_cursor'] = [ts if type(ts) is int else 0, shard, local_id]
                yield msg
        if on_scan is not None:
            on_scan(scanned)

    def page(self, session, options=None, before=None, limit=60):
        with closing(self.messages(session, options, descending=True, before=before)) as messages:
            rows = list(itertools.islice(messages, limit + 1))
        more = len(rows) > limit
        rows = rows[:limit]
        return {'messages': list(reversed(rows)), 'more': more,
                'cursor': rows[-1]['_cursor'] if rows else None}

    def numbered_page(self, session, options, page, limit):
        offset=(page-1)*limit
        if options.get('query') or options.get('kind','all')!='all':
            result=[];total=0
            for msg in self.messages(session,options,descending=True):
                if offset<=total<offset+limit: result.append(msg)
                total+=1
            return result,total
        total = self.message_count(session, options)
        # Jump from whichever end requires fewer skipped rows. Only render this page.
        stop = min(total, offset + limit)
        if offset >= stop:
            return [], total
        newest_first = offset <= total - stop
        if not newest_first:
            offset, stop = total - stop, total - offset
        with closing(self._raw(session, newest_first, None, options.get('start'), options.get('end'))) as source:
            result = [self.data._build_msg(row, names, session, key[1])
                      for key, row, names in itertools.islice(source, offset, stop)]
        if not newest_first:
            result.reverse()
        return result, total

    def message_count(self, session, options, cancel=lambda: None):
        """Count source rows in the date range without parsing message bodies."""
        table = self.data.msg_table_for(session)
        clauses, args = time_bounds(options.get('start'), options.get('end'))
        condition = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        total = 0
        for con in self.data.msg_dbs:
            cancel()
            if table in self.data.tables_of(con):
                total += con.execute(f'SELECT count(*) FROM "{table}"{condition}', args).fetchone()[0]
        return total


def validate_root(root):
    path = Path(root).resolve()
    session = None
    messages = False
    for database in database_files(path):
        if database.name == 'session.db':
            session = database
        elif message_db_name(database.name):
            messages = True
        if session and messages:
            break
    if not session or not messages:
        raise ValueError('请选择包含 session、contact、message 子目录的已解密备份。')
    try:
        with session.open('rb') as f:
            if f.read(16) != b'SQLite format 3\x00':
                raise ValueError('此目录还是加密数据库，请使用“连接微信”导入。')
        con = sqlite3.connect(backup_uri(session), uri=True)
        try:
            con.execute('SELECT 1 FROM SessionTable LIMIT 1').fetchone()
        finally:
            con.close()
    except sqlite3.Error as e:
        raise ValueError('备份数据库无法读取或格式不兼容。') from e
    return str(path)
