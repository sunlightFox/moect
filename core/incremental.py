"""Extend HTML archives without rewriting existing message chunks or media."""

import hashlib
import json
import os
import re
import stat
import uuid
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path
from urllib.parse import quote

from .export_options import export_preferences, is_system_message
from .incremental_source import SourceCheck, valid_time
from .paths import is_link, is_link_stat
from .version import APP_NAME

MARK = b'\n<!-- Moect-HTML-1 '
GROUP = re.compile(r'update-[0-9a-f]{32}')
DAMAGED = '归档文件已改动或不完整，请选择原始归档，或另行完整导出。'
STALE = '归档或聊天快照已变化，请重新核对后再更新。'


def owner(library):
    identity = library.get('wxid') or (library.get('profile') or {}).get('wxid')
    if not identity and library.get('finder_account'):
        identity = 'iphone:' + library['finder_account']
    if not identity or library.get('demo'):
        return None
    return hashlib.sha256(('moect/account/' + identity).encode()).hexdigest()


def eligible(options, packaging):
    return (not packaging.get('zip') and not options.get('demo')
            and options.get('format') == 'html' and options.get('kind', 'all') == 'all'
            and not options.get('query', '').strip())


def locate(folder):
    """Accept the viewer folder or the enclosing single-session export folder."""
    folder = Path(folder)
    if is_link(folder) or not folder.is_dir():
        raise ValueError('原归档已移动，请重新选择归档文件夹。')
    folder = folder.resolve()
    entry = folder/'index.html'
    if not entry.is_file() or is_link(entry):
        raise ValueError('请选择 HTML 会话或批量归档文件夹。')
    # Only follow a redirect emitted by export_index to an immediate child.
    with entry.open('rb') as stream:
        header = stream.read(8192)
    redirect = re.search(rb'<script>location\.replace\("([^/"]+)/index\.html"\);</script>', header)
    if not redirect:
        return entry
    for part in folder.iterdir():
        if quote(part.name).encode() == redirect[1] and not is_link(part) and part.is_dir():
            return part/'index.html'
    raise ValueError(DAMAGED)


def index_bytes(path):
    if is_link(path) or path.resolve() != path or not path.is_file() or path.stat().st_size > 64 * 1024**2:
        raise ValueError(DAMAGED)
    return path.read_bytes()


def checked_index(row):
    raw = index_bytes(row['path'])
    if hashlib.sha256(raw).digest() != row['checksum']:
        raise ValueError(STALE)
    return raw


def read_index(raw):
    page, marker, tail = raw.rpartition(MARK)
    if not marker:
        page = raw
    elif tail != hashlib.sha256(page).hexdigest().encode() + b' -->':
        raise ValueError(DAMAGED)
    if b'const manifest=' not in page:
        raise ValueError('请选择 Moect 导出的 HTML 会话或批量归档文件夹。')
    try:
        manifest = json.JSONDecoder().raw_decode(page.split(b'const manifest=', 1)[1].decode('utf8'))[0]
        if (manifest['application'] != APP_NAME or not isinstance(manifest['session'], str)
                or not isinstance(manifest['filters'].get('query',''), str)
                or not isinstance(manifest['resource_summary'], dict) or 'theme' not in manifest
                or not isinstance(manifest['name'], str) or not isinstance(manifest['exported_at'], str)
                or export_preferences(manifest['export_options']) != manifest['export_options']
                or type(manifest['count']) is not int or manifest['count'] < 0
                or sum(c['count'] for c in manifest['chunks']) != manifest['count']
                or any(not valid_time(v) for k,v in manifest['filters'].items() if k in ('start','end'))
                or bool(marker) != ('incremental' in manifest)):
            raise ValueError(DAMAGED)
        groups = {'': None}
        if marker:
            info = manifest['incremental']
            groups = info['groups']
            if (not isinstance(info['source'], dict) or not isinstance(info['owner'], str)
                    or not isinstance(groups, dict) or '' not in groups
                    or any(k and not GROUP.fullmatch(k) for k in groups)):
                raise ValueError(DAMAGED)
        for chunk in manifest['chunks']:
            group, slash, name = chunk['file'].rpartition('/')
            if (group not in groups or bool(group) != bool(slash) or not re.fullmatch(r'c[0-9]{6,}\.js', name)
                    or type(chunk['count']) is not int or chunk['count'] <= 0):
                raise ValueError(DAMAGED)
    except (TypeError, KeyError, AttributeError, ValueError, IndexError, RecursionError):
        raise ValueError(DAMAGED) from None
    if not eligible(dict(manifest['filters'], format='html', demo=manifest.get('demo', True)), {}):
        raise ValueError('演示归档、按关键词或消息类型筛选的归档不支持增量更新。')
    return manifest


def _files(folder, cancel, base=''):
    """Walk only immutable data. Uncommitted generations cannot affect the active view."""
    if is_link(folder):
        raise ValueError(DAMAGED)
    with os.scandir(folder) as items:
        for item in sorted(items, key=lambda f: f.name):
            cancel()
            name = item.name
            if name.startswith('.') or name in ('Thumbs.db', 'desktop.ini'):
                continue
            if not base and (name == 'index.html' or GROUP.fullmatch(name)):
                continue
            info = item.stat(follow_symlinks=False)
            if is_link_stat(info):
                raise ValueError(DAMAGED)
            if stat.S_ISDIR(info.st_mode):
                yield from _files(item.path, cancel, base + name + '/')
            elif stat.S_ISREG(info.st_mode):
                yield base + name, item.path, info
            else:
                raise ValueError(DAMAGED)


def fingerprint(folder, cancel, *, content=True, filenames=None):
    data, stamp = hashlib.sha256(), hashlib.sha256()
    for name, path, info in _files(folder, cancel):
        key = name.encode() + b'\0' + info.st_size.to_bytes(8, 'big')
        stamp.update(key)
        stamp.update(str((info.st_mtime_ns, info.st_ctime_ns, info.st_ino)).encode())
        if filenames is not None:
            filenames.add(name)
        # Even when media metadata matches, verify the actual message bytes.
        chunk = name.endswith('.js') and '/' not in name
        if content:
            data.update(key)
        if content or chunk:
            with open(path, 'rb') as stream:
                while block := stream.read(1024**2):
                    cancel()
                    if content:
                        data.update(block)
                    if chunk:
                        stamp.update(block)
    return data.hexdigest(), stamp.hexdigest()


def verify(path, groups, cancel, content=True):
    stamps = {}
    for group, checksum in groups.items():
        data, stamps[group] = fingerprint(path.parent/group, cancel, content=content)
        if checksum != (data if content else stamps[group]):
            raise ValueError(DAMAGED if content else STALE)
    return stamps


def recheck(plan, cancel):
    # Check the original generations of every child, including the unselected side.
    for row in plan['rows']:
        verify(row['path'], row['stamps'], cancel, False)


class HtmlUpdate:
    def __init__(self, account, previous=None, direction='both', before=0):
        self.previous = previous or {}
        self.account = account
        self.info = self.previous.get('incremental', {})
        self.before = before if direction != 'after' else 0
        self.source = SourceCheck.from_manifest(previous, direction) if previous else SourceCheck()
        self.group = 'update-' + uuid.uuid4().hex if previous else ''
        self.prefix = self.group + '/' if self.group else ''

    def finish(self, out, template, manifest, faces, cancel):
        # Only a new generation's assets are written, never a file used by the old page.
        if self.previous:
            for chunk in manifest['chunks']:
                chunk['file'] = self.prefix + chunk['file']
            chunks = manifest['chunks']
            # Use the exact split written by write_html_chunks, even for rows without a valid time.
            split, remaining = 0, self.before
            while remaining > 0 and split < len(chunks):
                remaining -= chunks[split]['count']
                split += 1
            if remaining:
                raise ValueError(STALE)
            chunks[split:split] = self.previous['chunks']
            # The checkpoint includes filtered and duplicate rows, even with no visible backfill.
            if self.source.first_time is not None:
                manifest['filters']['start'] = self.source.first_time
            manifest['count'] += self.previous['count']
            summary = Counter(self.previous['resource_summary'])
            summary.update(manifest['resource_summary'])
            manifest['resource_summary'] = dict(summary)
            faces = self.info['faces'] | {name:self.prefix + path for name, path in faces.items()}
        reports = list(self.previous.get('reports', ()))
        report = out/'resource-report.jsonl'
        if report.is_file() and report.stat().st_size:
            reports.append([manifest['exported_at'], self.prefix + report.name])
        manifest['reports'] = reports
        groups = dict(self.info.get('groups', {}))
        stamps = dict(self.info.get('stamps', {}))
        groups[self.group], stamps[self.group] = fingerprint(out, cancel)
        manifest['incremental'] = dict(owner=self.account, source=self.source.checkpoint(),
                                       groups=groups, stamps=stamps, faces=faces)
        config = json.dumps(manifest, ensure_ascii=False).replace('<', '\\u003c')
        page = template.replace('__MANIFEST__', config).encode('utf8')
        with (out/'index.html').open('xb') as entry:
            entry.write(page + MARK + hashlib.sha256(page).hexdigest().encode() + b' -->')
            entry.flush()
            os.fsync(entry.fileno())
        self.manifest = manifest


def inspect_session(path, raw, account, archive, cancel):
    manifest = read_index(raw)
    username = manifest['session']
    legacy = 'incremental' not in manifest
    if not account or (not legacy and account != manifest['incremental']['owner']):
        raise ValueError('当前连接的账号与归档不一致，请先连接原账号。')
    if not archive.has_session(username):
        raise ValueError('当前快照中找不到这个会话，请先刷新快照。')
    if legacy:
        from .incremental_legacy import upgrade
        filenames = set()
        digest, stamp = fingerprint(path.parent, cancel, filenames=filenames)
        checkpoint = upgrade(path, manifest, archive, cancel, filenames)
        manifest['incremental'] = dict(owner=account, source=checkpoint, groups={'':digest})
        if (path.parent/'resource-report.jsonl').is_file():
            manifest['reports'] = [[manifest['exported_at'], 'resource-report.jsonl']]
        stamps = {'':stamp}
    info = manifest['incremental']
    source = SourceCheck.from_manifest(manifest)
    # Unfiltered previews only need new row counts, not rendered text or attachment metadata.
    include_system = manifest['export_options']['include_system_messages']
    messages = (source.pending(archive._raw(username, start=source.start), cancel, archive, username)
                if include_system else archive.messages(username, cancel=cancel, for_export=True, source_check=source))
    with closing(messages):
        counts = Counter(source.is_before for msg in messages if include_system or not is_system_message(msg))
    before, after = counts[True], counts[False]
    row = dict(path=path, manifest=manifest, checksum=hashlib.sha256(raw).digest(),
               before=before, after=after, both=before+after)
    if not legacy:
        if not row['both'] and info.get('stamps'):
            # A moved archive may have different file metadata but identical content.
            stamps = {g: fingerprint(path.parent/g, cancel, content=False)[1] for g in info['groups']}
            if stamps == info['stamps']:
                return dict(row, stamps=stamps)
        stamps = verify(path, info['groups'], cancel)
    info['stamps'] = row['stamps'] = stamps
    if not row['both']:
        return row
    if not isinstance(info.get('faces'), dict):
        # Older viewers used the latest generation's script for their entire face catalog.
        group = next(reversed(info['groups']))
        faces = path.parent/group/'builtin-faces.js'
        if is_link(faces) or not faces.is_file() or faces.stat().st_size > 256*1024:
            raise ValueError(DAMAGED)
        try:
            data = faces.read_text('utf8').split('window.MoectInlineFaces=', 1)[1]
            mapping = json.JSONDecoder().raw_decode(data)[0]
            info['faces'] = {name:(Path(group)/file).as_posix() for name,file in mapping.items()}
        except (IndexError, AttributeError, TypeError, ValueError):
            raise ValueError(DAMAGED) from None
    row.update(legacy=legacy, source=source)
    return row


# Match only the immediate child links written by export_index. Never follow a supplied URL.
LINK = re.compile(r'(<li><a href="([^/"]+)/index\.html">[^<]*</a><span>)[0-9]+( 条(?: · HTML)?</span></li>)'.encode())


def inspect(path, library, archive, cancel):
    raw = index_bytes(path)
    account = owner(library)
    batch = '<title>聊天记录归档</title>'.encode() in raw and b'<li><a href="' in raw
    if batch:
        children = {quote(d.name).encode(): d for d in path.parent.iterdir() if not is_link(d) and d.is_dir()}
        names = [link[2] for link in LINK.finditer(raw)]
        if (not names or len(names) != len(set(names)) or len(names) != raw.count(b'<li><a href="')
                or any(name not in children for name in names)):
            raise ValueError('请选取完整的 HTML 批量归档，确认会话文件夹没有被移动或改名。')
        paths = [children[name]/'index.html' for name in names]
        if archive.session_ids is None:
            archive.session_ids = frozenset(s['username'] for s in archive.data.sessions())
    else:
        if b'href="../index.html"' in raw:
            raise ValueError('这是批量归档中的一个会话，请选择上一级批量归档文件夹。')
        paths = [path]
    rows = []
    for entry in paths:
        cancel()
        try:
            rows.append(inspect_session(entry, index_bytes(entry) if batch else raw, account, archive, cancel))
        except ValueError as exc:
            if batch:
                raise ValueError(f'{entry.parent.name} · {exc}') from exc
            raise
    if len({r['manifest']['session'] for r in rows}) != len(rows):
        raise ValueError(DAMAGED)
    checksum = hashlib.sha256(raw).digest() if batch else rows[0]['checksum']
    return dict(path=path, checksum=checksum, rows=rows, batch=batch, account=account)


def selected(plan, direction):
    return [row for row in plan['rows'] if row[direction]]


def preview(plan, token):
    views = [r['manifest'] for r in plan['rows']]
    options = {}
    for side in ('before', 'after', 'both'):
        rows = selected(plan, side)
        options[side] = dict(added=sum(r[side] for r in rows), changed=len(rows),
                             legacy=any(r['legacy'] for r in rows),
                             remote=any(r['manifest']['export_options']['allow_remote_media'] for r in rows))
    choices = [dict(direction=side, **options[side]) for side in ('before','after') if options[side]['added']]
    if len(choices) == 2:
        choices.append(dict(direction='both', **options['both']))
    return dict(token=token, name='批量归档' if plan['batch'] else views[0]['name'],
                updated_at=max(v['exported_at'] for v in views), count=sum(v['count'] for v in views),
                batch=len(views) if plan['batch'] else 0, choices=choices,
                before=options['before']['added'], after=options['after']['added'], **options['both'])


def publish(plan, changes):
    """Commit each viewer atomically and the batch directory last. Roll back on errors."""
    entry = plan['path']
    # Use a stable file shared by all writers, including batches changing different sessions.
    guard = plan['rows'][0]['path'].parent/'builtin-faces.js'
    if is_link(guard) or not guard.is_file():
        raise ValueError(DAMAGED)
    with guard.open('rb') as lock:
        try:
            if os.name == 'nt':
                import msvcrt
                lock.seek(0, os.SEEK_END)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError('暂时无法锁定归档，请等待其他更新完成后重试。') from exc
        raw = checked_index(plan)
        staged = {row['path']:(out, group) for row, out, group in changes}
        size_delta = 0
        with ExitStack() as rollback:
            for row in plan['rows']:
                current = row['path']
                old = checked_index(row) if plan['batch'] else raw
                if current not in staged:
                    continue
                out, group = staged[current]
                target = current.parent/group
                size_delta -= len(old)
                if os.path.lexists(target):
                    raise ValueError(STALE)
                page = out.parent/'publish.html'
                backup = out.parent/'previous.html'
                if plan['batch']:
                    backup.write_bytes(old)
                (out/'index.html').rename(page)
                out.rename(target)
                try:
                    os.replace(page, current)
                except BaseException:
                    target.rename(out)
                    raise
                if plan['batch']:
                    rollback.callback(_restore, backup, current, target, out)
            if plan['batch']:
                counts = {quote(r['path'].parent.name).encode(): str(r['manifest']['count']).encode()
                          for r in plan['rows']}
                directory = changes[0][1].parent/'directory.html'
                updated = LINK.sub(lambda m:m[1] + counts[m[2]] + m[3], raw)
                size_delta += directory.write_bytes(updated) - len(raw)
                os.replace(directory, entry)
            rollback.pop_all()
        return size_delta


def _restore(backup, current, target, out):
    os.replace(backup, current)
    target.rename(out)
