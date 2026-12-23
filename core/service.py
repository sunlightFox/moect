import copy
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
import base64
from calendar import monthrange
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime
from pathlib import Path
from dataclasses import dataclass
from functools import cached_property

from .data import Archive, validate_root
from .demo import DemoArchive
from .exporting import FORMATS, export_index, export_session, clean, export_folder_name, safe_name, unused_folder
from .sqlite_export import arrange_sqlite_media, merge_sqlite_exports
from .avatars import AvatarStore, image_type, avatar_host, snapshot_avatar
from .media_codec import is_flac_message
from .resources import BatchMediaIndex
from .version import VERSION,APP_NAME,TUTORIAL_REVISION
from .paths import app_data_root, atomic_write_bytes
from .config_file import ConfigFile
from .export_options import export_preferences,is_system_message
from .themes import ACCENT_IDS,palette,accent_choices
from .archive_packaging import archive_files, public_options, update_options, export_options, package_folder, folder_sizes
from .diagnostics import ConnectionProblem, environment
from .streaming import run_export_workers
from . import incremental, storage
from . import bookkeeping as bk
from . import scheduler as bk_scheduler
from . import server_auto
from .api_server import ApiServer, lan_ip
from wx4 import WECHAT_TIME_ZONE
from wx4.forward import build_forward
from wx4.reader import Wx4Data

SORT_FIELDS=('frequentExport','name','memberCount','id','lastActivity','exportedCount')


def _bk_jpeg_data_url(url):
    """Re-encode an image data URL as JPEG: some model endpoints silently
    ignore webp/gif/bmp parts, which reads as "no image attached"."""
    try:
        import base64 as _b64
        import io as _io
        from PIL import Image as _Image
        blob = _b64.b64decode(url.split(',', 1)[1])
        with _Image.open(_io.BytesIO(blob)) as image:
            image.seek(0)
            if max(image.size) > 1280:
                image.thumbnail((1280, 1280))
            output = _io.BytesIO()
            image.convert('RGB').save(output, format='JPEG', quality=80)
        return ('data:image/jpeg;base64,' +
                _b64.b64encode(output.getvalue()).decode('ascii'))
    except Exception:
        return None


@dataclass(frozen=True)
class SessionSnapshot:
    root: str
    names: dict[str, str]
    avatar_sources: tuple
    avatar_urls: dict[str, str]

    @cached_property
    def by_table(self):
        return {Wx4Data.msg_table_for(uid):uid for uid in self.names}

    def resolve(self, uid):
        # The same message table may have a known contact ID in only one snapshot.
        return uid if uid in self.names else self.by_table.get(Wx4Data.msg_table_for(uid), uid)


@dataclass(frozen=True)
class MomentPage:
    query: tuple
    owner: str
    index: tuple
    names: dict[str, str]
    result: dict


def check_request_size(action, payload):
    # Selection lists are checked against the active snapshot by the corresponding service.
    if action in ('export', 'set_sessions_hidden'):
        unbounded = ('sessions',)
    elif action == 'export_account' and payload.get('kind') in ('moments','favorites'):
        unbounded = ('ids', 'exclude_ids')
    else:
        unbounded = ()
    if unbounded:
        payload = {key:value for key,value in payload.items() if key not in unbounded}
    if len(json.dumps(payload)) > 100000:
        raise ValueError('请求过大')


def session_sort(value):
    if not isinstance(value,dict) or value.get('field') not in SORT_FIELDS or value.get('order') not in ('asc','desc'):
        raise ValueError('会话排序选项无效')
    return {'field':value['field'],'order':value['order']}


def library_path_key(library):
    if not library:
        return None
    if library.get('demo'):
        return 'demo'
    account = library.get('account_dir')
    path = account or library.get('root')
    if not isinstance(path, str) or not path:
        return None
    scope = 'account' if account else 'archive'
    normalized = os.path.normcase(os.path.abspath(path))
    return hashlib.sha256(f'{scope}\0{normalized}'.encode('utf-8')).hexdigest()


def session_scope(library):
    # A refresh creates a new folder. Prefer the account, then the local archive identity.
    return incremental.owner(library or {}) or library_path_key(library)


def export_selection_key(library):
    path = library_path_key(library)
    if not path or library.get('demo'):
        return path
    identity = incremental.owner(library) or library.get('backup_id')
    return hashlib.sha256(f'{path}\0{identity}'.encode()).hexdigest() if identity else None


def backup_id(data):
    # Unidentified local imports can be replaced in-place. Use already loaded
    # contacts and file metadata, never the bodies of messages or attachments.
    digest = hashlib.sha256()
    for uid in sorted(data.contacts):
        digest.update(uid.encode() + b'\0')
    for rel, con in sorted(data._conns.items()):
        if con in data.msg_dbs or Path(rel).name in ('session.db', 'contact.db'):
            path = Path(data.root) / rel
            for file in (path, path.with_name(path.name + '-wal')):
                if file.is_file():
                    info = file.stat()
                    digest.update(f'{file.name}\0{info.st_size}:{info.st_mtime_ns}\0'.encode())
    return digest.hexdigest()


SESSION_PREFERENCES = {'hidden_sessions':session_scope, 'last_export_selections':export_selection_key}


def task_category(task):
    category=task.get('category') or task.get('format')
    if category in ('moments','stickers','favorites'):return category
    return 'sessions' if task.get('kind') in ('export','connect') else 'other'


class Cancelled(Exception):
    pass


class BkJobBusy(ValueError):
    """A background recognition job is running and does not cover the
    requested work, so the request was NOT started (and its old bills
    were NOT cleared).  Distinct from already_running, which means the
    running job already does exactly this work."""


def atomic_json(path, data):
    atomic_write_bytes(path, json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8'))


def options_from(payload):
    result = {'query': str(payload.get('query', '')).strip(), 'kind': payload.get('kind', 'all')}
    result.update(export_preferences(payload))
    if result['kind'] not in ('all','text','image','voice','video','file','link','system'):
        raise ValueError('消息类型不受支持')
    start = payload.get('start')
    if payload.get('timeRange') == 'recent':
        today = datetime.now(WECHAT_TIME_ZONE).date()
        year, month = divmod(today.year * 12 + today.month - 1 - 3, 12)
        month += 1
        start = today.replace(year=year, month=month, day=min(today.day, monthrange(year, month)[1])).isoformat()
    for key, value, tail in [('start', start, 'T00:00:00'), ('end', payload.get('end'), 'T23:59:59')]:
        if value:
            value=str(value)
            normalized=value[:16]+(':00' if key=='start' else ':59') if 'T' in value else value[:10]+tail
            result[key] = int(datetime.fromisoformat(normalized).replace(
                tzinfo=WECHAT_TIME_ZONE).timestamp())
    # Keep the inclusive bounds used by existing archives, including fractional seconds.
    if 'end' in result:
        result['end'] = math.nextafter(result['end'] + 1, -math.inf)
    if result.get('start', 0) > result.get('end', 10**12):
        raise ValueError('开始日期不能晚于结束日期')
    return result


class Service:
    def __init__(self, assets, root=None, desktop=False):
        self.assets = Path(assets)
        self.root = Path(root) if root else app_data_root()
        self.root.mkdir(parents=True, exist_ok=True)
        self.config_path = self.root/'config.json'
        self._config_file = ConfigFile(self.config_path, desktop)
        try:
            self._initialize(self._config_file.load(), desktop)
        except BaseException:
            self._config_file.close()
            raise

    def _initialize(self, saved, desktop=False):
        self.lock = threading.RLock()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='archive-jobs')
        self.events = {}
        self.accounts = {}
        self._moments_preview_cache={}
        self._session_snapshot = None
        self._library_epoch = 0
        self._incremental = {}
        self._storage_epoch = 0
        self._startup_reconnect_done = False
        self._startup_reconnect_result = None
        self._updating=False
        self._closed=False
        self._maintenance=False
        self._cache_readers=0
        self._storage_timer=None
        self.config = {'theme':'light', 'accent':'violet', 'export_dir': str(Path.home()/'Documents'/APP_NAME/'exports'),
                       'library': None, 'tasks': []}
        self.config.update(saved)
        if self.config.get('theme') not in ('light', 'dark'):
            self.config['theme'] = 'light'
        if not isinstance(self.config.get('export_dir'), str) or not self.config['export_dir']:
            self.config['export_dir'] = str(Path.home()/'Documents'/APP_NAME/'exports')
        tasks = self.config.get('tasks')
        self.config['tasks'] = [task for task in tasks if isinstance(task, dict)
                                and all(isinstance(task.get(key), str) for key in ('id', 'kind', 'status'))] if isinstance(tasks, list) else []
        for field in SESSION_PREFERENCES:
            selections = self.config.get(field)
            self.config[field] = {
                key: list(dict.fromkeys(uid for uid in values if isinstance(uid, str) and uid))
                for key, values in selections.items() if isinstance(values, list)
            } if isinstance(selections, dict) else {}
        library = self.config.get('library')
        if not isinstance(library, dict) or not any(isinstance(library.get(key), str) for key in ('root', 'account_dir')):
            self.config['library'] = None
        else:
            if not isinstance(library.get('root'), str):
                library['root'] = ''
            if not isinstance(library.get('name'), str):
                library['name'] = Path(library['root']).name or '本地归档'
            if not isinstance(library.get('profile'), dict):
                library['profile'] = {}
            for field in ('wxid','account_dir','assets_root','media_dir','assets_revision','media_revision','finder_account','backup_id'):
                if field in library and not isinstance(library[field], str):
                    library.pop(field)
            for field in ('wxid','name'):
                if not isinstance(library['profile'].get(field), str):
                    library['profile'].pop(field, None)
            # Upgrade a known live account only. A path-only import could now belong to someone else.
            if library.get('account_dir') and incremental.owner(library):
                previous = self.config['last_export_selections']
                old = library_path_key(library)
                if old in previous:
                    previous.setdefault(export_selection_key(library), previous.pop(old))
        if not isinstance(self.config.get('storage_dir'), str):
            self.config.pop('storage_dir', None)
        history = self.config.get('storage_history')
        self.config['storage_history'] = [path for path in history if isinstance(path, str) and path] if isinstance(history, list) else []
        self._storage_history_pending = bool(self.config['storage_history'])
        if not storage.valid_limit(self.config.get('storage_limit_gb')):
            self.config['storage_limit_gb'] = 0
        self._startup_storage_limit = self.config['storage_limit_gb']
        legacy_export=str(Path.home()/'Documents'/'WeChatExporter'/'exports')
        if os.path.normcase(os.path.normpath(self.config['export_dir']))==os.path.normcase(os.path.normpath(legacy_export)):
            self.config['export_dir']=str(Path.home()/'Documents'/APP_NAME/'exports')
        for task in self.config['tasks']:
            # Recover usable task history without letting one broken entry block startup.
            if 'files' in task:
                files = task['files']
                if not isinstance(files, list) or not all(isinstance(f, dict) and isinstance(f.get('name'), str)
                                                          and isinstance(f.get('path'), str) for f in files):
                    task.pop('files')
                    task.pop('incremental', None)
            if 'folder' in task and not isinstance(task['folder'], str):
                task.pop('folder')
            if 'session_progress' in task:
                rows = task['session_progress']
                task['session_progress'] = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
            if not isinstance(task.get('finished_at', 0), (int,float)):
                task.pop('finished_at')
            if task['status'] in ('queued','running'):
                task.update(status='interrupted', detail='上次运行已中断，请重新创建任务。')
        self.library = self.config.get('library')
        if not isinstance(self.config.get('storage_id'), str) or not self.config['storage_id']:
            self.config['storage_id'] = uuid.uuid4().hex
        self.storage_root = self.root.resolve()
        self.storage_warning = ''
        try:
            configured_root = self.config.get('storage_dir')
            if configured_root:
                self.storage_root = storage.managed_root(self, Path(configured_root).absolute())
        except (OSError, ValueError):
            self.storage_warning = '设置的缓存目录暂不可用，请连接原磁盘后再使用缓存或迁移。'
        self._demo_previous = None
        try:self.config['session_sort']=session_sort(self.config.get('session_sort'))
        except ValueError:self.config['session_sort']={'field':'lastActivity','order':'desc'}
        if not isinstance(self.config.get('accent'),str) or self.config['accent'] not in ACCENT_IDS:self.config['accent']='violet'
        self.config['image_recovery_skip_help']=self.config.get('image_recovery_skip_help') is True
        self.config['storage_limit_help_hidden']=self.config.get('storage_limit_help_hidden') is True
        self.config['moments_timeline_help_hidden']=self.config.get('moments_timeline_help_hidden') is True
        self.config['favorites_help_hidden']=self.config.get('favorites_help_hidden') is True
        seen=self.config.get('tutorials_seen')
        self.config['tutorials_seen']={kind:seen.get(kind,'') if isinstance(seen,dict) and isinstance(seen.get(kind),str) else ''
                                      for kind in ('app','moments','stickers','favorites')}
        self.config.pop('asset_tutorials',None)
        self.config.pop('app_onboarding_seen',None)
        # Capture before the frontend marks the tutorial as shown. The first
        # process must stay manual even after closing/reloading its tutorial.
        self._startup_reconnect_allowed = self.config['tutorials_seen']['app']==TUTORIAL_REVISION
        self.config['bookkeeping']=bk.normalize_state(self.config.get('bookkeeping'))
        self._recover_interrupted_recognition()
        self._api_history_save_timer=None
        bk.API_HISTORY_SINK=self._record_api_history
        self._api_server=None
        self._api_server_error=''
        self._sync_api_server()
        self._bk_parse_lock = threading.Lock()
        self._server_auto_lock = threading.Lock()
        self._server_auto_thread = None
        self._bk_progress = {}
        self._bk_jobs = {}
        self._bk_jobs_lock = threading.Lock()
        self._scheduler_stop = threading.Event()
        self._scheduler_thread = None
        if desktop:
            # Daily 21:30 parse / 03:00 clear; desktop app only, so
            # tests and tooling never trigger a real parse or clear.
            self._scheduler_thread = threading.Thread(
                target=self._scheduler_loop, name='bookkeeping-scheduler',
                daemon=True)
            self._scheduler_thread.start()
        if not isinstance(self.config.get('wechat_data_dir'),str) or not self.config['wechat_data_dir'].strip():
            self.config['wechat_data_dir']=''
        from .online import OnlineChannel
        self.online=OnlineChannel(self)
        if self._startup_storage_limit or self._storage_history_pending:
            self._schedule_storage_check(10)

    def appearance(self):return palette(self.config['theme'],self.config['accent'])

    def export_theme(self):
        with self.lock:return {'mode':self.config['theme'],'accent':self.config['accent']}

    def save(self, reconcile=True):
        with self.lock:
            if reconcile and self.config.get('bookkeeping'):
                bk.reconcile_supplier_bills(self.config['bookkeeping'])
            finished = [t for t in self.config['tasks'] if t['status'] not in ('queued', 'running')]
            if len(finished) > 80:
                finished.sort(key=lambda t: t.get('finished_at', 0))
            keep = {t['id'] for t in finished[-80:]}
            tasks = [t for t in self.config['tasks'] if t['status'] in ('queued', 'running') or t['id'] in keep]
            self._config_file.save(atomic_json, {**self.config, 'tasks': tasks}, self._closed)
            self.config['tasks'] = tasks
            tracked = {t['id'] for t in self.config['tasks']}
            self.events = {key: event for key, event in self.events.items() if key in tracked}

    def archive(self, library=None, *, identity_from=None):
        with self.lock:
            lib = library or self.library
            snapshot = self._session_snapshot
            cache_root = self.storage_root
        if not lib:
            raise ValueError('请先连接微信、打开备份，或进入演示模式。')
        if not lib.get('demo') and not lib.get('root'):
            raise ValueError('聊天快照不可用，请重新连接微信。')
        if lib.get('demo'):
            return DemoArchive()
        ids = snapshot.names.keys() if snapshot and snapshot.root == lib['root'] else None
        return Archive(lib, cache_root=cache_root, identity_from=identity_from, session_ids=ids)

    @contextmanager
    def cache_access(self):
        with self.lock:
            if self._closed or self._updating:
                raise ValueError('软件正在退出或准备更新，请稍候。')
            if self._maintenance:
                raise ValueError('正在管理缓存，请稍后读取资源。')
            self._cache_readers += 1
        try:
            yield
        finally:
            with self.lock:
                self._cache_readers -= 1

    @contextmanager
    def read_archive(self, library=None):
        with self.cache_access():
            archive = self.archive(library)
            try:
                yield archive
            finally:
                archive.close()

    def avatar(self,url):
        with self.cache_access():
            if not isinstance(url,str) or len(url)>4096:return {'url':''}
            with self.lock:
                library = self.library or {}
                snapshot = self._session_snapshot
            root = library.get('root')
            cache = AvatarStore(None, self.storage_root/'avatar-cache',
                                Path(root).parent/'avatar-cache' if root and not library.get('demo') else None)
            if url.startswith('moect-avatar:'):
                from urllib.parse import unquote
                if not root or library.get('demo'):return {'url':''}
                identity=hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:16]
                prefix='moect-avatar:'+identity+':'
                if not url.startswith(prefix):return {'url':''}
                username = unquote(url[len(prefix):])
                if snapshot and snapshot.root == root and username in snapshot.avatar_urls:
                    blob = snapshot_avatar(snapshot.avatar_sources, username)
                    if not blob:
                        blob = cache.url_blob(snapshot.avatar_urls[username], download=True)
                else:
                    with self.read_archive(library) as archive:
                        blob = archive.avatars.blob(username, download=True)
            else:
                if not avatar_host(url):return {'url':''}
                blob = cache.url_blob(url, download=True)
            return {'url':'data:'+image_type(blob)[1]+';base64,'+base64.b64encode(blob).decode() if blob else ''}

    def _assets_revision(self, expected=None):
        # Under self.lock. Image recovery changes previews, not which records are selected.
        revision = f"{self._library_epoch}:{(self.library or {}).get('assets_revision','')}"
        if expected is not None and expected != revision:
            raise ValueError('账号或资源快照已更换，请重新选择。')
        return revision

    def state(self):
        with self.lock:
            lib = self.library
            scope = session_scope(lib)
            hidden = self.config['hidden_sessions']
            return {'version':VERSION, 'theme':self.config['theme'],
                    'online':self.online.status(),
                    'session_sort':dict(self.config['session_sort']),
                    'session_scope':scope, 'hidden_session_count':len(hidden.get(scope, ())),
                    'hide_help_seen':scope in hidden,
                    'last_export_available':any(self._previous_sessions(scope)),
                    'accent':self.config['accent'],'accents':accent_choices(),'appearance':self.appearance(),
                    'export_dir':self.config['export_dir'],
                    'wechat_data_dir':self.config.get('wechat_data_dir',''),
                    'archive_options':public_options(self.config.get('archive_options')),
                    'image_recovery_skip_help':self.config['image_recovery_skip_help'],
                    'storage_dir':str(self.storage_root),'storage_warning':self.storage_warning,'storage_busy':self._maintenance,
                    'storage_limit_gb':self.config['storage_limit_gb'],
                    'storage_limit_help_hidden':self.config['storage_limit_help_hidden'],
                    'moments_timeline_help_hidden':self.config['moments_timeline_help_hidden'],
                    'favorites_help_hidden':self.config['favorites_help_hidden'],
                    'library':dict(name=lib.get('profile',{}).get('name') or lib['name'],
                                   profile=lib.get('profile',{}),demo=lib.get('demo', False),
                                   live=bool(lib.get('account_dir')),assets_revision=self._assets_revision(),
                                   data_revision=hashlib.sha256((lib.get('root','')+lib.get('assets_revision','')+lib.get('media_revision','')).encode()).hexdigest()[:16],
                                   imported_at=lib.get('imported_at','')) if lib else None,
                    'tasks': [self.public_task(t) for t in reversed(self.config['tasks'])]}

    def _previous_sessions(self, scope):
        previous = self.config['last_export_selections'].get(export_selection_key(self.library), ())
        hidden = self.config['hidden_sessions'].get(scope)
        if not previous or not hidden:
            return iter(previous)
        excluded = set(hidden)
        return (uid for uid in previous if uid not in excluded)

    def last_export_sessions(self):
        with self.lock:
            return list(self._previous_sessions(session_scope(self.library)))

    def relocate_session_preferences(self, previous):
        for field, identify in SESSION_PREFERENCES.items():
            before, after = identify(previous), identify(self.config.get('library'))
            saved = self.config[field]
            if before in saved and after and after != before:
                updated = saved.copy()
                updated[after] = updated.pop(before)
                self.config[field] = updated
            if field == 'hidden_sessions' and before and after and before != after:
                self.config['tasks'] = [dict(t, session_scope=after) if t.get('session_scope') == before else t
                                        for t in self.config['tasks']]

    def _hidden_for(self, scope, requested):
        hidden = self.config['hidden_sessions'].get(scope, ())
        if not hidden or self._session_snapshot:
            return hidden
        # A preview or export can arrive before the new list has loaded.
        tables = {Wx4Data.msg_table_for(uid) for uid in hidden}
        return [uid for uid in requested if Wx4Data.msg_table_for(uid) in tables]

    @staticmethod
    def public_task(t):
        result={k:v for k,v in t.items() if k not in ('folder','files','session_progress','session_scope','finished_at')}
        if t.get('session_progress'):
            result['has_session_progress'] = True
        result['category']=task_category(t)
        files=t.get('files') or []
        if files:
            result['title']='、'.join(f['name'] for f in files)
            result.setdefault('format',files[0].get('format',''))
            result.setdefault('start_time',files[0].get('start_time'))
            result.setdefault('end_time',files[-1].get('end_time'))
        return result

    def session_stats(self, scope):
        # Compute on demand from retained successful tasks, never from display names.
        result = {}
        with self.lock:
            if not scope or scope != session_scope(self.library):
                return result
            for task in self.config['tasks']:
                if task.get('session_scope') != scope or task['status'] != 'completed':
                    continue
                for row in task.get('session_progress') or (task,):
                    uid = row.get('session')
                    if not uid or row.get('status') != 'completed':
                        continue
                    if self._session_snapshot:
                        uid = self._session_snapshot.resolve(uid)
                    key = ('group:' if uid.endswith('@chatroom') else 'friend:') + uid
                    stats = result.setdefault(key, dict(exportedMessageCount=0, successfulExportCount=0, lastSuccessfulExportAt=0))
                    stats['exportedMessageCount'] += row.get('added', row.get('count', 0))
                    stats['successfulExportCount'] += 1
                    stats['lastSuccessfulExportAt'] = max(stats['lastSuccessfulExportAt'], task.get('finished_at', 0))
        return result

    def task_session_progress(self, payload):
        job_id = payload.get('id')
        offset = payload.get('offset', 0)
        if not isinstance(job_id, str) or type(offset) is not int or offset < 0:
            raise ValueError('批量任务分页参数无效')
        limit = 40
        with self.lock:
            task = next((t for t in self.config['tasks'] if t['id'] == job_id), {})
            saved = task.get('session_progress')
            rows = saved if isinstance(saved, list) else []
            result = []
            parent_status = task.get('status')
            for row in rows[offset:offset+limit]:
                if not isinstance(row, dict):
                    continue
                item = dict(row)
                item.pop('session',None)
                if parent_status in ('failed', 'cancelled', 'interrupted'):
                    if item.get('status') == 'completed':
                        item['status'] = 'discarded'
                    elif item.get('status') in ('queued', 'running'):
                        item['status'] = 'interrupted' if parent_status == 'failed' else parent_status
                result.append(item)
        return {'rows':result, 'total':len(rows), 'limit':limit}

    def hydrate_profile(self,archive,lib):
        if isinstance(archive,Archive):
            profile = archive.profile()
            anonymous = not profile['wxid'] and not lib.get('finder_account')
            identity = backup_id(archive.data) if anonymous else None
            with self.lock:
                lib.update(profile=profile, wxid=profile['wxid'], name=profile['name'])
                if anonymous:
                    lib['backup_id'] = identity

    def _new_job(self, kind, title, *, packaging=None, **fields):
        with self.lock:
            if self._closed:raise ValueError('软件正在退出，请稍候。')
            if self._maintenance and kind not in ('storage_migrate', 'storage_cleanup'):
                raise ValueError('正在整理缓存位置，请等待存储任务完成。')
            if self.storage_warning and kind in ('connect', 'export', 'refresh_assets', 'recover_images'):
                raise ValueError(self.storage_warning)
            if self._updating:raise ValueError('正在准备软件更新，请稍候。')
            if kind != 'export' and sum(t['kind'] != 'export' and t['status'] in ('queued','running') for t in self.config['tasks']) >= 10:
                raise ValueError('任务队列已满，请等待当前任务完成。')
            job = dict(id=uuid.uuid4().hex, kind=kind, title=title, status='queued', progress=0,
                       detail='等待处理', count=0, created_at=datetime.now().strftime('%Y-%m-%d %H:%M'),
                       demo=bool(self.library and self.library.get('demo')))
            job.update(fields)
            self.config['tasks'].append(job)
            self.events[job['id']] = threading.Event()
            if packaging is not None:
                previous = self.config.get('archive_options')
                self.config['archive_options'] = packaging
            try:
                self.save()
            except BaseException:
                self.config['tasks'].remove(job)
                self.events.pop(job['id'], None)
                if packaging is not None:
                    self.config['archive_options'] = previous
                raise
        return job

    def _submit_jobs(self, jobs):
        with self.lock:
            try:
                if self._closed:
                    raise RuntimeError('Service is closed')
                for job, work in jobs:
                    self.pool.submit(self._run, job, work)
            except RuntimeError as error:
                for job, _ in jobs:
                    self.events[job['id']].set()
                    job.update(status='cancelled', detail='任务未能进入处理队列，请重新创建。')
                    if job['kind'] in ('storage_migrate', 'storage_cleanup'):
                        self._maintenance = False
                self.save()
                raise ValueError('软件正在退出或任务队列暂不可用，请重新打开后重试。') from error

    def _run_export_batch(self, count, export_one, check, on_wait):
        return run_export_workers(range(count), export_one, check, on_wait)

    def _update(self, job, **values):
        with self.lock:
            if 'kind' in job and values.get('status') in ('completed','failed','cancelled'):
                job['finished_at'] = time.time_ns()//1_000_000
            job.update(values)

    def _check(self, job):
        event = self.events.get(job['id'])
        if self._closed or event is None or event.is_set():
            raise Cancelled()

    def _run(self, job, fn):
        if job['status'] == 'cancelled':
            return  # Stopped and saved before this worker became available.
        storage_epoch = self._storage_epoch
        try:
            with self.lock:
                self._check(job)
                self._update(job, status='running', detail='正在准备…')
            fn()
            self._update(job, status='completed', progress=100)
        except Cancelled:
            if job['kind'] == 'storage_migrate' and storage_epoch != self._storage_epoch:
                self._update(job, status='completed', progress=100, detail='已切换到新位置，旧缓存清理已停止。')
            else:
                detail = {
                    'storage_migrate':'已取消缓存迁移，继续使用原位置。',
                    'storage_cleanup':'已停止缓存清理。',
                    'export':'任务已取消，未完成的导出已清理。',
                }.get(job['kind'], '任务已取消。')
                self._update(job, status='cancelled', detail=detail)
        except Exception as exc:
            # Do not return tracebacks, key values or chat content to the UI.
            message = str(exc)
            if len(message) > 240 or any(s in message for s in ('enc_key','Traceback')):
                message = '处理失败，请检查数据目录和微信登录状态后重试。'
            self._update(job, status='failed', detail=message or type(exc).__name__)
            if isinstance(exc, ConnectionProblem):
                self._update(job, error_code=exc.code, diagnostic={**job.get('diagnostic', {}), **exc.details})
            elif isinstance(exc, PermissionError):
                self._update(job, error_code='access_denied', detail='读取或写入被系统拒绝，请检查目录权限及安全软件拦截。诊断文件可用于进一步排查。')
            elif isinstance(exc, OSError):
                self._update(job, error_code='io_error')
        finally:
            if job['kind'] in ('storage_migrate', 'storage_cleanup'):
                with self.lock:self._maintenance=False
            try:
                self.save()
            except OSError:
                self._update(job, error_code='state_save_failed',
                             detail=job['detail'] + ' 任务记录保存失败，请检查数据目录权限与可用空间。')

    def demo(self):
        with self.lock:
            if self.library and self.library.get('demo'):return self.state()
            self._demo_previous=self.library
            self._invalidate_connections()
            self.library = dict(name='演示归档', demo=True, wxid='demo_me', root='', imported_at='虚构数据')
        return self.state()

    def return_from_demo(self):
        with self.lock:
            if self.library and self.library.get('demo'):
                self._invalidate_connections()
                self.library=self._demo_previous
                self._demo_previous=None
        return self.state()

    def _invalidate_connections(self):
        """Called under lock: a stale worker must never restore a signed-out account."""
        self._library_epoch += 1
        self._moments_preview_cache.clear()
        self._session_snapshot = None
        self._incremental = {}
        self._startup_reconnect_result = None
        cancelled = False
        for task in self.config['tasks']:
            if task['kind'] in ('connect','refresh_assets','recover_images') and task['status'] in ('queued','running'):
                cancelled |= self._cancel_task(task)
        if cancelled:
            self.save()

    def _switch_archive(self, library):
        # Under self.lock. Do not expose a different account if saving the choice fails.
        previous = self.config['library']
        self.config['library'] = library
        try:
            self.save()
        except BaseException:
            self.config['library'] = previous
            raise
        self.library = library
        self._demo_previous = None
        self._invalidate_connections()

    def logout(self):
        with self.lock:
            self._switch_archive(None)
            self.accounts.clear()
        return self.state()

    def startup_reconnect(self):
        # WebView2 can reload its document while installing the native frame.
        # Make this operation once per process, rather than once per React mount.
        with self.lock:
            if self._startup_reconnect_done:return self._startup_reconnect_result or {'skipped':True}
            self._startup_reconnect_done=True
            if not self._startup_reconnect_allowed:return {'skipped':True}
            lib=self.library
            # A first installation, an imported backup, demo mode or an explicit
            # logout has no previously connected live account to refresh.
            if not lib or lib.get('demo') or not lib.get('account_dir'):
                return {'skipped':True}
            if any(t['kind']=='connect' and t['status'] in ('queued','running') for t in self.config['tasks']):
                return {'skipped':True}
            detected=self.detect()
            if not detected['running']:
                return {'notice':'请先打开并登录电脑微信，再连接并整理。'}
            wanted=os.path.normcase(os.path.abspath(lib['account_dir']))
            account_id=next((i for i,a in self.accounts.items()
                if os.path.normcase(os.path.abspath(a['path']))==wanted),None)
            # A manually selected data directory might be outside WeChat's
            # discovery roots. Reuse that exact directory, never another account.
            if not account_id and (Path(lib['account_dir'])/'db_storage').is_dir():
                account_id=self.add_storage(lib['account_dir'])['id']
            if not account_id:
                return {'notice':'未找到上次连接的微信数据目录，请重新选择账号。'}
            self._startup_reconnect_result=self.connect(account_id)
            return self._startup_reconnect_result

    def import_archive(self, path):
        with self.cache_access():
            epoch = self._library_epoch
            root = validate_root(path)
            lib = dict(name=Path(root).name or '本地归档', root=root, wxid='', imported_at=datetime.now().strftime('%Y-%m-%d %H:%M'))
            archive = self.archive(lib)
            try:
                if not archive.sessions():
                    raise ValueError('没有找到可浏览的会话。请检查备份是否完整。')
                self.hydrate_profile(archive,lib)
            finally:
                archive.close()
            with self.lock:
                if self._closed or epoch != self._library_epoch:
                    raise ValueError('数据来源已切换，请重新选择备份。')
                self._switch_archive(lib)
            return self.state()

    def reconnect(self, manual=True):
        """Explicit refresh always creates a fresh snapshot of this exact account."""
        with self.lock:
            lib=self.library
            if not lib:raise ValueError('请先连接微信。')
            if lib.get('demo') or not lib.get('account_dir'):return {'reload':True}
            if any(t['kind'] in ('connect','refresh_assets','recover_images') and t['status'] in ('queued','running') for t in self.config['tasks']):
                raise ValueError('正在连接或整理微信，请等待当前任务完成。')
            if not self.detect()['running']:raise ValueError('请先打开并登录电脑微信。')
            wanted=os.path.normcase(os.path.abspath(lib['account_dir']))
            account_id=next((i for i,a in self.accounts.items() if os.path.normcase(os.path.abspath(a['path']))==wanted),None)
            if not account_id:account_id=self.add_storage(lib['account_dir'])['id']
            return self.connect(account_id, manual=manual)

    def detect(self):
        from wx4 import key, paths
        found = paths.list_account_dirs(self.config.get('wechat_data_dir'))
        self.accounts = {hashlib.sha256(a['db_storage'].encode()).hexdigest()[:16]: a for a in found}
        def label(i,a):
            lib=self.library or {}
            profile=lib.get('profile',{}) if lib.get('account_dir')==a['path'] else {}
            return {'id':i,'name':profile.get('name') or '微信账号',
                    'wxid':profile.get('alias') or a['wxid'], 'avatar_url':profile.get('avatar_url',''),
                    'connected':bool(lib.get('account_dir') and os.path.normcase(os.path.abspath(lib['account_dir']))==os.path.normcase(os.path.abspath(a['path'])))}
        return {'running':bool(key.find_weixin_processes()),
                'accounts':[label(i,a) for i,a in self.accounts.items()]}

    def add_storage(self, directory):
        from wx4 import paths
        found = paths.selected_account_dirs(directory)
        accounts = []
        for account in found:
            token = hashlib.sha256(account['db_storage'].encode()).hexdigest()[:16]
            self.accounts[token] = account
            accounts.append({'id':token,'name':'微信账号','wxid':account['wxid']})
        return accounts[0] if len(accounts) == 1 else {'accounts': accounts}

    def connect(self, account_id, manual=True):
        with self.lock:
            if account_id not in self.accounts:
                raise ValueError('请重新检测并选择微信账号。')
            if any(t['kind']=='connect' and t['status'] in ('queued','running') for t in self.config['tasks']):
                raise ValueError('正在连接并整理微信，请等待当前任务完成。')
            account = dict(self.accounts[account_id])
            job = self._new_job('connect', '连接微信 · ' + account['dir_name'])
            job['demo'] = False
            epoch=self._library_epoch
        def check_connection():
            self._check(job)
            with self.lock:
                if epoch!=self._library_epoch:raise Cancelled()
        def work():
            from wx4 import key, decrypt
            check_connection()
            slot = self.storage_root/'archives'/account_id
            slot.mkdir(parents=True, exist_ok=True)
            keys_file = slot/'keys.json'
            self._update(job, progress=8, stage='keys', diagnostic=environment(key.find_weixin_processes()), detail='正在获取本机微信的读取凭据…')
            def key_progress(message):
                check_connection()
            ex = key.KeyExtractor(account['db_storage'], progress=key_progress,cancel=check_connection)
            ex.extract(save_to=str(keys_file))
            check_connection()
            keys = {k:v for k,v in key.load_keys(str(keys_file)).items() if not k.startswith('_')}
            if not keys:
                if not ex.db_files:
                    raise ConnectionProblem('所选账号目录没有可读取的微信 4.x 数据库，请检查数据位置和权限。', 'no_databases')
                denied = sum(bool(item.get('error')) for item in ex.stats.get('scan', []))
                if denied:
                    raise ConnectionProblem('检测到微信，但读取微信进程被拒绝。请以与微信相同的权限运行 Moect。', 'process_access_denied', {'denied_processes': denied})
                raise ConnectionProblem('未取得与所选数据库匹配的读取凭据。请确认登录账号与目录一致；当前微信版本也可能改变了凭据的内存布局，可导出诊断信息排查。恢复图片不会解决数据库连接问题。', 'no_matching_keys', {'database_count': len(ex.db_files)})
            destination = slot/('snapshot_'+job['id'][:12])
            self._update(job, progress=45, stage='snapshot', detail='正在创建本地聊天快照…')
            n = 0
            def dec_progress(message):
                nonlocal n
                check_connection(); n += 1
                self._update(job, progress=min(90, 45+int(45*n/max(1,len(keys)))), detail='正在整理聊天数据库…')
            try:
                res = decrypt.decrypt_all(keys, account['db_storage'], str(destination), progress=dec_progress,cancel=check_connection)
                check_connection()
                required = {'会话库': bool(list(destination.rglob('session.db'))), '消息库': bool(list(destination.rglob('message_*.db')))}
                missing = [name for name, present in required.items() if not present]
                if missing:
                    raise ConnectionProblem('连接后的快照缺少' + '、'.join(missing) + '。读取凭据可能不完整，或这些数据库未能复制解密；可导出诊断文件排查。',
                                            'snapshot_missing_databases', {'missing': missing, 'resolved_databases': len(keys),
                                            'failed_databases': len(res['failed']), 'skipped_databases': len(res.get('skipped', []))})
                try:
                    validate_root(destination)
                except ValueError as error:
                    raise ConnectionProblem('聊天快照未能通过数据库校验，请重新连接或导出诊断文件。',
                                            'snapshot_invalid', {'resolved_databases': len(keys), 'failed_databases': len(res['failed'])}) from error
                self._update(job, stage='load')
                lib = dict(name=account['dir_name'], root=str(destination), wxid=account['wxid'],
                           account_dir=account['path'], storage_root=str(self.storage_root), imported_at=datetime.now().strftime('%Y-%m-%d %H:%M'))
                archive = Archive(lib)
                try:
                    sessions = archive.sessions()
                    if not sessions: raise ValueError('快照中没有可用会话，请检查账号或重新同步。')
                    self.hydrate_profile(archive,lib)
                    self._update(job,title='连接微信 · '+lib['name'])
                finally: archive.close()
                failed = len(res['failed'])
                resolved={name.replace('\\','/') for name in keys}
                missing_media=sum(Path(item['rel']).name.startswith('media_') and item['rel'].replace('\\','/') not in resolved for item in ex.db_files)
                with self.lock:
                    check_connection()
                    self._library_epoch += 1
                    self._moments_preview_cache.clear()
                    self._session_snapshot = None
                    self._demo_previous = None
                    self.library = lib; self.config['library'] = lib
                    if bk.note_reconnect(self.config['bookkeeping'],
                                         manual=manual):
                        self.save()
                self._update(job, diagnostic={**job.get('diagnostic',{}),'media_databases_missing':missing_media},
                             detail='已连接，找到 %d 个会话%s%s' % (len(sessions), ('；%d 个数据库未能处理' % failed) if failed else '',
                                ('；%d 个语音数据库尚无可用读取凭据，部分语音可能缺失' % missing_media) if missing_media else ''))
            except BaseException:
                shutil.rmtree(destination, ignore_errors=True)
                raise
        self._submit_jobs([(job, work)])
        return {'job':job['id']}

    def sessions(self):
        with self.lock:
            lib, epoch = self.library, self._library_epoch
        with self.read_archive(lib) as archive:
            self.hydrate_profile(archive,lib)
            rows = archive.sessions()
            sources, urls = (), {}
            if isinstance(archive, Archive):
                sources = archive.avatars.snapshot_sources()
                urls = {row['username']: archive.data.avatar_of(row['username']) for row in rows
                        if row['avatar_url'].startswith('moect-avatar:')}
            # Keep the complete snapshot for archive validation and recovering hidden names.
            names = {row['username']:row.get('display') or row['username'] for row in rows}
            with self.lock:
                scope = session_scope(lib)
                if epoch != self._library_epoch or scope != session_scope(self.library):
                    return []
                snapshot = self._session_snapshot = SessionSnapshot(lib.get('root', ''), names, sources, urls)
                for field, identify in SESSION_PREFERENCES.items():
                    key = identify(lib)
                    ids = self.config[field].get(key)
                    if ids and any(uid not in names for uid in ids):
                        self.config[field][key] = list(dict.fromkeys(map(snapshot.resolve, ids)))
                hidden = set(self.config['hidden_sessions'].get(scope, ()))
            return [row for row in rows if row['username'] not in hidden] if hidden else rows

    def _check_session_scope(self, expected=None, session=None):
        # Under self.lock. The same conversation ID may exist in several accounts.
        scope = session_scope(self.library)
        if expected is not None and expected != scope:
            raise ValueError('当前账号已更换，请重新选择会话。')
        if session and self._session_snapshot:
            session = self._session_snapshot.resolve(session)
        if session and session in self._hidden_for(scope, (session,)):
            raise ValueError('会话已隐藏，请先在设置的隐藏列表中恢复。')
        return scope

    def hidden_sessions(self, expected_scope=None):
        with self.lock:
            scope = self._check_session_scope(expected_scope)
            stored = self.config['hidden_sessions'].get(scope, ())
            names = self._session_snapshot.names if self._session_snapshot else {}
            return [dict(username=uid, display=names.get(uid) or uid, missing=uid not in names) for uid in stored]

    def set_sessions_hidden(self, payload):
        ids, hide = payload.get('sessions'), payload.get('hidden')
        if (type(hide) is not bool or not isinstance(ids, list) or not ids
                or not all(isinstance(uid, str) and uid for uid in ids)):
            raise ValueError('请先选择会话。')
        with self.lock:
            scope = self._check_session_scope(payload.get('scope') or '')
            saved = self.config['hidden_sessions']
            current = saved.get(scope, ())
            selected = set(ids)
            if hide:
                if not self._session_snapshot or not selected.issubset(self._session_snapshot.names):
                    raise ValueError('会话列表已变化，请刷新后重新选择。')
                updated = list(dict.fromkeys([*current, *ids]))
            else:
                if not selected.issubset(current):
                    raise ValueError('隐藏列表已变化，请重新打开。')
                updated = [uid for uid in current if uid not in selected]
            # An empty saved list also remembers that this account has seen the introduction.
            self.config['hidden_sessions'] = {**saved, scope: updated}
            try:
                self.save()
            except BaseException:
                self.config['hidden_sessions'] = saved
                raise
            return self.state()

    @contextmanager
    def _read_session(self, session, scope):
        with self.lock:
            library, epoch = self.library, self._library_epoch
            scope = self._check_session_scope(scope, session)
        with self.read_archive(library) as archive:
            if not archive.has_session(session):
                raise ValueError('会话不存在')
            yield archive, scope
        with self.lock:
            if epoch != self._library_epoch:
                raise ValueError('聊天快照已更新，请重新预览。')
            self._check_session_scope(scope, session)

    def messages(self, payload):
        session = payload.get('session', '')
        with self._read_session(session, payload.get('scope')) as (archive, _):
            before=payload.get('before')
            if before is not None and (not isinstance(before,list) or len(before)!=3 or not all(isinstance(x,(int,float)) for x in before)):
                raise ValueError('分页参数无效')
            options = options_from(payload)
            # Session display is never filtered by the clear watermark:
            # after a reconnect the rebuilt snapshot shows customer /
            # supplier messages exactly like ordinary sessions.  The
            # watermark only gates recognition (see _analyze_contact).
            # Customer/supplier detail passes start=end=bookkeeping
            # day, so only that day's messages load there.
            limit = max(1, min(int(payload.get('limit') or 60), 1000))
            return archive.page(session, options, before=before, limit=limit)

    def qce_preview(self,payload):
        session=(payload.get('peer') or {}).get('peerUid','')
        page=max(1,min(int(payload.get('page',1)),10000000))
        limit=max(1,min(int(payload.get('limit',50)),200))
        flt=payload.get('filter') or {}
        options={'query':str(flt.get('query','')).strip(),'kind':'all'}
        if flt.get('startTime'): options['start'] = int(flt['startTime']) / 1000
        if flt.get('endTime'): options['end'] = math.nextafter((int(flt['endTime']) + 1) / 1000, -math.inf)
        with self._read_session(session, payload.get('scope')) as (archive, scope):
            if isinstance(archive,DemoArchive):
                rows=list(archive.messages(session,options,descending=True));total=len(rows)
                rows=rows[(page-1)*limit:page*limit]
            else:rows,total=archive.numbered_page(session,options,page,limit)
            result=[]
            avatars={}
            real = isinstance(archive, Archive)
            for m in rows:
                rich=dict(m.get('extra',{}))
                if real and (m.get('kind') in ('image', 'emoji', 'voice') or is_flac_message(m)):
                    rich['media'] = {'scope': scope, 'session': session, 'shard': m['shard'], 'local_id': m['local_id'],
                                     'server_id': str(m['server_id']), 'kind': m['kind']}
                if m.get('kind')=='chatrecord' and real:
                    rich['forward']=clean(build_forward(archive.data,m,limit=1500))
                sender=m['sender_wxid']
                if real and sender not in avatars:
                    avatars[sender]=archive.avatars.ui(sender)
                result.append(dict(msgId='%s_%s_%s'%(m['shard'],m['local_id'],m['server_id']),
                                   msgSeq=m['local_id'],msgTime=m['create_time'],
                                   senderUid=sender,senderUin='',
                                   senderAvatar=avatars.get(sender,''),
                                   isSystem=is_system_message(m),
                                   richContent=rich,
                                   elements=[{'textElement':{'content':m['text']}}],
                                   peerUin=session,chatType=2 if session.endswith('@chatroom') else 1,
                                   sendType=1 if m['is_sender'] else 0,subMsgType=0,
                                   sendMemberName=m['sender'],sendNickName=m['sender']))
            return dict(messages=result,totalCount=total,currentPage=page,totalPages=max(1,(total+limit-1)//limit),hasNext=page*limit<total,fetchedAt=datetime.now().isoformat())

    def preview_media(self, payload):
        from .media_preview import preview
        with self.lock:
            if payload.get('session'):
                self._check_session_scope(payload.get('scope'), payload['session'])
            if payload.get('kind') == 'moment_image':
                self._assets_revision(payload.get('assetsRevision'))
            if self.storage_warning:
                raise ValueError(self.storage_warning)
            library = dict(self.library or {})
            epoch = self._library_epoch
            if not library or library.get('demo'):
                raise ValueError('请先连接微信归档。')
        def check():
            with self.lock:
                if epoch != self._library_epoch or self._closed:
                    raise Cancelled()
        with self.read_archive(library) as archive:
            if payload.get('kind') == 'moment_image':
                from .account_exporting import local_moment_image
                result = local_moment_image(archive, library, payload, check)
            else:
                result = preview(archive, library, payload, self.storage_root/'previews', check)
            check()
            return result

    def _finish_export_files(self, job, result, staging, output, folder_name, packaging, password, source_bytes,
                             *, batch=False):
        self._check(job)
        check = lambda: self._check(job)
        files = list(archive_files(staging, check)) if packaging.get('zip') else None
        sizes = folder_sizes(staging, check, files=files)
        sizes.update(source_db_bytes=source_bytes, source_scope='account_databases')
        packed = output/('.partial_' + job['id'] + '.zip')
        try:
            if packaging.get('zip'):
                start = job['progress']
                package_folder(staging, packed, password, check,
                               lambda message: self._update(job, detail=message),
                               progress=lambda fraction: self._update(job, progress=int(start+(99-start)*fraction)),
                               root_name=folder_name if batch else None, files=files)
                with self.lock:
                    self._check(job)
                    target = unused_folder(output, folder_name, '.zip')
                    try:
                        os.rename(packed, target)
                    except FileExistsError:
                        target = output/(folder_name + '_' + job['id'] + '.zip')
                        os.rename(packed, target)
                result['path'] = str(target)
                folder = output
                sizes['archive_bytes'] = target.stat().st_size
            else:
                with self.lock:
                    self._check(job)
                    folder = unused_folder(output, folder_name)
                    os.rename(staging, folder)
                result['path'] = str(folder/Path(result['path']).relative_to(staging))
            return folder, sizes
        finally:
            packed.unlink(missing_ok=True)

    def cancel_incremental_preview(self, request):
        with self.lock:
            if request and request == self._incremental.get('request'):
                self._incremental = {}

    def preview_incremental(self, job_id=None, *, folder=None, request=None):
        with self.lock:
            library = dict(self.library or {})
            if not incremental.owner(library):
                raise ValueError('请先连接原账号，或打开包含账号信息的聊天快照。')
            if folder is None:
                task = next((t for t in self.config['tasks'] if t['id'] == job_id), None)
                if not task or not task.get('incremental'):
                    raise ValueError('请选择可增量更新的 HTML 归档。')
                folder = self.task_file(job_id).parent
            epoch = self._library_epoch
            token = uuid.uuid4().hex
            self._incremental = {'token':token, 'request':request}

        def check():
            if self._closed or epoch != self._library_epoch or self._incremental.get('token') != token:
                raise ValueError(incremental.STALE)

        with self.read_archive(library) as archive:
            entry = incremental.locate(folder)
            with self.lock:
                if any(t['status'] in ('queued','running') and t.get('folder') == str(entry.parent)
                       for t in self.config['tasks']):
                    raise ValueError('这份归档正在更新，请在任务记录中查看进度。')
            plan = incremental.inspect(entry, library, archive, check)
        result = incremental.preview(plan, token)
        with self.lock:
            check()
            self._incremental = dict(plan, token=token, epoch=epoch, request=request) if result['added'] else {}
        return result

    def start_incremental(self, token, direction='both'):
        # The browser can choose the direction, never a path or a session.
        with self.lock:
            plan = self._incremental
            if (not token or token != plan.get('token') or plan.get('epoch') != self._library_epoch
                    or direction not in ('before', 'after', 'both')):
                raise ValueError(incremental.STALE)
            self._incremental = {}
            library = dict(self.library or {})
            if incremental.owner(library) != plan['account']:
                raise ValueError(incremental.STALE)
            selected = incremental.selected(plan, direction)
            if not selected:
                raise ValueError('当前快照在所选范围内没有新增消息。')
            entry, batch = plan['path'], plan['batch']
            added = sum(row[direction] for row in selected)
            title = f'批量增量更新 · {len(selected)} 个会话' if batch else '增量更新 · ' + selected[0]['manifest']['name']
            children = [dict(name=row['manifest']['name'], session=row['manifest']['session'], status='queued', scanned=0, count=0, total=row[direction])
                        for row in selected]
            details = dict(session_progress=children) if batch else dict(session=selected[0]['manifest']['session'])
            job = self._new_job('export', title, format='html', session_total=len(selected),
                                folder=str(entry.parent), session_scope=plan['account'], **details)

        def check():
            self._check(job)
            if plan['epoch'] != self._library_epoch:
                raise ValueError(incremental.STALE)

        def work():
            check()
            self._update(job, progress=3, detail='正在核对历史消息…')
            written = 0
            media = identities = None

            def update_one(index):
                check()
                row = selected[index]
                previous = row['manifest']
                incremental.checked_index(row)
                child = children[index]
                self._update(child, status='running')
                session = dict(display=previous['name'], username=previous['session'])
                tracker = incremental.HtmlUpdate(plan['account'], previous, direction, row['before'])
                options = dict(previous['export_options'], format='html', _theme=previous['theme'], kind='all', query='')
                if direction == 'before' and 'end' in previous['filters']:
                    options['end'] = previous['filters']['end']
                last = 0.0

                def progress(_, count):
                    nonlocal last, written
                    if count == child['count']:
                        return
                    now = time.monotonic()
                    if count < child['total'] and now - last < 0.2:
                        return
                    last = now
                    with self.lock:
                        written += count - child['count']
                        child.update(scanned=count, count=count)
                        self._update(job, count=written, progress=min(88, 8 + 80*written//added),
                                     detail=f'正在补充消息 {written:,} / {added:,} 条…')

                folder = Path(temp)/str(index)
                folder.mkdir()
                with closing(self.archive(library, identity_from=identities)) as archive:
                    result = export_session(archive, session, options, folder, self.assets, lambda _: check(), check,
                                            scan_progress=progress, batch=batch, batch_media=media, html_update=tracker)
                if tracker.source.checkpoint() != row['source'].checkpoint(direction) or result['count'] != row[direction]:
                    raise ValueError(incremental.STALE)
                row['manifest'] = tracker.manifest
                self._update(child, status='completed')
                return row, Path(result['path']).parent, tracker.group

            with tempfile.TemporaryDirectory(dir=entry.parent, prefix='.moect-', ignore_cleanup_errors=True) as temp:
                if len(selected) > 1:
                    with self.read_archive(library) as shared, tempfile.TemporaryDirectory(prefix='moect-batch-media-') as scratch:
                        identities, media = shared.data, BatchMediaIndex(scratch)
                        order = sorted(range(len(selected)), key=lambda i:selected[i][direction], reverse=True)
                        changes = list(self._run_export_batch(len(order), lambda i:update_one(order[i]), check,
                                       lambda:self._update(job, detail='系统负载较高，等待可用资源…')))
                else:
                    changes = [update_one(0)]
                self._update(job, progress=92, detail='正在整理归档目录…')
                views = [row['manifest'] for row in plan['rows']]
                summary = Counter()
                for view in views:
                    summary.update(view['resource_summary'])
                count = sum(view['count'] for view in views)
                first = min(v['chunks'][0]['start_time'] for v in views if v['chunks'])
                last = max(v['chunks'][-1]['end_time'] for v in views if v['chunks'])
                result = dict(path=str(entry), format='html', count=count, resource_summary=dict(summary),
                              name=title, start_time=first, end_time=last)
                sizes = folder_sizes(entry.parent, check)
                incremental.recheck(plan, check)
                sizes.update(source_db_bytes=storage.source_database_bytes(library), source_scope='account_databases')
                with self.lock:
                    check()
                    sizes['bytes'] += incremental.publish(plan, changes)
                    for task in self.config['tasks']:
                        if task.get('incremental') and task.get('files') and task['files'][0]['path'] == str(entry):
                            task.pop('incremental', None)
                    self._update(job, files=[result], incremental=True, added=added,
                                 count=count, start_time=first, end_time=last, resource_summary=dict(summary),
                                 size_info=sizes, session_exported=len(selected),
                                 detail=f'已新增 {added:,} 条消息，归档共 {count:,} 条')

        self._submit_jobs([(job, work)])
        return {'job':job['id']}

    def export(self, payload):
        with self.lock:
            library = dict(self.library or {})
            scope = self._check_session_scope(payload.get('scope'))
            requested = payload.get('sessions') or []
            if not isinstance(requested, list) or any(not isinstance(value, str) for value in requested):
                raise ValueError('会话选择无效')
            hidden = self._hidden_for(scope, requested)
            epoch, storage_epoch = self._library_epoch, self._storage_epoch
        if not library: raise ValueError('请先连接数据')
        fmt=payload.get('format','html')
        if not isinstance(fmt,str) or fmt not in FORMATS: raise ValueError('不支持此格式')
        selection_key = export_selection_key(library)
        with self.read_archive(library) as archive:
            wanted = set(requested).difference(hidden)
            sessions=[s for s in archive.sessions() if s['username'] in wanted]
        if not sessions: raise ValueError('请先选择至少一个会话')
        options=options_from(payload); options.update(format=fmt,demo=library.get('demo',False),_theme=self.export_theme())
        packaging, password = export_options(self.config.get('archive_options'), payload)
        source_bytes = storage.source_database_bytes(library)
        count = len(sessions)
        batch = count > 1
        account = incremental.owner(library) if incremental.eligible(options, packaging) else None
        title = f'批量导出 · {count:,} 个会话' if batch else sessions[0]['display']
        if batch:
            folder_name = '批量导出_' + datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
        else:
            folder_name = export_folder_name(title, sessions[0]['username'])
        if options['demo']:
            folder_name += '_演示'
        with self.lock:
            if storage_epoch != self._storage_epoch:
                raise ValueError('缓存位置已更改，请重新提交导出。')
            if epoch != self._library_epoch or scope != session_scope(self.library):
                raise ValueError('账号或聊天快照已变化，请重新选择会话。')
            if not wanted.isdisjoint(self.config['hidden_sessions'].get(scope, ())):
                raise ValueError('部分会话已隐藏，请重新选择会话。')
            output=Path(self.config['export_dir']).resolve()
            children = [dict(name=s['display'], session=s['username'], status='queued', scanned=0, count=0, total=None)
                        for s in sessions] if batch else []
            details = dict(session_progress=children) if batch else dict(session=sessions[0]['username'])
            job = self._new_job('export', title, packaging=packaging, format=fmt, demo=options['demo'],
                                start_time=options.get('start'), end_time=options.get('end'), session_total=count, session_scope=scope, **details)

        def check():
            self._check(job)

        def work():
            staging = output/('.partial_' + job['id'])
            staging.mkdir(parents=True, exist_ok=False)
            active = {}
            finished = {}
            failures = {}
            finished_messages = 0
            finished_units = 0
            # Opening and finalizing even an empty export has a small fixed cost.
            session_overhead = 20 if batch else 0
            totals = {}
            total_units = 0
            batch_media = None
            batch_identities = None

            def show_progress(detail):
                with self.lock:
                    done = len(finished) + len(failures)
                    scanned_units = finished_units + sum(value[0] for value in active.values())
                    percent = 6 + 82 * scanned_units // total_units
                    written = finished_messages + sum(value[1] for value in active.values())
                    prefix = f'会话 {done:,} / {count:,} · ' if batch else ''
                    self._update(job, progress=max(job['progress'], percent), count=written, detail=prefix + detail)

            def export_one(index):
                nonlocal total_units
                check()
                session = sessions[index]
                name = session['display']
                child = staging/f'{index+1:04d} {safe_name(name)[:36].rstrip(" .")}' if batch else staging
                child.mkdir(exist_ok=not batch)

                def update(scanned, written, detail):
                    with self.lock:
                        scanned = min(scanned, totals[index])
                        active[index] = (scanned, written)
                        if batch:
                            children[index].update(scanned=scanned, count=written)
                            if scanned == totals[index]:
                                children[index]['detail'] = detail
                            else:
                                children[index].pop('detail', None)
                        show_progress((name + ' · ' if batch else '') + detail)

                def resource_status(detail):
                    with self.lock:
                        if batch:
                            children[index]['detail'] = detail
                        show_progress((name + ' · ' if batch else '') + detail)

                try:
                    if batch:
                        self._update(children[index], status='running')
                    with closing(self.archive(library, identity_from=batch_identities)) as archive:
                        check()
                        if not batch:
                            self._update(job, progress=2, detail='正在统计待扫描的消息…')
                            totals[index] = archive.message_count(session['username'], options, check)
                            total_units = max(1, totals[index])
                        total = totals[index]
                        update(0, 0, '正在导出消息和附件…')
                        last_update = 0.0

                        def scan_progress(scanned, written):
                            nonlocal last_update
                            if scanned == total:
                                update(scanned, written, f'扫描完成，正在写入 {written:,} 条消息…')
                                return
                            now = time.monotonic()
                            if now - last_update >= 0.2:
                                last_update = now
                                update(scanned, written, f'已处理 {scanned:,} / {total:,} 条，已导出 {written:,} 条')

                        record = export_session(archive, session, options, child, self.assets, lambda _: check(), check,
                                                status=resource_status, scan_progress=scan_progress, batch=batch,
                                                batch_media=batch_media, html_update=incremental.HtmlUpdate(account) if account else None)
                    return index, record
                except (ValueError, sqlite3.Error):
                    if not batch:
                        raise
                    if child.resolve().parent == staging:
                        shutil.rmtree(child)
                    return index, None

            try:
                with ExitStack() as handles:
                    if batch:
                        self._update(job, progress=2, detail='正在统计待扫描的消息…')
                        with self.read_archive(library) as archive:
                            for index, session in enumerate(sessions):
                                check()
                                try:
                                    totals[index] = archive.message_count(session['username'], options, check)
                                except (ValueError, sqlite3.Error):
                                    failures[index] = session['display']
                                    self._update(children[index], status='failed')
                                else:
                                    self._update(children[index], total=totals[index])
                            share_media = hasattr(archive, 'data')
                            if isinstance(archive, Archive):
                                batch_identities = archive.data
                        total_units = sum(totals.values()) + session_overhead * count
                        finished_units = session_overhead * len(failures)
                        if share_media and totals:
                            temporary = handles.enter_context(tempfile.TemporaryDirectory(prefix='moect-batch-media-'))
                            batch_media = BatchMediaIndex(temporary)
                        # Start large conversations early but keep the user's folder order.
                        order = sorted(totals, key=totals.__getitem__, reverse=True)
                        reports = handles.enter_context(closing(self._run_export_batch(
                            len(order), lambda position: export_one(order[position]), check,
                            lambda: show_progress('系统负载较高，等待可用资源…')))) if order else ()
                    else:
                        reports = (export_one(0),)
                    for index, record in reports:
                        with self.lock:
                            active.pop(index, None)
                            if batch:
                                children[index].pop('detail', None)
                            finished_units += totals[index] + session_overhead
                            if record is None:
                                failures[index] = sessions[index]['display']
                                if batch:
                                    children[index]['status'] = 'failed'
                            else:
                                finished[index] = record
                                finished_messages += record['count']
                                if batch:
                                    child_status = 'no_match' if fmt == 'sqlite' and not record['count'] else 'completed'
                                    children[index].update(status=child_status, scanned=totals[index], count=record['count'])
                            show_progress('正在整理会话…')
                check()
                if not finished:
                    raise ValueError('所选会话均未能导出，请重新连接并检查聊天快照。')
                exported_indices = sorted(index for index, record in finished.items()
                                          if fmt != 'sqlite' or record['count'])
                records = [finished[index] for index in exported_indices]
                if fmt == 'sqlite':
                    if not records:
                        raise ValueError('没有符合当前筛选条件的消息。')
                    if finished_messages > 5_000_000:
                        raise ValueError('超出 Chatlog Web 可导入的消息数量，请缩小导出范围。')
                    self._update(job, progress=90, detail='正在整理 SQLite 归档…')
                    if batch:
                        entry = merge_sqlite_exports(staging, records, check)
                        for record in finished.values():
                            check()
                            shutil.rmtree(Path(record['path']).parent)
                    else:
                        entry = Path(records[0]['path'])
                    arrange_sqlite_media(staging, check)
                    if entry.stat().st_size > 2 * 1024**3:
                        raise ValueError('超出 Chatlog Web 的单库 2 GiB 上限，请缩小导出范围。')
                else:
                    export_index(staging, records, demo=job['demo'], theme=options['_theme'], directory=batch,
                                 failures=[failures[index] for index in sorted(failures)])
                    entry = staging/'index.html'
                summary = records[0]
                if batch:
                    stats = Counter()
                    for record in records:
                        stats.update(record.get('resource_summary', {}))
                    starts = [record['start_time'] for record in records if record.get('start_time') is not None]
                    ends = [record['end_time'] for record in records if record.get('end_time') is not None]
                    summary = dict(name=title, path=str(entry), format=fmt, count=finished_messages,
                                   start_time=min(starts, default=None), end_time=max(ends, default=None),
                                   resource_summary=dict(stats))
                summary.pop('sqlite_session', None)
                self._update(job, progress=90, detail='正在整理导出文件…')
                folder, sizes = self._finish_export_files(job, summary, staging, output, folder_name, packaging,
                                                          password, source_bytes, batch=batch)
                detail = f'已保存 {len(records):,} 个会话，共 {finished_messages:,} 条消息'
                if len(finished) > len(records):
                    detail += f'，{len(finished)-len(records):,} 个会话无匹配消息'
                if failures:
                    detail += f'，{len(failures):,} 个会话未导出，详见' + ('会话进度' if fmt=='sqlite' else '会话目录')
                with self.lock:
                    if selection_key:
                        self.config['last_export_selections'][selection_key] = list(dict.fromkeys(
                            sessions[index]['username'] for index in exported_indices))
                    self._update(job, folder=str(folder), files=[summary], count=finished_messages,
                                 session_failed=len(failures), session_exported=len(records), incremental=bool(account),
                                 start_time=summary.get('start_time'), end_time=summary.get('end_time'),
                                 resource_summary=summary.get('resource_summary', {}), size_info=sizes,
                                 compressed=bool(packaging.get('zip')), encrypted=bool(packaging.get('encrypt')), detail=detail)
            finally:
                if staging.exists() and staging.resolve().parent == output:
                    shutil.rmtree(staging, ignore_errors=True)

        self._submit_jobs([(job, work)])
        return {'job': job['id']}

    def _cancel_task(self, job):
        # Under self.lock. Storage jobs must release maintenance in the worker.
        event = self.events.get(job['id'])
        if event:
            event.set()
        if job['status'] == 'queued' and job['kind'] not in ('storage_migrate','storage_cleanup'):
            self._update(job, status='cancelled', detail='任务已取消。')
            return True
        return False

    def cancel(self, job_id):
        with self.lock:
            job = next((t for t in self.config['tasks'] if t['id'] == job_id), None)
            if job and self._cancel_task(job):
                self.save()
        return {'ok':True}

    def account_assets(self,payload):
        with self.cache_access():
            from .account_assets import StickerCatalog,MomentsCatalog,moment_selection
            with self.lock:
                self._assets_revision(payload.get('assetsRevision'))
                active_library=self.library
                library=dict(active_library or {})
            if not library or library.get('demo'):
                return {'available':False,'notice':'请先连接微信账号；演示模式不包含真实的表情包和朋友圈。'}
            kind=payload.get('kind')
            if kind=='stickers':return StickerCatalog(library).summary()
            if kind=='favorites':
                from .favorites import FavoriteCatalog
                dates=options_from({k:payload[k] for k in ('start','end') if k in payload})
                with self.read_archive(library) as archive:
                    return FavoriteCatalog(library,archive.data.name_of).summary({**payload,'_start':dates.get('start'),'_end':dates.get('end')})
            if kind!='moments':raise ValueError('不支持的资源类型')
            from .account_exporting import local_moments_previews
            dates=options_from({k:payload[k] for k in ('start','end') if k in payload})
            start,end=dates.get('start'),dates.get('end')
            page=payload.get('page',1)
            if type(page) is not int or page<1:raise ValueError('朋友圈页码无效。')
            defer=payload.get('deferThumbnails') is True
            scope=payload.get('scope','self')
            query=(library.get('root'),library.get('wxid'),library.get('account_dir'),scope,
                   payload.get('authorId','') if scope=='account' else '',start,end)
            cache=self._moments_preview_cache
            with self.lock:
                previous=next((entry for entry in reversed(cache.values()) if entry.query==query),None)
            with ExitStack() as stack:
                archive=None
                def get_archive():
                    nonlocal archive
                    if archive is None:
                        archive=stack.enter_context(closing(self.archive(library)))
                    return archive

                if previous:
                    owner=previous.owner
                    selection=previous.result['selection']
                    catalog=MomentsCatalog(library,owner,scope,selection['author_id'])
                    revision=catalog.revision(start,end)
                    if revision!=previous.result['revision']:previous=None
                if not previous:
                    data=get_archive().data
                    owner=data.wxid
                    selection=moment_selection(payload,owner,data.contacts,allow_empty=True)
                    catalog=MomentsCatalog(library,owner,scope,selection['author_id'])
                    revision=catalog.revision(start,end)
                expected=payload.get('momentRevision')
                if expected is not None and expected!=revision:raise ValueError(catalog.STALE)
                key=revision,page
                with self.lock:
                    cached=cache.get(key)
                    if cached and cached.query==query and (defer or not cached.result.get('pendingThumbnails')):
                        return cached.result

                result=catalog.summary(start,end,previous.names.get if previous else data.name_of,
                    page=page,index=previous.index if previous else None,
                    render_previews=None if defer else lambda posts:local_moments_previews(get_archive(),library,posts))
                if revision!=catalog.revision(start,end):raise ValueError(catalog.STALE)
                result.update(selection=selection,revision=revision)
                # The UI retains completed image requests. Keep its quick page responses
                # free of base64 data, sharing one row index and author map per filter.
                if expected is not None or not result['available']:return result
                if defer and any(post['image_count'] for post in result['posts']):
                    result['pendingThumbnails']=True
                names=previous.names if previous else {a['uid']:a['name'] for a in result['authors']}
                with self.lock:
                    if self.library is active_library:
                        cache[key]=MomentPage(query,owner,catalog.index,names,result)
                        if len(cache)>4:cache.pop(next(iter(cache)))
                return result

    def recover_images(self):
        from .image_recovery import recover_local_images
        with self.lock:
            library = dict(self.library or {})
            epoch = self._library_epoch
            if not library.get('account_dir') or library.get('demo'):
                raise ValueError('请先连接本机微信账号，再恢复图片读取。')
            if any(t['kind'] in ('connect', 'refresh_assets', 'recover_images') and t['status'] in ('queued', 'running') for t in self.config['tasks']):
                raise ValueError('正在整理微信或恢复图片，请等待当前任务完成。')
            job = self._new_job('recover_images', '恢复图片读取')
        def check():
            self._check(job)
            with self.lock:
                if epoch != self._library_epoch or not self.library or self.library.get('root') != library.get('root'):
                    raise Cancelled()
        def work():
            def status(message):
                self._update(job, detail=message, progress=min(90, job['progress'] + 10))
            with self.read_archive(library) as archive:
                result = recover_local_images(archive.data, check, status)
            with self.lock:
                check()
                self._moments_preview_cache.clear()
                self.library = {**self.library, 'media_revision': job['id']}
                self.config['library'] = self.library
                self._update(job, progress=100, count=result['samples'],
                             detail='图片解密材料已恢复，预览已刷新；已有 HTML 请重新导出。' if result['decoded_sample']
                             else '图片 AES 密钥已验证并保存，部分图片尾段或格式仍无法恢复，请重试预览。')
        self._submit_jobs([(job, work)])
        return {'job': job['id']}

    def favorite_preview(self,payload):
        from .favorites import FavoriteCatalog,FavoriteResources
        from .resources import ResourceStore
        from PIL import Image
        import io
        identity=payload.get('id')
        if not isinstance(identity,str) or not identity.isdigit():raise ValueError('收藏选择无效')
        with self.lock:
            revision=self._assets_revision(payload.get('assetsRevision'))
            library=dict(self.library or {})
        if not library or library.get('demo'):raise ValueError('请先连接微信。')
        def check():
            with self.lock:
                if self._closed:raise Cancelled()
                self._assets_revision(revision)
        with self.read_archive(library) as archive:
            with closing(FavoriteCatalog(library,archive.data.name_of).items({'ids':[identity]},check)) as matches:
                item=next(matches,None)
            if item is None:raise ValueError('这条收藏已变化，请刷新列表。')
            class PreviewBudget(Exception):pass
            deadline=time.monotonic()+5
            def preview_check():
                check()
                if time.monotonic()>deadline:raise PreviewBudget()
            with tempfile.TemporaryDirectory(prefix='moect-favorite-preview-') as tmp:
                store=ResourceStore(archive.data,'',Path(tmp),preview_check,options={'includeAvatars':False},preview=True)
                resolver=FavoriteResources(store,library,seconds=3)
                remaining=6
                def preview(block):
                    nonlocal remaining
                    if block['kind']=='image' and remaining:
                        remaining-=1;resolver.resolve(block)
                        for resource in block['resources']:
                            if resource['kind']!='image':continue
                            with Image.open(Path(tmp)/resource['path']) as image:
                                image.thumbnail((640,640));output=io.BytesIO();image.convert('RGB').save(output,format='JPEG',quality=82)
                            resource['url']='data:image/jpeg;base64,'+base64.b64encode(output.getvalue()).decode()
                            resource.pop('path',None)
                    for child in block.get('children',[]):preview(child)
                try:
                    try:
                        for block in item['blocks']:preview(block)
                    except PreviewBudget:
                        item['preview_notice']='部分图片尚未预览；导出时会继续读取完整附件。'
                    check();return clean(item)
                finally:store.close()

    def refresh_assets(self,payload=None):
        from .account_assets import open_asset_db,tables
        payload=dict(payload or {});prepare_stickers=payload.get('kind')=='stickers'
        with self.lock:
            self._assets_revision(payload.get('assetsRevision'))
            library=dict(self.library or {});epoch=self._library_epoch
            if not library.get('account_dir') or library.get('demo'):raise ValueError('请先连接本机微信账号，再刷新资源快照。')
            if any(t['kind'] in ('connect','refresh_assets','recover_images') and t['status'] in ('queued','running') for t in self.config['tasks']):
                raise ValueError('正在连接或刷新微信，请等待当前任务完成。')
            if prepare_stickers:
                job=self._new_job('refresh_assets','缓存所选表情资源',category='stickers')
            elif payload.get('kind')=='favorites':
                job=self._new_job('refresh_assets','刷新收藏资源快照',category='favorites')
            else:
                job=self._new_job('refresh_assets','刷新资源快照')
        def check():
            self._check(job)
            with self.lock:
                if epoch!=self._library_epoch or not self.library or self.library.get('root')!=library.get('root'):raise Cancelled()
        def work():
            from wx4 import key,decrypt
            slot=Path(library['root']).parent;destination=slot/('assets_'+job['id'][:12])
            try:
                check();keys_file=slot/'keys.json'
                if not keys_file.is_file():raise ValueError('未找到当前快照的读取凭据，请重新连接微信。')
                credentials=key.load_keys(str(keys_file))
                targets={'emoticon/emoticon.db','sns/sns.db','favorite/favorite.db'}
                previous_assets=Path(library.get('assets_root') or library['root'])
                if previous_assets!=Path(library['root']):
                    targets.update(p.relative_to(previous_assets).as_posix() for p in (previous_assets/'message').glob('media_*.db'))
                if payload.get('kind')=='favorites':
                    targets.update(name.replace('\\','/') for name in credentials if re.fullmatch(r'message[/\\]media_\d+\.db',name))
                selected={name:value for name,value in credentials.items() if name.replace('\\','/') in targets}
                if not selected:raise ValueError('当前归档尚无资源库读取凭据，请重新连接并整理微信。')
                if payload.get('kind')=='favorites' and not any(name.replace('\\','/')=='favorite/favorite.db' for name in selected):
                    raise ValueError('尚无收藏库读取凭据。请先在微信打开“收藏”，再重新连接并整理微信。')
                self._update(job,progress=15,detail='正在复制并整理最新资源数据库…')
                result=decrypt.decrypt_all(selected,str(Path(library['account_dir'])/'db_storage'),str(destination),cancel=check)
                check();ok={name.replace('\\','/') for name in result['ok']}
                if not ok:raise ValueError('资源快照未能更新，微信凭据可能已变化。请重新连接并整理微信。')
                if payload.get('kind')=='favorites' and 'favorite/favorite.db' not in ok:
                    raise ValueError('收藏快照未能更新。请保持微信登录并打开“收藏”，再重新连接并整理微信。')
                for relative in targets:
                    target=destination/relative
                    if relative not in ok:
                        target.unlink(missing_ok=True)
                        source=Path(library.get('assets_root') or library['root'])/relative
                        if source.is_file():target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source,target)
                candidate={**library,'assets_root':str(destination)}
                for relative,table in [('emoticon/emoticon.db','kNonStoreEmoticonTable'),('sns/sns.db','SnsTimeLine'),('favorite/favorite.db','fav_db_item')]:
                    con=open_asset_db(candidate,relative)
                    if con is not None:
                        try:
                            if table not in tables(con):raise ValueError('资源数据库结构暂不受支持，请重新连接微信。')
                        finally:con.close()
                if prepare_stickers:
                    from .account_exporting import cache_stickers
                    with closing(self.archive(candidate)) as archive:
                        summary=cache_stickers(archive,candidate,payload,destination,
                            lambda n,total:self._update(job,count=n,progress=20+int(75*n/max(1,total))),check,
                            lambda msg:self._update(job,detail=msg))
                        self._update(job,resource_summary=summary)
                with self.lock:
                    check();self.library={**self.library,'assets_root':str(destination),'assets_revision':job['id']}
                    self._moments_preview_cache.clear()
                    self.config['library']=self.library
                detail='资源快照已更新。'
                if prepare_stickers:detail='所选表情资源已尝试缓存；失效链接和未开放下载地址的条目仍可能缺失。'
                self._update(job,detail=detail)
            except BaseException:
                if destination.resolve().parent==slot.resolve() and destination.name=='assets_'+job['id'][:12]:
                    shutil.rmtree(destination,ignore_errors=True)
                raise
        self._submit_jobs([(job, work)])
        return {'job':job['id']}

    def export_account(self,payload):
        from .account_exporting import export_stickers,export_moments
        from .favorites import export_favorites
        from .account_assets import MomentsCatalog,moment_selection
        kind=payload.get('kind')
        if kind not in ('stickers','moments','favorites'):raise ValueError('不支持的资源类型')
        with self.lock:
            revision=self._assets_revision(payload.get('assetsRevision'))
            library=dict(self.library or {})
            storage_epoch = self._storage_epoch
        if not library or library.get('demo'):raise ValueError('请先连接真实微信账号。')
        options={key:value for key,value in payload.items() if not key.startswith('archive')};options['_theme']=self.export_theme()
        packaging,password=export_options(self.config.get('archive_options'),payload)
        source_bytes=storage.source_database_bytes(library)
        if kind in ('moments','favorites'):
            dates=options_from({k:payload[k] for k in ('start','end') if k in payload});options.update(_start=dates.get('start'),_end=dates.get('end'))
        with self.read_archive(library) as archive:
            profile=archive.profile()
            selection=moment_selection(payload,profile['wxid'],archive.data.contacts) if kind=='moments' else None
            if selection:
                options.update(scope=selection['scope'],authorId=selection['author_id'])
                MomentsCatalog(library,profile['wxid'],selection['scope'],selection['author_id']).selection(options)
        label='表情包' if kind=='stickers' else '收藏' if kind=='favorites' else selection['label'];title=profile['name']+' · '+label
        with self.lock:
            if storage_epoch != self._storage_epoch:
                raise ValueError('缓存位置已更改，请重新提交导出。')
            output=Path(self.config['export_dir']).resolve()
            self._assets_revision(revision)
            job = self._new_job('export', title, packaging=packaging, category=kind, format=kind, demo=False)
        folder_name=export_folder_name(profile['name']+'_'+label,(selection['author_id'] if selection else '') or profile['wxid'])
        def work():
            staging=output/('.partial_'+job['id']);staging.mkdir(parents=True,exist_ok=False)
            archive=None
            try:
                archive=self.archive(library)
                def progress(count,total):
                    self._check(job)
                    percent=5+83*count//total if total else 5
                    self._update(job,count=count,progress=max(job['progress'],min(88,percent)),
                                 detail='正在导出%s · %s%s'%(label,count,('/'+str(total)) if total else ''))
                exporter={'stickers':export_stickers,'moments':export_moments,'favorites':export_favorites}[kind]
                result=exporter(archive,library,options,staging,self.assets,progress,lambda:self._check(job),lambda msg:self._update(job,detail=msg))
                self._check(job)
                self._update(job,progress=92,detail='正在整理导出文件…')
                folder,sizes=self._finish_export_files(job,result,staging,output,folder_name,packaging,password,source_bytes)
                self._update(job,folder=str(folder),files=[result],count=result['count'],resource_summary=result['resource_summary'],
                             size_info=sizes,compressed=bool(packaging.get('zip')),encrypted=bool(packaging.get('encrypt')),
                             start_time=result.get('start_time'),end_time=result.get('end_time'),
                             detail='已保存 %s %s'%(result['count'],{'stickers':'张表情记录','moments':'条朋友圈','favorites':'条收藏'}[kind]))
            finally:
                if archive:archive.close()
                if staging.exists() and staging.resolve().parent==output and staging.name=='.partial_'+job['id']:
                    shutil.rmtree(staging,ignore_errors=True)
        self._submit_jobs([(job, work)])
        return {'job':job['id']}

    def delete_task(self,job_id):
        with self.lock:
            if not any(task['id']==job_id for task in self.config['tasks']):
                raise ValueError('任务不存在')
            return self.delete_tasks({'ids':[job_id]})['state']

    def delete_tasks(self,payload):
        """Remove history only. Active jobs and every exported file stay intact."""
        category=payload.get('category','all')
        if category not in ('all','sessions','moments','stickers','favorites'):raise ValueError('任务分类无效')
        clear=payload.get('clear',False);ids=payload.get('ids')
        if not isinstance(clear,bool) or clear and ids is not None:raise ValueError('清理任务选项无效')
        if not clear and (not isinstance(ids,list) or not ids or len(ids)>80 or any(not isinstance(v,str) for v in ids)):
            raise ValueError('请先选择任务记录')
        with self.lock:
            wanted=set(ids or [])
            candidates=[t for t in self.config['tasks'] if (clear or t['id'] in wanted) and (category=='all' or task_category(t)==category)]
            if not clear and any(t['status'] in ('queued','running') for t in candidates):raise ValueError('请先停止进行中的任务，再删除记录。')
            removed={t['id'] for t in candidates if t['status'] not in ('queued','running')}
            previous_tasks, previous_events = self.config['tasks'], dict(self.events)
            self.config['tasks']=[t for t in self.config['tasks'] if t['id'] not in removed]
            for job_id in removed:self.events.pop(job_id,None)
            try:
                self.save()
            except BaseException:
                self.config['tasks'], self.events = previous_tasks, previous_events
                raise
        return {'deleted':len(removed),'state':self.state()}

    def task_file(self,job_id):
        with self.lock:
            folder=self.task_folder(job_id)
            task=next(t for t in self.config['tasks'] if t['id']==job_id)
            files=task.get('files') or []
            path=(Path(files[0]['path']) if len(files)==1 else folder/'index.html').resolve()
            if path.is_relative_to(folder) and path.is_file():return path
        raise ValueError('导出文件不存在')

    def task_folder(self, job_id):
        with self.lock:
            for t in self.config['tasks']:
                if t['id']==job_id and t.get('folder') and t['status']=='completed':
                    p=Path(t['folder']).resolve()
                    if p.is_dir(): return p
        raise ValueError('导出目录不存在或任务尚未完成')

    def settings(self, payload):
        preference=session_sort(payload['session_sort']) if 'session_sort' in payload else None
        if 'storage_limit_gb' in payload and not storage.valid_limit(payload['storage_limit_gb']):
            raise ValueError('缓存上限选项无效')
        if 'storage_limit_help_hidden' in payload and not isinstance(payload['storage_limit_help_hidden'],bool):
            raise ValueError('缓存说明显示选项无效')
        if 'image_recovery_skip_help' in payload and not isinstance(payload['image_recovery_skip_help'],bool):
            raise ValueError('图片恢复提示选项无效')
        if 'moments_timeline_help_hidden' in payload and not isinstance(payload['moments_timeline_help_hidden'],bool):
            raise ValueError('公共朋友圈说明显示选项无效')
        if 'favorites_help_hidden' in payload and not isinstance(payload['favorites_help_hidden'],bool):
            raise ValueError('收藏说明显示选项无效')
        with self.lock:
            theme=payload.get('theme');accent=payload.get('accent')
            if accent is not None and (not isinstance(accent,str) or accent not in ACCENT_IDS):raise ValueError('主题色不受支持')
            previous = dict(self.config)
            if theme in ('light','dark'):self.config['theme']=theme
            if accent is not None:self.config['accent']=accent
            if preference is not None:self.config['session_sort']=preference
            if 'image_recovery_skip_help' in payload:self.config['image_recovery_skip_help']=payload['image_recovery_skip_help']
            if 'storage_limit_gb' in payload:self.config['storage_limit_gb']=payload['storage_limit_gb']
            if 'storage_limit_help_hidden' in payload:self.config['storage_limit_help_hidden']=payload['storage_limit_help_hidden']
            if 'moments_timeline_help_hidden' in payload:self.config['moments_timeline_help_hidden']=payload['moments_timeline_help_hidden']
            if 'favorites_help_hidden' in payload:self.config['favorites_help_hidden']=payload['favorites_help_hidden']
            if 'wechat_data_dir' in payload:
                value=payload['wechat_data_dir']
                if not isinstance(value,str) or len(value)>1000:raise ValueError('微信数据目录无效')
                self.config['wechat_data_dir']=value.strip()
            try:
                self.save()
            except BaseException:
                self.config = previous
                raise
        return self.state()

    def archive_preferences(self, payload):
        with self.lock:
            current = self.config.get('archive_options')
            if payload:
                updated = update_options(current, payload)
                self.config['archive_options'] = updated
                try:
                    self.save()
                except BaseException:
                    self.config['archive_options'] = current
                    raise
                current = updated
            return public_options(current)

    def _schedule_storage_check(self, delay):
        with self.lock:
            if self._closed or self._storage_timer is not None:
                return
            self._storage_timer = threading.Timer(delay, self._queue_storage_check)
            self._storage_timer.daemon = True
            self._storage_timer.start()

    def _queue_storage_check(self):
        with self.lock:
            self._storage_timer = None
            if (self._closed or self._updating or self.storage_warning
                    or not (self._storage_history_pending or self._startup_limit_is_current())):
                return
            if self._maintenance or self._cache_readers or any(t['status'] in ('running','queued') for t in self.config['tasks']):
                self._schedule_storage_check(5)
                return
            self._maintenance = True
            try:
                self.pool.submit(self._check_storage_limit)
            except RuntimeError:
                self._maintenance = False

    def _startup_limit_is_current(self):
        return self._startup_storage_limit and self._startup_storage_limit == self.config['storage_limit_gb']

    def _check_storage_limit(self):
        job = None
        def check():
            if self._closed or self._updating:
                raise Cancelled()
        try:
            check()
            if self._storage_history_pending:
                self._storage_history_pending = False
                try:
                    storage.reconcile_storage_history(self, check)
                except (OSError, ValueError):
                    pass
            if not self._startup_limit_is_current():
                return
            total = storage.storage_info(self, check)['bytes']
            limit = self._startup_storage_limit * 1024**3
            with self.lock:
                check()
                if not self._startup_limit_is_current() or total <= limit:
                    return
                job = self._new_job('storage_cleanup', '自动清理过期快照与缓存')
            self._run(job, lambda: storage.cleanup(self, job, limit_bytes=limit, total_bytes=total))
        except Cancelled:
            pass
        finally:
            if job is None:
                with self.lock:self._maintenance = False

    def get_storage_info(self):
        with self.lock:
            if (self.storage_warning and self.config.get('storage_dir') and not self._maintenance
                    and not self._cache_readers and not any(t['status'] in ('running','queued') for t in self.config['tasks'])):
                try:
                    root = storage.managed_root(self, Path(self.config['storage_dir']).absolute())
                except (OSError, ValueError):
                    pass
                else:
                    self.storage_root, self.storage_warning = root, ''
                    self._storage_epoch += 1
                    self._invalidate_connections()
                    if self._storage_history_pending or self._startup_limit_is_current():
                        self._schedule_storage_check(10)
        with self.cache_access():
            return storage.storage_info(self)

    def set_export_directory(self, directory):
        path = Path(directory).resolve()
        with self.lock:
            if self._maintenance:
                raise ValueError('请等待缓存管理任务完成后，再设置导出位置。')
            configured = self.config.get('storage_dir') or self.root
            roots = [self.storage_root, self.root.resolve(), Path(configured).absolute(),
                     *(Path(value) for value in self.config['storage_history'] if Path(value).is_absolute())]
            if any(path.is_relative_to(root/name) for root in roots for name in storage.MANAGED):
                raise ValueError('请选择缓存目录之外的文件夹来保存导出文件。')
            previous = self.config['export_dir']
            self.config['export_dir'] = str(path)
            try:
                self.save()
            except BaseException:
                self.config['export_dir'] = previous
                raise
        return self.state()

    def storage_job(self, kind, directory=None):
        with self.lock:
            if self.storage_warning:
                raise ValueError(self.storage_warning)
            if self._maintenance or self._cache_readers or any(t['status'] in ('running', 'queued') for t in self.config['tasks']):
                raise ValueError('请等待导出、连接或预览加载完成后，再管理缓存。')
            self._maintenance = True
            try:
                job = self._new_job(kind, '迁移缓存位置' if kind == 'storage_migrate' else '清理过期快照与缓存')
            except BaseException:
                self._maintenance = False
                raise
            work = (lambda: storage.migrate(self, directory, job)) if kind == 'storage_migrate' else (lambda: storage.cleanup(self, job))
            self._submit_jobs([(job, work)])
        return {'job': job['id']}

    def reset_storage(self):
        with self.lock:
            if self._maintenance or self._cache_readers or any(t['status'] in ('running', 'queued') for t in self.config['tasks']):
                raise ValueError('请先等待当前任务完成。')
            previous = dict(self.config)
            original_library, original_demo = self.library, self._demo_previous
            default_root = self.root.resolve()
            configured = self.config.get('storage_dir')
            if configured and Path(configured).is_absolute() and Path(configured) != default_root:
                self.config['storage_history'] = list(dict.fromkeys([*self.config['storage_history'], configured]))
            self.config.update(storage_dir=str(default_root), library=None)
            self.library, self._demo_previous = None, None
            try:
                self.save()
            except BaseException:
                self.config = previous
                self.library, self._demo_previous = original_library, original_demo
                raise
            self.storage_root = default_root
            self.storage_warning = ''
            self._storage_epoch += 1
            self._invalidate_connections()
            if self.config['storage_history']:
                self._storage_history_pending = True
                self._schedule_storage_check(10)
        return self.state()

    def asset_tutorial(self,payload,mark=False):
        kind=payload.get('kind')
        if kind not in ('app','moments','stickers','favorites'):raise ValueError('新手教程类型无效')
        with self.lock:
            target=self.config['tutorials_seen']
            previous=target[kind]
            if mark and previous!=TUTORIAL_REVISION:
                target[kind]=TUTORIAL_REVISION
                try:self.save()
                except OSError:
                    target[kind]=previous
                    raise ValueError('教程显示记录未能保存，请检查软件数据目录的写入权限。') from None
            return {'seen':target[kind]==TUTORIAL_REVISION}

    # ---------------------------------------------------- AI bookkeeping
    # Customers/suppliers are Moect sessions; bills live in local config.
    # Chat text/images leave this machine only inside bookkeeping_analyze /
    # bookkeeping_test_ai, to the endpoint configured in 设置.

    def _recover_interrupted_recognition(self):
        """Startup only: a contact persisted as 识别中 means the program
        closed (or crashed) mid-recognition -- background jobs do not
        survive a restart, so without this the list badge would say
        识别中 forever with zero amounts.  Its old bills were already
        cleared before recognition started, so 未识别 + reason is the
        honest state; one click re-recognises."""
        for contact in self.config['bookkeeping']['contacts']:
            if contact.get('recognition_status') == 'recognizing':
                contact['recognition_status'] = 'unrecognized'
                contact['recognition_error'] = (
                    '上次识别被中断（程序关闭），请重新识别')

    def _bk_scope(self):
        return session_scope(self.library)

    def _bk_visible(self, rows):
        scope = self._bk_scope()
        if not scope:
            return list(rows)
        return [r for r in rows if r.get('scope') in (scope, None)]

    def _sync_api_server(self):
        """Start/stop/restart the LAN API server to match settings."""
        settings = self.config['bookkeeping']['settings']
        desired = (bool(settings.get('api_server_enabled')),
                   int(settings.get('api_server_port') or 8765),
                   str(settings.get('api_server_token') or ''))
        current = self._api_server
        if current is not None and current.running and \
                (True, current.port, current.token) == desired:
            return
        if current is not None:
            current.stop()
            self._api_server = None
        self._api_server_error = ''
        if not desired[0]:
            return
        server = ApiServer(self, desired[1], desired[2])
        try:
            server.start()
        except OSError as error:
            self._api_server_error = (
                f'手机访问服务启动失败（端口 {desired[1]} 可能被占用）：{error}')
            return
        self._api_server = server

    def bookkeeping_state(self):
        with self.lock:
            state = self.config['bookkeeping']
            settings, products = state['settings'], state.get('products', [])
            visible = self._bk_visible(state['bills'])
            reconciliation = bk.reconcile_supplier_bills({'bills': visible})
            bills = [bk.public_bill(b, settings, products) for b in visible]
            bills.sort(key=lambda b: b.get('created_at', 0), reverse=True)
            day = settings.get('bookkeeping_date') or bk.today()
            public = bk.public_settings(settings)
            public['api_server_lan_ip'] = lan_ip()
            public['api_server_running'] = bool(
                self._api_server and self._api_server.running)
            public['api_server_error'] = self._api_server_error
            return {'settings': public,
                    'cleared_at': state.get('cleared_at') or 0,
                    'pairing': dict(state.get('pairing') or {}),
                    'analyze_progress': dict(self._bk_progress),
                    'analyze_jobs': self._bk_jobs_list(),
                    'schedule': bk_scheduler.schedule_status(
                        datetime.now(), state.get('schedule'),
                        settings.get('auto_parse_enabled', True),
                        settings.get('auto_clear_enabled', True)),
                    'server_auto': self._server_auto_status(),
                    'default_prompts': {
                        'recognition': bk.DEFAULT_RECOGNITION_PROMPT,
                        'ai_chat': bk.DEFAULT_AI_CHAT_PROMPT},
                    'contacts': [dict(c) for c in self._bk_visible(state['contacts'])],
                    'bills': bills,
                    'reconciliation': reconciliation,
                    'summary': bk.ledger_summary(visible, settings, products, day),
                    'products': [dict(p) for p in products],
                    'scope': self._bk_scope(),
                    'library': bool(self.library),
                    'demo': bool(self.library and self.library.get('demo'))}

    def bookkeeping_save_settings(self, payload):
        with self.lock:
            state = self.config['bookkeeping']
            before_boot = bool(state['settings'].get(
                'server_auto_start_on_boot'))
            state['settings'] = bk.normalize_settings(payload.get('settings'),
                                                      state['settings'])
            after_boot = bool(state['settings'].get(
                'server_auto_start_on_boot'))
            self.save()
        if before_boot != after_boot:
            # Registry write outside the lock; failure (non-Windows)
            # is reported, and the setting is rolled back so the UI
            # never claims autostart that was not actually written.
            try:
                server_auto.set_autostart(after_boot)
            except Exception as error:
                with self.lock:
                    state['settings']['server_auto_start_on_boot'] = \
                        before_boot
                    self.save()
                raise ValueError(str(error)) from error
        # Hot start/stop/restart; delayed so a save arriving through the
        # API itself can finish its response before the socket closes.
        threading.Timer(0.5, self._sync_api_server).start()
        return self.bookkeeping_state()

    # ------------------------------------------ server auto-run
    # Scheduled: open desktop WeChat -> click 登录 -> wait for the
    # user's phone confirmation -> sync + recognise -> report ->
    # close WeChat.  Runs on a backend thread; status is persisted
    # in state['server_auto'] and polled via bookkeeping_progress,
    # so switching menus never interrupts it.  No password is ever
    # stored or typed; the phone tap is always the user's own.

    def _server_auto_status(self):
        with self.lock:
            state = self.config['bookkeeping']
            status = server_auto.normalize_status(
                state.get('server_auto'))
            config = server_auto.normalize_config(state['settings'])
        status['enabled'] = config['enabled']
        status['times'] = config['times']
        status['next_run_at'] = (
            server_auto.next_run(datetime.now(), config['times'])
            .strftime('%Y-%m-%d %H:%M') if config['enabled'] else '')
        status['detected_wechat_path'] = server_auto.detect_wechat_path(
            config['wechat_path'])
        status['platform_supported'] = os.name == 'nt'
        return status

    def _server_auto_save_status(self, status):
        with self.lock:
            state = self.config['bookkeeping']
            previous = server_auto.normalize_status(
                state.get('server_auto'))
            merged = server_auto.normalize_status(status)
            # The claimed schedule slot survives status updates.
            merged['last_slot'] = previous['last_slot']
            state['server_auto'] = merged
            self.save(reconcile=False)

    def _server_auto_ensure_connected(self):
        """First run on a fresh server: no account connected yet.
        Connect the single detected account; with several, the user
        picks once in the UI (never guess whose bills these are)."""
        with self.lock:
            lib = self.library
        if lib and not lib.get('demo') and lib.get('account_dir'):
            return
        detected = self.detect()
        accounts = detected.get('accounts') or []
        if not accounts:
            raise ValueError(
                '没检测到微信账号数据：请先在服务器上登录一次微信，'
                '并在 Moect 里连接微信后再运行。')
        if len(accounts) > 1:
            raise ValueError(
                '检测到多个微信账号，请先在 Moect 里手动连接要记账'
                '的账号，之后自动运行会一直用这个账号。')
        result = self.connect(accounts[0]['id'])
        job_id = result.get('job') if isinstance(result, dict) else None
        if not job_id:
            return
        deadline = time.time() + 900
        while time.time() < deadline:
            with self.lock:
                task = next((t for t in self.config['tasks']
                             if t['id'] == job_id), None)
            if task is None or task['status'] == 'completed':
                return
            if task['status'] in ('failed', 'cancelled', 'interrupted'):
                raise ValueError(task.get('detail') or '连接微信失败。')
            if self._scheduler_stop.wait(2):
                raise ValueError('软件正在退出，连接中断。')
        raise ValueError('连接微信超时，请检查微信是否已登录。')

    def _server_auto_run_sync(self, trigger):
        with self.lock:
            config = server_auto.normalize_config(
                self.config['bookkeeping']['settings'])

        def sync_parse():
            self._server_auto_ensure_connected()
            # scheduled=True: waits for the background parse job and
            # returns its summary; also keeps the 03:00 clear
            # watermark semantics of the nightly parse.
            return self.bookkeeping_parse_all({'scheduled': True})

        def export_report():
            folder = Path(config['export_dir']) if config['export_dir'] \
                else Path(self.config['export_dir']) / '账单'
            folder.mkdir(parents=True, exist_ok=True)
            snapshot = self._bk_snapshot()
            day = snapshot['settings'].get('bookkeeping_date') \
                or bk.today()
            target = folder / f'Moect账单-{day}.html'
            target.write_text(bk.render_report_html(snapshot, day),
                              encoding='utf-8')
            return str(target)

        runner = server_auto.ServerAutoRunner(
            config, server_auto.WindowsWeChatDriver(),
            sync_parse, export_report=export_report,
            on_status=self._server_auto_save_status)
        return runner.run(trigger=trigger)

    def bookkeeping_server_auto_run(self, payload):
        """手动「立即运行一次」: start in background, return at once.
        A second click while running returns already_running."""
        trigger = str((payload or {}).get('trigger') or 'manual')[:50]
        if not self._server_auto_lock.acquire(blocking=False):
            return {'already_running': True,
                    'server_auto': self._server_auto_status(),
                    **self.bookkeeping_state()}

        def work():
            try:
                self._server_auto_run_sync(trigger)
            except Exception:
                pass  # status already persisted with the failure
            finally:
                self._server_auto_lock.release()

        thread = threading.Thread(target=work, daemon=True,
                                  name='server-auto-run')
        self._server_auto_thread = thread
        thread.start()
        return {'already_running': False,
                'server_auto': self._server_auto_status(),
                **self.bookkeeping_state()}

    def _server_auto_tick(self, now):
        """Scheduler hook: start a due slot once, claim it first so
        a restart never re-runs (and re-clicks login) the same slot."""
        with self.lock:
            state = self.config['bookkeeping']
            config = server_auto.normalize_config(state['settings'])
            if not config['enabled']:
                return
            status = server_auto.normalize_status(
                state.get('server_auto'))
            slot = server_auto.due_slot(now, config['times'],
                                        status['last_slot'])
            if not slot:
                return
            status['last_slot'] = slot
            state['server_auto'] = status
            self.save(reconcile=False)
        result = self.bookkeeping_server_auto_run(
            {'trigger': f'schedule {slot}'})
        if result.get('already_running'):
            # Claimed but never started (a manual run was going):
            # release the claim so the slot can still fire after.
            with self.lock:
                state = self.config['bookkeeping']
                status = server_auto.normalize_status(
                    state.get('server_auto'))
                if status['last_slot'] == slot:
                    status['last_slot'] = ''
                    state['server_auto'] = status
                    self.save(reconcile=False)

    def _record_api_history(self, entry):
        """Persist one model call for the API历史 menu (cap 500,
        debounced save so batch recognition is not slowed)."""
        with self.lock:
            history = self.config['bookkeeping'].setdefault('api_history', [])
            history.append(entry)
            del history[:-500]
            # Byte cap too: 500 entries with full prompts could reach
            # tens of MB inside the config file and slow every save.
            size = sum(len(e.get('request') or '')
                       + len(e.get('response') or '') for e in history)
            while history and size > 8_000_000:
                old = history.pop(0)
                size -= (len(old.get('request') or '')
                         + len(old.get('response') or ''))
            if self._api_history_save_timer is not None:
                self._api_history_save_timer.cancel()
            # History-only save: skip bill reconciliation (unchanged).
            timer = threading.Timer(
                2.0, lambda: self.save(reconcile=False))
            timer.daemon = True
            self._api_history_save_timer = timer
            timer.start()

    def bookkeeping_progress(self):
        """Lightweight poll target while recognition runs: progress
        only, instead of rebuilding the full bookkeeping state
        (every bill re-rendered) every two seconds.  Background
        recognition jobs are included so any page mounting later
        (after switching menus) can restore the running state and
        learn about completions."""
        return {'analyze_progress': dict(self._bk_progress),
                'analyze_jobs': self._bk_jobs_list(),
                'server_auto': self._server_auto_status()}

    # ------------------------------------------ background recognition
    # Recognition runs on backend threads, never on the request that
    # started it: switching menus unmounts the page and drops the
    # frontend request, which used to interrupt recognition.  Entry
    # points register a job and return its id immediately; progress
    # and the finished result stay queryable via bookkeeping_progress.

    _BK_JOB_RESULT_DROP = ('bills', 'contacts', 'settings', 'products',
                           'summary', 'reconciliation', 'default_prompts',
                           'pairing', 'schedule', 'analyze_progress',
                           'analyze_jobs', 'scope', 'library', 'demo',
                           'cleared_at')

    def _bk_job_snapshot(self, job):
        snap = {k: v for k, v in job.items() if k != 'thread'}
        snap['targets'] = list(job.get('targets') or [])
        progress = [self._bk_progress[t] for t in snap['targets']
                    if t in self._bk_progress]
        if progress:
            snap['progress'] = {
                'done': sum(p.get('done') or 0 for p in progress),
                'total': sum(p.get('total') or 0 for p in progress)}
        return snap

    def _bk_jobs_list(self):
        with self._bk_jobs_lock:
            jobs = sorted(self._bk_jobs.values(),
                          key=lambda j: j.get('started_at') or 0,
                          reverse=True)
            return [self._bk_job_snapshot(j) for j in jobs]

    @staticmethod
    def _bk_job_covers(running, kind, targets, detail):
        """Does the running job already do the requested work?

        Only then is already_running an honest answer.  A single
        contact recognition does not cover 解析全部/批量识别 (the other
        sessions would silently never run while the UI says 正在解析),
        and no recognition covers a 补充说明 (the supplement text would
        be silently dropped).  Those raise BkJobBusy instead, before
        any old bills are cleared, so the user can retry after."""
        running_kind = running.get('kind')
        if kind == 'parse_all':
            return running_kind == 'parse_all'
        if kind == 'analyze_all':
            return running_kind in ('analyze_all', 'parse_all') and \
                set(targets) <= set(running['targets'])
        if kind == 'analyze':
            return running_kind in ('analyze', 'analyze_all', 'parse_all')
        if kind == 'analyze_message':
            return running_kind in ('analyze', 'analyze_all', 'parse_all') \
                or (running_kind == 'analyze_message'
                    and running.get('detail') == detail)
        if kind == 'supplement':
            return running_kind == 'supplement' and \
                running.get('detail') == detail
        return running_kind == kind and running.get('detail') == detail

    def _start_bk_job(self, kind, label, targets, work, prepare=None,
                      mark_targets_on_error=True, detail=''):
        """Start recognition on a backend thread; return at once.

        A second click whose work the running job already covers
        returns that job instead of starting a duplicate (which would
        clear the first run's bills).  An overlapping job that does
        NOT cover the request raises BkJobBusy before prepare runs,
        so no old bills are cleared for work that never starts.
        Different targets run concurrently; model calls stay capped
        by the global API semaphore.  ``prepare`` runs synchronously
        before the thread starts (clear old bills / reset list
        status) so the state the frontend gets back already shows
        识别中 with zero amounts.
        """
        targets = [str(t) for t in targets]
        with self._bk_jobs_lock:
            for job in self._bk_jobs.values():
                if job['status'] == 'running' and \
                        set(job['targets']) & set(targets):
                    if self._bk_job_covers(job, kind, targets, detail):
                        return {**self._bk_job_snapshot(job),
                                'already_running': True}
                    raise BkJobBusy(
                        f"正在后台{job.get('label') or '识别'}，"
                        f"请等它完成后再{label}（本次没有开始，旧账未清）。")
            job = {'id': uuid.uuid4().hex, 'kind': kind, 'label': label,
                   'targets': targets, 'detail': detail, 'status': 'running',
                   'started_at': int(time.time()), 'finished_at': 0,
                   'error': '', 'result': None, 'already_running': False}
            self._bk_jobs[job['id']] = job
            # Keep the registry small: running jobs plus the most
            # recent finished ones (for completion toasts).
            finished = sorted(
                (j for j in self._bk_jobs.values()
                 if j['status'] != 'running'),
                key=lambda j: j.get('finished_at') or 0, reverse=True)
            for old in finished[20:]:
                self._bk_jobs.pop(old['id'], None)
        try:
            if prepare:
                prepare()
        except Exception:
            with self._bk_jobs_lock:
                self._bk_jobs.pop(job['id'], None)
            raise

        def runner():
            try:
                result = work() or {}
                summary = {k: v for k, v in result.items()
                           if k not in self._BK_JOB_RESULT_DROP}
                with self._bk_jobs_lock:
                    job.update(status='completed',
                               finished_at=int(time.time()),
                               result=summary)
            except Exception as error:
                if mark_targets_on_error:
                    # Failure state is persisted, not just held in the
                    # job registry: targets still marked 识别中 become
                    # 未识别 with the reason, whatever menu is open.
                    try:
                        with self.lock:
                            state = self.config['bookkeeping']
                            changed = False
                            for contact in state['contacts']:
                                if contact.get('id') in targets and \
                                        contact.get('recognition_status') == 'recognizing':
                                    contact['recognition_status'] = 'unrecognized'
                                    contact['recognition_error'] = str(error)[:300]
                                    changed = True
                            if changed:
                                self.save()
                    except Exception:
                        pass
                with self._bk_jobs_lock:
                    job.update(status='failed',
                               finished_at=int(time.time()),
                               error=str(error)[:500])

        thread = threading.Thread(target=runner, daemon=True,
                                  name=f'bookkeeping-{kind}')
        job['thread'] = thread
        thread.start()
        return self._bk_job_snapshot(job)

    def _bk_job_started(self, job):
        return {'job': job, 'job_id': job['id'],
                'already_running': bool(job.get('already_running')),
                'analyze_progress': dict(self._bk_progress),
                'analyze_jobs': self._bk_jobs_list(),
                **self.bookkeeping_state()}

    def bookkeeping_api_history(self, payload):
        purpose = str(payload.get('purpose') or '')
        query = str(payload.get('query') or '').lower()
        limit = max(1, min(500, int(payload.get('limit') or 200)))
        with self.lock:
            entries = list(reversed(
                self.config['bookkeeping'].get('api_history') or []))
        if purpose:
            entries = [e for e in entries if e.get('purpose') == purpose]
        if query:
            entries = [e for e in entries if query in (
                (e.get('model') or '') + (e.get('purpose_label') or '')
                + (e.get('request') or '') + (e.get('response') or '')
                + (e.get('error') or '')).lower()]
        return {'entries': entries[:limit], 'total': len(entries),
                'purposes': bk.API_PURPOSE_LABEL}

    def bookkeeping_test_ai(self, payload):
        with self.lock:
            current = self.config['bookkeeping']['settings']
        settings = bk.normalize_settings(payload.get('settings') or {}, current)
        if settings['analysis_mode'] == 'local':
            return {'ok': True, 'message': '本地规则识别无需联网，可直接分析。'}
        if payload.get('which') == 2:
            second = bk.model2_settings(settings)
            if not second:
                raise ValueError('请先填写模型2名称再测试连接。')
            settings = second
        if not settings.get('api_key'):
            raise ValueError('请先填写 API Key 再测试连接。')
        reply = bk.chat_completion(settings, [
            {'role': 'user', 'content': '只回复两个字：正常'}],
            purpose='test')
        return {'ok': True, 'message': f"连接成功，模型 {settings['model']} 回复：{reply.strip()[:60]}"}

    def bookkeeping_add_contact(self, payload):
        role, session = payload.get('role'), str(payload.get('session') or '')
        with self.lock:
            if not self.library:
                raise ValueError('请先连接微信、打开备份，或进入演示模式，再添加好友。')
            scope = self._bk_scope()
            snapshot = self._session_snapshot
        # Validate against the real archive so a stale/forged id cannot be billed.
        with self._read_session(session, scope):
            pass
        display = payload.get('display')
        if snapshot and session in snapshot.names:
            display = snapshot.names[session]
        with self.lock:
            contact = bk.add_contact(self.config['bookkeeping'], role, session,
                                     display, scope,
                                     avatar_url=payload.get('avatar_url') or '',
                                     note=payload.get('note') or '')
            self.save()
            return {'contact': dict(contact), **self.bookkeeping_state()}

    def _clear_chat_and_bills(self, manual=True):
        """Delete Moect's local chat records and every bill.

        Customer/supplier contacts, products and settings stay.  The
        decrypted snapshot databases, cached chat media and previews are
        removed from disk.  A manual clear's recognition watermark is
        lifted by the user's next reconnect; the 03:00 automatic
        clear keeps it until that day's parse.  Caller holds no lock
        requirement; this takes it.
        """
        with self.lock:
            if self._maintenance or self._cache_readers or any(
                    t['status'] in ('running', 'queued')
                    for t in self.config['tasks']):
                raise ValueError('请先等待连接、导出或缓存任务完成后再清理。')
            if any(j['status'] == 'running'
                   for j in self._bk_jobs.values()):
                raise ValueError('正在后台识别，请等识别完成后再清理。')
            self._maintenance = True
            try:
                removed = bk.clear_all(self.config['bookkeeping'], manual=manual)
                storage_removed = storage.clear_chat_data(self)
                removed['storage_files'] = storage_removed['files']
                removed['storage_bytes'] = storage_removed['bytes']
                removed['storage_categories'] = storage_removed['categories']
                # The snapshot the library pointed at is gone; keep the
                # account identity so reconnect/sync can rebuild it and
                # contacts keep matching their scope.
                if self.library and not self.library.get('demo'):
                    self.library = {**self.library, 'root': ''}
                    self.config['library'] = self.library
                self._demo_previous = None
                self._invalidate_connections()
                self.save()
                return removed
            finally:
                self._maintenance = False

    def bookkeeping_clear_all(self, payload):
        removed = self._clear_chat_and_bills()
        return {'removed': removed, **self.bookkeeping_state()}

    # ------------------------------------------------ daily schedule
    # 21:30 sync + parse every customer/supplier session; 03:00 clear
    # chat records and bills.  Local time, once a day each, no catch-up
    # for a missed day (see core/scheduler.py).

    def _scheduler_loop(self):
        while not self._scheduler_stop.wait(20):
            try:
                self._scheduler_tick()
            except Exception:
                pass  # the loop must survive any single tick failure

    def _scheduler_tick(self, now=None):
        now = now or datetime.now()
        # Server auto-run includes sync+parse, so while it is enabled
        # the plain 21:30 parse stands down (no double recognition);
        # the 03:00 clear still runs.
        self._server_auto_tick(now)
        with self.lock:
            state = self.config['bookkeeping']
            settings = state['settings']
            jobs = bk_scheduler.due_jobs(
                now, state.get('schedule'),
                settings.get('auto_parse_enabled', True)
                and not settings.get('server_auto_enabled'),
                settings.get('auto_clear_enabled', True))
        for job in jobs:
            if job == 'parse':
                with self.lock:
                    bk_scheduler.claim_job(
                        self.config['bookkeeping'], job, now)
                    self.save()
                try:
                    result = self.bookkeeping_parse_all({'scheduled': True})
                    summary = (f"解析 {result['succeeded']}/{result['sessions']} "
                               f"个会话，新增 {result['bills_recorded']} 笔账"
                               + (f"，失败：{'、'.join(result['failures'])}"
                                  if result['failures'] else '')
                               + (f"；同步失败：{result['sync_error']}"
                                  if result.get('sync_error') else ''))
                    error = None
                except Exception as exc:
                    summary, error = '', exc
            else:
                try:
                    removed = self._clear_chat_and_bills(manual=False)
                    summary = (f"已清聊天记录和账单 {removed['bills']} 笔，"
                               f"删除本地文件 {removed['storage_files']} 个，"
                               f"保留客户/供应商 {removed['contacts_kept']} 个")
                    error = None
                except Exception as exc:
                    summary, error = '', exc
            with self.lock:
                bk_scheduler.finish_job(
                    self.config['bookkeeping'], job, now,
                    result=summary, error=error)
                self.save()

    def sync_sessions(self, manual=True):
        """Refresh the local WeChat snapshot and wait until it lands."""
        with self.lock:
            lib = self.library
        if not lib or lib.get('demo') or not lib.get('account_dir'):
            return {'skipped': True}
        result = self.reconnect(manual=manual)
        job_id = result.get('job') if isinstance(result, dict) else None
        if not job_id:
            return result
        deadline = time.time() + 900
        while time.time() < deadline:
            with self.lock:
                task = next((t for t in self.config['tasks']
                             if t['id'] == job_id), None)
            if task is None or task['status'] == 'completed':
                return {'job': job_id, 'status': 'completed'}
            if task['status'] in ('failed', 'cancelled', 'interrupted'):
                raise ValueError(task.get('detail') or '同步微信消息失败。')
            if self._scheduler_stop.wait(2):
                raise ValueError('软件正在退出，同步中断。')
        raise ValueError('同步微信消息超时，请检查微信是否已登录。')

    def _bookkeeping_parse_all_sync(self, payload, pre_cleared=False):
        if not self._bk_parse_lock.acquire(blocking=False):
            raise ValueError('正在解析出账，请稍候。')
        try:
            with self.lock:
                has_contacts = bool(self.config['bookkeeping']['contacts'])
            if not has_contacts:
                sync_error = ''
                try:
                    self.sync_sessions(manual=not payload.get('scheduled'))
                except Exception as error:
                    sync_error = str(error)
                summary = bk_scheduler.summarize_parse_results([])
                return {**summary, 'results': [], 'sync_error': sync_error,
                        **self.bookkeeping_state()}
            return bk_scheduler.run_parse_all(
                self, manual=not payload.get('scheduled'),
                full=bool(payload.get('full')), pre_cleared=pre_cleared,
                day=payload.get('day'),
                contact_ids=payload.get('contact_ids'))
        finally:
            self._bk_parse_lock.release()

    def bookkeeping_parse_all(self, payload):
        """Sync, then parse every customer+supplier session into bills.

        Runs as a background job so switching menus never interrupts
        it; the scheduled 21:30 run (already on the scheduler thread)
        waits for the job so its summary is recorded as before.  Its
        sync must not lift the 03:00 automatic clear's watermark; a
        manual 立即解析 sync counts as the user reconnecting.
        """
        payload = dict(payload or {})
        while True:
            with self.lock:
                state = self.config['bookkeeping']
                contacts = [dict(c) for c in state['contacts']]
                day = str(payload.get('day') or payload.get('start')
                          or state['settings'].get('bookkeeping_date')
                          or bk.today())[:10]
            # Pin the day and target list that prepare() clears:
            # syncing can take minutes, and switching the bookkeeping
            # date or adding a contact meanwhile must not make the
            # recognition run on a different day / uncleared contact
            # than the one whose old bills were just removed.
            payload['day'] = day
            payload['contact_ids'] = [c['id'] for c in contacts]

            def prepare(contacts=contacts, day=day):
                # 点解析先清旧账: reset every target before syncing so
                # the list immediately shows 识别中 with zero amounts.
                if contacts:
                    with self.lock:
                        bk.reset_recognition(
                            self.config['bookkeeping'],
                            [c['id'] for c in contacts], day=day,
                            status='recognizing')
                        self.save()

            try:
                job = self._start_bk_job(
                    'parse_all', '立即解析出账',
                    [c['id'] for c in contacts] or ['__parse_all__'],
                    lambda payload=payload, contacts=contacts:
                        self._bookkeeping_parse_all_sync(
                            payload, pre_cleared=bool(contacts)),
                    prepare=prepare)
                break
            except BkJobBusy:
                if not payload.get('scheduled'):
                    raise
                # 21:30 定时解析撞上手动识别: wait for it, then run
                # the full parse.  Returning the manual job's result
                # (the old behaviour) recorded a bogus summary and
                # silently skipped tonight's parse for every other
                # session, with no retry until tomorrow.
                with self._bk_jobs_lock:
                    running = [j for j in self._bk_jobs.values()
                               if j['status'] == 'running']
                joined = False
                for other in running:
                    thread = other.get('thread')
                    if thread is not None:
                        thread.join()
                        joined = True
                if not joined:
                    # Job registered but its thread not started yet
                    # (prepare still running): don't busy-spin.
                    time.sleep(0.2)
        if payload.get('scheduled'):
            thread = self._bk_jobs.get(job['id'], {}).get('thread')
            if thread is not None:
                thread.join()
            done = self._bk_jobs.get(job['id'], {})
            if done.get('status') == 'failed':
                raise ValueError(done.get('error') or '定时解析失败。')
            return done.get('result') or {}
        return self._bk_job_started(job)

    def bookkeeping_remove_contact(self, payload):
        with self.lock:
            bk.remove_contact(self.config['bookkeeping'], payload.get('id'))
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_save_product(self, payload):
        with self.lock:
            state = self.config['bookkeeping']
            state.setdefault('products', [])
            bk.save_product(state, payload.get('product') or {})
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_delete_product(self, payload):
        with self.lock:
            state = self.config['bookkeeping']
            state.setdefault('products', [])
            bk.delete_product(state, str(payload.get('product_id') or ''))
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_import_products(self, payload):
        with self.lock:
            state = self.config['bookkeeping']
            state.setdefault('products', [])
            added = bk.import_products_from_bills(state)
            self.save()
            return {'imported': added, **self.bookkeeping_state()}

    _bk_image_key_lock = __import__('threading').Lock()
    _bk_streams = {}


    def _bk_image_urls(self, messages, scope, settings):
        """Resolve image messages to data URLs via the verified local
        preview path, scanning for the per-account .dat key once on the
        first miss (serialised across concurrent sessions)."""
        image_urls, unavailable, key_scan_tried = {}, 0, False
        if not (settings.get('include_images')
                and settings.get('analysis_mode') == 'ai'):
            return image_urls, unavailable
        for msg in messages:
            if msg.get('kind') != 'image':
                continue
            if len(image_urls) >= 1000:
                unavailable += 1
                continue
            hint = {'scope': scope, 'session': msg.get('_bk_session'),
                    'shard': msg.get('shard'), 'local_id': msg.get('local_id'),
                    'server_id': str(msg.get('server_id')), 'kind': 'image'}
            try:
                result = self.preview_media(hint)
                if not result.get('url') and not key_scan_tried:
                    key_scan_tried = True
                    with self._bk_image_key_lock:
                        result = self.preview_media({**hint, 'retry': True})
            except Exception:
                result = {}
            url = result.get('url') or ''
            if url.startswith('data:image/'):
                image_urls[bk.message_id(msg)] = _bk_jpeg_data_url(url) or url
            else:
                unavailable += 1
        return image_urls, unavailable

    def _analyze_contact(self, payload, auto_review=True,
                         pre_cleared=False, prepared=False):
        # 点识别/重新识别第一步先清旧账: every recognition entry
        # point first removes the old bills in its scope (single
        # message: that message's bills; otherwise the contact's
        # bills for the bookkeeping day, adjustments included,
        # hand-edited/confirmed ones too) and resets the list status
        # to 识别中 with zero amounts, then recognises the day from
        # scratch.  A failure therefore never leaves a stale amount
        # posing as the new result.  Batch runs clear every target
        # up front and pass pre_cleared so contacts are not reset
        # again mid-batch.
        single = bool(payload.get('message_id'))
        with self.lock:
            state = self.config['bookkeeping']
            contact = next((c for c in state['contacts']
                            if c.get('id') == payload.get('contact_id')),
                           None)
            if contact and not prepared:
                day = str(payload.get('day') or payload.get('start')
                          or state['settings'].get('bookkeeping_date')
                          or bk.today())[:10]
                if single:
                    bk.clear_message_bills(
                        state, contact['id'], payload.get('message_id'))
                    contact['no_bill_message_ids'] = [
                        mid for mid in
                        contact.get('no_bill_message_ids', [])
                        if str(mid) != str(payload.get('message_id'))]
                    contact['recognition_status'] = 'recognizing'
                    contact['recognition_day'] = day
                    contact['recognition_error'] = ''
                elif not pre_cleared:
                    bk.reset_recognition(state, [contact['id']], day=day,
                                         status='recognizing')
                self.save()
        try:
            return self._analyze_contact_inner(payload, auto_review)
        except Exception as error:
            with self.lock:
                state = self.config['bookkeeping']
                live = next((c for c in state['contacts']
                             if c.get('id') == payload.get('contact_id')),
                            None)
                if live:
                    # Old bills were cleared before recognition
                    # started; failure stays 未识别 with the reason
                    # so the user can simply recognise again.
                    live['recognition_status'] = 'unrecognized'
                    live['recognition_error'] = str(error)[:300]
                    self._bk_progress.pop(live['id'], None)
                    self.save()
            raise

    def _analyze_contact_inner(self, payload, auto_review=True):
        with self.lock:
            state = self.config['bookkeeping']
            contact = next((c for c in state['contacts']
                            if c.get('id') == payload.get('contact_id')), None)
            if not contact:
                raise ValueError('未找到该客户/供应商，请刷新列表。')
            contact, settings = dict(contact), dict(state['settings'])
            products = [dict(p) for p in state.get('products', [])]
            learning_examples = bk._normalize_learning_examples(
                state.get('learning_examples'))
            scope, epoch = self._bk_scope(), self._library_epoch
            cleared_at = state.get('cleared_at') or 0
            if contact.get('scope') not in (scope, None):
                raise ValueError('该联系人属于另一个微信账号，请切换账号后再分析。')
        # Recognition is always exactly one bookkeeping day (the date
        # switcher's day, default today): only that day's messages are
        # loaded and recognised, never the whole history.  A legacy
        # start/end range collapses to its start day.
        day = str(payload.get('day') or payload.get('start')
                  or settings.get('bookkeeping_date') or bk.today())[:10]
        try:
            day_start, day_end = bk.day_bounds(day)
        except ValueError:
            raise ValueError('记账日期无效。')
        options = {'start': day_start, 'end': day_end - 1}
        if cleared_at:
            # Cleared chat records never come back into recognition,
            # even if a date range covering them is picked by hand.
            options['start'] = max(options['start'], cleared_at + 1)
        messages = []
        with self._read_session(contact['session'], scope) as (archive, _):
            for msg in archive.messages(contact['session'], options):
                # Customers bill from their messages; suppliers bill from
                # the messages I sent them (reversed).
                if contact['role'] == 'supplier':
                    if not msg.get('is_sender'):
                        continue
                elif msg.get('is_sender'):
                    continue
                if msg.get('kind') in ('text', 'image', None) and \
                        (msg.get('kind') == 'image' or (msg.get('text') or '').strip()):
                    messages.append(msg)
                if len(messages) > 20000:
                    raise ValueError('该会话当天消息超过 20000 条，无法一次分析。')
        # Defence in depth: whatever the archive returned, only the
        # bookkeeping day's messages are recognised.
        messages = bk.messages_on_day(
            bk.messages_after_clear(messages, cleared_at), day)
        single_id = str(payload.get('message_id') or '')
        single_context = []
        if single_id:
            index = next((i for i, m in enumerate(messages)
                          if bk.message_id(m) == single_id), None)
            if index is None:
                raise ValueError('未找到这条聊天记录（可能不在记账日期当天，'
                                 '或不是该角色的记账方向）。')
            single_context = messages[max(0, index - 3):index]
            messages = [messages[index]]
        # Incremental recognition: by default only messages after the
        # last recognised one are sent to the model, plus the last
        # batch (10) re-checked so bills the model omitted at the
        # tail last time get another chance instead of being skipped
        # forever behind the watermark.  payload full=True re-scans
        # the whole day.  A watermark from a later day (viewing an
        # earlier day) does not apply.
        full = bool(payload.get('full')) and not single_id
        context_messages = list(single_context)
        incremental = False
        watermark_time = contact.get('last_recognized_time') or 0
        if not full and watermark_time < day_end and (
                contact.get('last_recognized_message_id') or watermark_time):
            context_messages, messages = bk.incremental_slice(
                messages, contact, overlap=10)
            incremental = True
        for msg in messages + context_messages:
            msg['_bk_session'] = contact['session']
        if incremental and not messages:
            with self.lock:
                live = next((c for c in self.config['bookkeeping']['contacts']
                             if c.get('id') == contact['id']), None)
                if live:
                    live['recognition_status'] = 'recognized'
                    live['recognition_day'] = day
                    self.save()
                result = self.bookkeeping_state()
            return {'found': 0, 'bills_recorded': 0, 'problems': 0,
                    'skipped_duplicates': 0, 'scanned': 0, 'images_sent': 0,
                    'images_unavailable': 0, 'images_dropped': False,
                    'model_used': 2 if contact['role'] == 'supplier' else 1,
                    'mismatch_pairs': 0, 'review': {}, 'batches': 0,
                    'batches_done': 0, 'failed_batches': [],
                    'incremental': True, 'no_new_messages': True, **result}
        region = payload.get('region') if payload.get('region') in bk.REGIONS else 'mo'
        source_updates = []
        if contact['role'] == 'supplier':
            # Older bills have truncated originals and no media hashes. Read
            # their original messages before matching historical forwards.
            with self.lock:
                customer_contacts = [dict(c) for c in self._bk_visible(
                    self.config['bookkeeping']['contacts']) if c['role'] == 'customer']
            for customer_contact in customer_contacts:
                with self._read_session(customer_contact['session'], scope) as (archive, _):
                    for msg in archive.messages(customer_contact['session'], options):
                        if not msg.get('is_sender'):
                            source_updates.append((customer_contact['id'], bk.message_source(msg)))
            # Supplier bills are recognised by model 2 (customer bills by
            # model 1); forwards are then matched to customer originals.
            image_urls, images_unavailable = self._bk_image_urls(
                messages, scope, settings)
            bill_datas, info = bk.analyze_messages(
                contact['role'], contact['display'], messages, settings,
                image_urls, products=products, default_region=region,
                learning_examples=learning_examples,
                context_messages=context_messages,
                confirmed_no_bill_ids=contact.get('no_bill_message_ids'),
                last_model_by_message=contact.get('last_model_by_message'),
                single=bool(single_id),
                progress=lambda p: self._bk_progress.__setitem__(
                    contact['id'], {'display': contact['display'], **p}))
            # Messages the model produced nothing for still need a forward
            # record so matching/ledger can account for them.
            covered = {d['source_message_ids'][0] for d in bill_datas}
            if not single_id:
                no_bill = set(info.get('no_bill_message_ids') or [])
                bill_datas.extend(
                    d for d in bk.supplier_forwards(messages, region)
                    if d['source_message_ids'][0] not in covered
                    and d['source_message_ids'][0] not in no_bill)
        else:
            image_urls, images_unavailable = self._bk_image_urls(messages, scope, settings)
            bill_datas, info = bk.analyze_messages(
                contact['role'], contact['display'], messages, settings, image_urls,
                products=products, default_region=region,
                learning_examples=learning_examples,
                context_messages=context_messages,
                confirmed_no_bill_ids=contact.get('no_bill_message_ids'),
                last_model_by_message=contact.get('last_model_by_message'),
                single=bool(single_id),
                progress=lambda p: self._bk_progress.__setitem__(
                    contact['id'], {'display': contact['display'], **p}))
        with self.lock:
            if epoch != self._library_epoch:
                raise ValueError('分析期间账号已更换，本次结果未保存，请重新分析。')
            state = self.config['bookkeeping']
            live = next((c for c in state['contacts']
                         if c.get('id') == contact['id']), None)
            if not live:
                raise ValueError('该联系人已被移除，本次结果未保存。')
            source_index = {(cid, source['source_message_ids'][0]): source
                            for cid, source in source_updates}
            for bill in state['bills']:
                source = source_index.get((bill.get('contact_id'),
                    (bill.get('source_message_ids') or [''])[0]))
                if source:
                    bill.update(source)
            recorded, skipped = bk.record_bills(state, live, bill_datas)
            if contact['role'] == 'supplier':
                # Hand-edited legacy supplier bills still need original identity.
                originals = {d['source_message_ids'][0]: d for d in bill_datas}
                for bill in state['bills']:
                    if bill.get('contact_id') == live['id']:
                        original = originals.get((bill.get('source_message_ids') or [''])[0])
                        if original:
                            for key in ('source_text', 'source_time', 'source_kind',
                                        'source_timestamp', 'source_media_hashes'):
                                bill[key] = original[key]
            bk.reconcile_supplier_bills(state)
            # Inconsistent pairs are only flagged 待复查 here; nothing
            # is auto re-recognised or overwritten.  AI pairing runs
            # after batch recognition (bookkeeping_analyze_all).
            mismatch_pairs = bk.matched_mismatches(state)
            # The bookkeeping date stays where the user put it; bills
            # belong to their message's day, which is the day just
            # recognised.
            # Confirmed-no-bill marks: second AI pass produced
            # nothing, so the message is truly not a bill; messages
            # that did produce bills lose any stale mark.
            produced = {d['source_message_ids'][0] for d in bill_datas}
            marks = [mid for mid in live.get('no_bill_message_ids', [])
                     if mid not in produced]
            for mid in info.get('no_bill_message_ids') or []:
                if mid not in marks and mid not in produced:
                    marks.append(mid)
            live['no_bill_message_ids'] = marks[-2000:]
            # Model rotation state: remember which model slot saw
            # each message last so the next re-recognition (single,
            # uncertain, no-bill) alternates to the other model.
            slots = dict(live.get('last_model_by_message') or {})
            slots.update(info.get('model_by_message') or {})
            live['last_model_by_message'] = dict(
                list(slots.items())[-2000:])
            # Single re-recognition cleared the message's old bill
            # before starting, so finding no bill leaves nothing stale.
            failed_batches = info.get('failed_batches') or []
            if failed_batches:
                # Partial failure: the new bills that did land stay,
                # but the contact is 未识别 with the reason so it is
                # clear the day is incomplete and can be re-run
                # (which clears first, so nothing doubles).
                live['recognition_status'] = 'unrecognized'
                live['recognition_error'] = '；'.join(
                    f"第{b.get('batch')}批识别失败：{b.get('error')}"
                    for b in failed_batches)[:300]
            else:
                live['recognition_status'] = 'recognized'
                live['recognition_error'] = ''
            live['recognition_day'] = day
            live['last_analyzed_at'] = int(time.time())
            if messages:
                live['last_message_time'] = max(
                    (m.get('create_time') or 0) for m in messages)
                # Advance the incremental watermark only over the
                # contiguous successful prefix: a failed batch stays
                # ahead of the watermark and is retried next time,
                # while bills from later successful batches are kept.
                failed_ids = {mid for batch in info.get('failed_batches', [])
                              for mid in batch.get('message_ids', [])}
                advance = None
                for msg in messages:
                    if bk.message_id(msg) in failed_ids:
                        break
                    advance = msg
                if advance is not None and (
                        (advance.get('create_time') or 0)
                        >= (live.get('last_recognized_time') or 0)):
                    live['last_recognized_message_id'] = bk.message_id(advance)
                    live['last_recognized_time'] = advance.get('create_time') or 0
            self._bk_progress.pop(contact['id'], None)
            self.save()
        review = {}
        if auto_review:
            try:
                review = self.bookkeeping_ai_review_mismatches(
                    {}).get('review_result', {})
            except Exception:
                review = {}
        with self.lock:
            result = self.bookkeeping_state()
        return {'found': sum(len(d['items']) for d in bill_datas),
                'bills_recorded': len(recorded),
                'problems': sum(bk.bill_problems(b) for b in recorded),
                'skipped_duplicates': skipped,
                'scanned': len(messages), 'images_sent': info['images'],
                'images_unavailable': images_unavailable,
                'images_dropped': info.get('images_dropped', False),
                'model_used': info.get('model_used', 1),
                'mismatch_pairs': len(mismatch_pairs),
                'review': review,
                'batches': info['batches'],
                'batches_done': info.get('batches_done', info['batches']),
                'failed_batches': info.get('failed_batches', []),
                'incremental': incremental, 'no_new_messages': False,
                'single': bool(single_id),
                'empty_retries': info.get('empty_retries', 0),
                'retried_message_ids': info.get('retried_message_ids', []),
                'uncertain_retried_message_ids': info.get(
                    'uncertain_retried_message_ids', []),
                'uncertain_resolved_message_ids': info.get(
                    'uncertain_resolved_message_ids', []),
                'no_bill_message_ids': info.get('no_bill_message_ids', []),
                **result}

    def _start_analyze_job(self, payload, kind, label):
        payload = dict(payload or {})
        with self.lock:
            state = self.config['bookkeeping']
            contact = next((c for c in state['contacts']
                            if c.get('id') == payload.get('contact_id')),
                           None)
            if not contact:
                raise ValueError('未找到该客户/供应商，请刷新列表。')
            contact = dict(contact)
            day = str(payload.get('day') or payload.get('start')
                      or state['settings'].get('bookkeeping_date')
                      or bk.today())[:10]

        def prepare():
            # First step is clearing the old bills (single message:
            # that message's; otherwise the contact's for the day)
            # and resetting the list to 识别中/zero, synchronously,
            # so the returned state already reflects it.
            with self.lock:
                state = self.config['bookkeeping']
                live = next((c for c in state['contacts']
                             if c.get('id') == contact['id']), None)
                if not live:
                    raise ValueError('未找到该客户/供应商，请刷新列表。')
                if payload.get('message_id'):
                    bk.clear_message_bills(
                        state, live['id'], payload.get('message_id'))
                    live['no_bill_message_ids'] = [
                        mid for mid in live.get('no_bill_message_ids', [])
                        if str(mid) != str(payload.get('message_id'))]
                    live['recognition_status'] = 'recognizing'
                    live['recognition_day'] = day
                    live['recognition_error'] = ''
                else:
                    bk.reset_recognition(state, [live['id']], day=day,
                                         status='recognizing')
                self.save()

        # Pin the cleared day into the payload: the inner recognition
        # must not re-read a bookkeeping date the user switched to
        # after prepare() cleared this day's bills.
        payload['day'] = day
        job = self._start_bk_job(
            kind, label, [contact['id']],
            lambda: self._analyze_contact(payload, prepared=True),
            prepare=prepare,
            detail=str(payload.get('message_id') or ''))
        return self._bk_job_started(job)

    def bookkeeping_analyze(self, payload):
        return self._start_analyze_job(payload, 'analyze', '识别')

    def bookkeeping_analyze_message(self, payload):
        """Re-recognise one chat message (with context), in background."""
        if not payload.get('message_id'):
            raise ValueError('缺少要重新识别的聊天记录。')
        return self._start_analyze_job(
            payload, 'analyze_message', '重新识别这一条')

    def bookkeeping_analyze_all(self, payload):
        """Batch recognition as a background job (see _start_bk_job)."""
        payload = dict(payload or {})
        role = payload.get('role') if payload.get('role') in bk.ROLES else None
        with self.lock:
            state = self.config['bookkeeping']
            contacts = [dict(c) for c in state['contacts']
                        if role is None or c['role'] == role]
            day = str(payload.get('day') or payload.get('start')
                      or state['settings'].get('bookkeeping_date')
                      or bk.today())[:10]
        if not contacts:
            raise ValueError('列表里还没有会话，请先添加。')
        # Pin day + targets prepare() clears (see bookkeeping_parse_all):
        # queued contacts start minutes later and must recognise the
        # cleared day, not a date switched to in the meantime.
        payload['day'] = day
        payload['contact_ids'] = [c['id'] for c in contacts]

        def prepare():
            with self.lock:
                bk.reset_recognition(
                    self.config['bookkeeping'],
                    [c['id'] for c in contacts], day=day,
                    status='recognizing')
                self.save()

        job = self._start_bk_job(
            'analyze_all', '批量识别', [c['id'] for c in contacts],
            lambda: self._bookkeeping_analyze_all_sync(
                payload, pre_cleared=True),
            prepare=prepare)
        return self._bk_job_started(job)

    def _bookkeeping_analyze_all_sync(self, payload, pre_cleared=False):
        """Batch recognition: one AI call per session (whole conversation
        plus images), all sessions concurrently."""
        from concurrent.futures import ThreadPoolExecutor
        role = payload.get('role') if payload.get('role') in bk.ROLES else None
        wanted = payload.get('contact_ids')
        wanted = {str(i) for i in wanted} if wanted else None
        with self.lock:
            contacts = [dict(c) for c in self.config['bookkeeping']['contacts']
                        if (role is None or c['role'] == role)
                        and (wanted is None or c['id'] in wanted)]
            day = str(payload.get('day') or payload.get('start')
                      or self.config['bookkeeping']['settings'].get(
                          'bookkeeping_date') or bk.today())[:10]
        if not contacts:
            raise ValueError('列表里还没有会话，请先添加。')
        # 点识别先清旧账: every target contact's bills for the day
        # are removed and the list reset to 识别中/zero amounts
        # before any recognition starts, so failures cannot leave
        # stale totals behind and re-runs never mix old and new.
        # The background entry point already did this synchronously
        # (pre_cleared); doing it again here could delete bills a
        # concurrent job just produced for an overlapping target.
        if not pre_cleared:
            with self.lock:
                bk.reset_recognition(
                    self.config['bookkeeping'],
                    [c['id'] for c in contacts], day=day,
                    status='recognizing')
                self.save()
        def work(contact):
            try:
                result = self._analyze_contact(
                    {'contact_id': contact['id'], 'day': day,
                     'full': bool(payload.get('full'))},
                    auto_review=False, pre_cleared=True)
                return {'contact_id': contact['id'], 'display': contact['display'],
                        'found': result['found'],
                        'bills_recorded': result['bills_recorded'],
                        'problems': result['problems'],
                        'images_sent': result['images_sent'],
                        'images_unavailable': result['images_unavailable'],
                        'images_dropped': result.get('images_dropped', False),
                        'mismatch_pairs': result.get('mismatch_pairs', 0),
                        'batches': result.get('batches', 0),
                        'failed_batches': result.get('failed_batches', []),
                        'incremental': result.get('incremental', False),
                        'no_bill': len(result.get('no_bill_message_ids')
                                       or []),
                        'no_new_messages': result.get('no_new_messages', False)}
            except Exception as error:
                return {'contact_id': contact['id'], 'display': contact['display'],
                        'error': str(error)}
        with ThreadPoolExecutor(max_workers=min(4, len(contacts))) as pool:
            results = list(pool.map(work, contacts))
        # Step 2: after both sides are recognised separately, AI pairs
        # customer/supplier bills.  Failure never loses recognised
        # bills; it is recorded and can be retried from 对不上的账/设置.
        pairing, pairing_error = {}, ''
        try:
            pairing = self.bookkeeping_ai_pair({})
        except Exception as error:
            pairing_error = str(error)
        # Step 3: inconsistent pairs go through automatic AI review
        # and are settled without any human action.  Review failure
        # keeps both original bills flagged for the next parse retry.
        review, review_error = {}, ''
        try:
            review = self.bookkeeping_ai_review_mismatches(
                {}).get('review_result', {})
        except Exception as error:
            review_error = str(error)
        with self.lock:
            state = self.bookkeeping_state()
        return {'results': results,
                'found': sum(r.get('found', 0) for r in results),
                'bills_recorded': sum(r.get('bills_recorded', 0)
                                      for r in results),
                'failed': sum(1 for r in results if r.get('error')),
                'failed_batches': sum(len(r.get('failed_batches') or [])
                                       for r in results),
                'pairing': pairing.get('pairing_result', {}),
                'pairing_error': pairing_error,
                'review': review, 'review_error': review_error, **state}

    def _bk_bill(self, bill_id, customer_source=False):
        bill = next((b for b in self.config['bookkeeping']['bills']
                     if b.get('id') == bill_id), None)
        if not bill:
            raise ValueError('未找到该账单。')
        if customer_source and bill.get('role') == 'supplier':
            bk.reconcile_supplier_bills(self.config['bookkeeping'])
            source_id = bill.get('matched_customer_bill_id')
            if source_id:
                return next(b for b in self.config['bookkeeping']['bills'] if b['id'] == source_id)
            raise ValueError('该转发尚未匹配客户原单，请先核查原消息。')
        return bill

    def bookkeeping_ai_match_forwards(self, payload):
        import copy

        with self.lock:
            state = self.config['bookkeeping']
            settings = dict(state['settings'])
            scope, epoch = self._bk_scope(), self._library_epoch
            visible = self._bk_visible(state['bills'])
            bk.reconcile_supplier_bills({'bills': visible})
            day = payload.get('day') or settings['bookkeeping_date']
            bill_id = payload.get('id')
            customers = [b for b in visible if b.get('role') == 'customer'
                         and not b.get('void') and not b.get('dup_suppressed')]
            jobs = []
            for bill in visible:
                if (bill.get('role') != 'supplier' or bill.get('void')
                        or bill.get('dup_suppressed') or bill.get('match_status') == 'matched'):
                    continue
                if (bill['id'] == bill_id if bill_id else bill.get('date') == day):
                    jobs.append(copy.deepcopy((bill, bk.forward_ai_candidates(bill, customers))))
            if jobs and not settings.get('api_key'):
                raise ValueError('请先在「设置 → AI 记账设置」填写 API Key。')

        def compare(job):
            forward, candidates = job
            try:
                urls = {}
                if forward.get('source_kind') == 'image':
                    for bill in (forward, *candidates):
                        mid = (bill.get('source_message_ids') or [''])[0].split(':', 2)
                        if len(mid) != 3 or not bill.get('session'):
                            continue
                        preview = self.preview_media({
                            'scope': scope, 'session': bill['session'], 'kind': 'image',
                            'shard': int(mid[0]), 'local_id': int(mid[1]), 'server_id': mid[2]})
                        url = preview.get('url', '')
                        if url.startswith('data:image/'):
                            urls[bill['id']] = _bk_jpeg_data_url(url) or url
                return forward['id'], bk.suggest_forward_match(settings, forward, candidates, urls), None
            except Exception as error:
                return forward['id'], None, str(error)

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(compare, jobs))
        errors = [error for _, _, error in results if error]
        if results and len(errors) == len(results):
            raise ValueError(errors[0])

        with self.lock:
            if epoch != self._library_epoch:
                raise ValueError('核对期间账号已切换，请重新核对。')
            state = self.config['bookkeeping']
            bk.reconcile_supplier_bills(state)
            by_id = {b['id']: b for b in self._bk_visible(state['bills'])}
            suggested = 0
            for identity, suggestion, error in results:
                bill = by_id.get(identity)
                if error or not bill or bill.get('void') or bill.get('dup_suppressed'):
                    continue
                bill.pop('ai_match_suggestion', None)
                customer = by_id.get(suggestion['customer_bill_id']) if suggestion else None
                if (bill.get('match_status') != 'matched' and customer
                        and not customer.get('void') and not customer.get('dup_suppressed')
                        and customer.get('forward_status') == 'missing'):
                    bill['ai_match_suggestion'] = suggestion
                    suggested += 1
            if results:
                self.save()
            return {**self.bookkeeping_state(), 'ai_suggested': suggested,
                    'ai_checked': len(results) - len(errors), 'ai_failed': len(errors)}

    def bookkeeping_match_forward(self, payload):
        with self.lock:
            state = self.config['bookkeeping']
            bk.reconcile_supplier_bills(state)
            bill = self._bk_bill(payload.get('id'))
            customer = self._bk_bill(payload.get('customer_bill_id'))
            if (bill.get('role') != 'supplier' or customer.get('role') != 'customer'
                    or bill.get('void') or customer.get('void')
                    or bill.get('dup_suppressed') or customer.get('dup_suppressed')
                    or bill.get('scope') != customer.get('scope')
                    or bill not in self._bk_visible(state['bills'])):
                raise ValueError('请选择同一账号的有效客户原单。')
            if (customer.get('source_time') or customer.get('date', '')) > (
                    bill.get('source_time') or bill.get('date', '')):
                raise ValueError('客户原单时间晚于转发时间，请重新核查。')
            if any(b.get('matched_customer_bill_id') == customer['id']
                   and b['id'] != bill['id'] and not b.get('void') and not b.get('dup_suppressed')
                   for b in state['bills']):
                raise ValueError('该客户原单已对应另一条转发。')
            bill['manual_customer_bill_id'] = customer['id']
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_ai_review_mismatches(self, payload):
        """Automatic AI review: every inconsistent pair is re-recognised
        by both models and settled in place (AI已复查修正).  Failures
        keep both original bills, flagged 待复查, retried next parse."""
        with self.lock:
            state = self.config['bookkeeping']
            settings = dict(state['settings'])
            products = copy.deepcopy(state['products'])
            scope = self._bk_scope()
            bk.reconcile_supplier_bills(state)
            pairs = [(copy.deepcopy(c), copy.deepcopy(sup))
                     for c, sup in bk.matched_mismatches(state)]
        reviewed, failed = 0, []
        for customer, supplier in pairs:
            url = ''
            if supplier.get('source_kind') == 'image' or \
                    customer.get('source_kind') == 'image':
                for bill in (customer, supplier):
                    mid = (bill.get('source_message_ids') or [''])[0].split(':', 2)
                    if len(mid) != 3 or not bill.get('session'):
                        continue
                    try:
                        preview = self.preview_media({
                            'scope': scope, 'session': bill['session'],
                            'kind': 'image', 'shard': int(mid[0]),
                            'local_id': int(mid[1]), 'server_id': mid[2]})
                    except Exception:
                        continue
                    raw = preview.get('url', '')
                    if raw.startswith('data:image/'):
                        url = _bk_jpeg_data_url(raw) or raw
                        break
                if not url:
                    failed.append(supplier['id'])
                    with self.lock:
                        bill = self._bk_bill(supplier['id'])
                        bill['review_error'] = '原图暂时读不出来，下次解析自动重试复查'
                        self.save()
                    continue
            try:
                verdict = bk.ai_review_pair(
                    settings, customer, supplier, products,
                    image_url=url or None)
            except Exception as error:
                failed.append(supplier['id'])
                with self.lock:
                    bill = self._bk_bill(supplier['id'])
                    bill['review_error'] = f'AI复查失败，下次解析自动重试：{error}'
                    self.save()
                continue
            with self.lock:
                state = self.config['bookkeeping']
                by_id = {b['id']: b for b in state['bills']}
                live_c = by_id.get(customer['id'])
                live_s = by_id.get(supplier['id'])
                if not live_c or not live_s:
                    continue
                bk.apply_ai_review(state, live_c, live_s, verdict)
                live_c['updated_at'] = live_s['updated_at'] = int(time.time())
                self.save()
                reviewed += 1
        result = {'reviewed': reviewed, 'failed': len(failed),
                  'pending': len(pairs) - reviewed}
        with self.lock:
            return {**self.bookkeeping_state(), 'review_result': result}

    def bookkeeping_ai_pair(self, payload):
        """AI 配对: after separate recognition, pair remaining
        customer/supplier bills with one AI call.  Local exact
        hash/text pairing runs first; AI handles the rest.  Failure
        is recorded in state['pairing'] and raised; recognised bills
        are never touched."""
        with self.lock:
            state = self.config['bookkeeping']
            settings = dict(state['settings'])
            visible = self._bk_visible(state['bills'])
            bk.reconcile_supplier_bills({'bills': visible})
            customers = [copy.deepcopy(b) for b in visible
                         if b.get('role') == 'customer'
                         and b.get('forward_status') == 'missing'
                         and (b.get('items') or b.get('issues'))]
            suppliers = [copy.deepcopy(b) for b in visible
                         if b.get('role') == 'supplier'
                         and b.get('match_status') in ('unmatched', 'ambiguous')
                         and not b.get('difference_approved')
                         and (b.get('items') or b.get('issues'))]
            epoch = self._library_epoch
        result = {'paired': 0, 'mismatch': 0, 'unmatched': len(suppliers),
                  'customer_missing': len(customers)}
        if customers and suppliers:
            if not settings.get('api_key'):
                error = '请先在「设置 → AI 记账设置」填写 API Key。'
                with self.lock:
                    self.config['bookkeeping']['pairing'] = {
                        'status': 'failed', 'error': error,
                        'at': int(time.time())}
                    self.save()
                raise ValueError(error)
            try:
                pairs = bk.ai_pair_bills(settings, customers, suppliers)
            except Exception as error:
                with self.lock:
                    self.config['bookkeeping']['pairing'] = {
                        'status': 'failed', 'error': str(error),
                        'at': int(time.time())}
                    self.save()
                raise
            with self.lock:
                if epoch != self._library_epoch:
                    raise ValueError('配对期间账号已切换，请重新配对。')
                state = self.config['bookkeeping']
                result['paired'] = bk.apply_ai_pairing(state, pairs)
                summary = bk.reconcile_supplier_bills(state)
                result.update(mismatch=summary['mismatch'],
                              unmatched=summary['unmatched'],
                              customer_missing=summary['customer_missing'])
                state['pairing'] = {'status': 'ok', 'error': '',
                                    'at': int(time.time()), **result}
                self.save()
                return {**self.bookkeeping_state(),
                        'pairing_result': result}
        with self.lock:
            state = self.config['bookkeeping']
            summary = bk.reconcile_supplier_bills(state)
            result.update(mismatch=summary['mismatch'],
                          unmatched=summary['unmatched'],
                          customer_missing=summary['customer_missing'])
            state['pairing'] = {'status': 'ok', 'error': '',
                                'at': int(time.time()), **result}
            self.save()
            return {**self.bookkeeping_state(), 'pairing_result': result}

    def bookkeeping_adjudicate_pair(self, payload):
        """对不上的账: manual trigger of the same automatic AI review
        for one pair (normally it already ran during parse).  The
        verdict is applied to both bills as AI已复查修正."""
        with self.lock:
            state = self.config['bookkeeping']
            bk.reconcile_supplier_bills(state)
            supplier = self._bk_bill(payload.get('id'))
            customer = self._bk_bill(supplier.get('matched_customer_bill_id'))
            settings = dict(state['settings'])
            products = copy.deepcopy(state['products'])
            scope = self._bk_scope()
            customer_copy = copy.deepcopy(customer)
            supplier_copy = copy.deepcopy(supplier)
            bills = [customer_copy, supplier_copy]
        url = ''
        if supplier_copy.get('source_kind') == 'image' or \
                customer_copy.get('source_kind') == 'image':
            for bill in bills:
                mid = (bill.get('source_message_ids') or [''])[0].split(':', 2)
                if len(mid) != 3 or not bill.get('session'):
                    continue
                preview = self.preview_media({
                    'scope': scope, 'session': bill['session'],
                    'kind': 'image', 'shard': int(mid[0]),
                    'local_id': int(mid[1]), 'server_id': mid[2]})
                raw = preview.get('url', '')
                if raw.startswith('data:image/'):
                    url = _bk_jpeg_data_url(raw) or raw
                    break
            if not url:
                raise ValueError('原图暂时读不出来，请先在微信里打开这张图再重试。')
        verdict = bk.ai_review_pair(
            settings, customer_copy, supplier_copy, products,
            image_url=url or None)
        with self.lock:
            state = self.config['bookkeeping']
            by_id = {b['id']: b for b in state['bills']}
            live_c = by_id.get(customer_copy['id'])
            live_s = by_id.get(supplier_copy['id'])
            if not live_c or not live_s:
                raise ValueError('账单已被删除，请刷新。')
            bk.apply_ai_review(state, live_c, live_s, verdict)
            live_c['updated_at'] = live_s['updated_at'] = int(time.time())
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_apply_adjudication(self, payload):
        """人工确认后才把仔细重识别结果应用到两边账单。"""
        with self.lock:
            state = self.config['bookkeeping']
            bk.reconcile_supplier_bills(state)
            supplier = self._bk_bill(payload.get('id'))
            customer = self._bk_bill(
                supplier.get('matched_customer_bill_id'))
            suggestion = supplier.get('adjudication_suggestion') or {}
            if not suggestion.get('items') and not suggestion.get('issues'):
                raise ValueError('没有待确认的重识别结果，请先点「AI 仔细重识别」。')
            for bill in (customer, supplier):
                bill['items'] = copy.deepcopy(suggestion.get('items') or [])
                bill['issues'] = copy.deepcopy(suggestion.get('issues') or [])
                if suggestion.get('region'):
                    bill['region'] = suggestion['region']
                if suggestion.get('recognized_text'):
                    bill['recognized_text'] = suggestion['recognized_text']
                bill['adjudicated_signature'] = suggestion.get('signature')
                bill['recognition_mismatch'] = False
                bill['updated_at'] = int(time.time())
            supplier['previous_recognition'] = {
                'items': copy.deepcopy(suggestion.get('items') or []),
                'issues': copy.deepcopy(suggestion.get('issues') or []),
                'region': supplier.get('region', '')}
            supplier.pop('adjudication_suggestion', None)
            bk.reconcile_supplier_bills(state)
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_resolve_mismatch(self, payload):
        """以客户为准 / 以供应商为准 settle a mismatched pair."""
        side = payload.get('side')
        if side not in ('customer', 'supplier'):
            raise ValueError('请选择以哪边为准。')
        with self.lock:
            state = self.config['bookkeeping']
            bk.reconcile_supplier_bills(state)
            supplier = self._bk_bill(payload.get('id'))
            customer = self._bk_bill(supplier.get('matched_customer_bill_id'))
            signature = bk.pair_signature(customer, supplier)
            own = supplier.get('previous_recognition') or {}
            if side == 'supplier':
                items = copy.deepcopy(own.get('items') or [])
                issues = copy.deepcopy(own.get('issues') or [])
                region = own.get('region') or supplier.get('region', '')
            else:
                items = copy.deepcopy(customer.get('items') or [])
                issues = copy.deepcopy(customer.get('issues') or [])
                region = customer.get('region', '')
            for bill in (customer, supplier):
                bill['items'] = copy.deepcopy(items)
                bill['issues'] = copy.deepcopy(issues)
                if region:
                    bill['region'] = region
            supplier['previous_recognition'] = {
                'items': copy.deepcopy(items),
                'issues': copy.deepcopy(issues), 'region': region}
            supplier.pop('adjudication_suggestion', None)
            for bill in (customer, supplier):
                bill['adjudicated_signature'] = signature
                bill['recognition_mismatch'] = False
                bill['updated_at'] = int(time.time())
            bk.reconcile_supplier_bills(state)
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_ignore_mismatch(self, payload):
        with self.lock:
            bill = self._bk_bill(payload.get('id'))
            bill['mismatch_ignored'] = bool(payload.get('ignored', True))
            bill['updated_at'] = int(time.time())
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_approve_difference(self, payload):
        """认可一笔对不上的账: book a 补差账 on the opposite side so the
        customer/supplier difference flattens. Typical case: the customer
        reported through another channel, I reported it to the supplier,
        so the supplier side is higher."""
        with self.lock:
            state = self.config['bookkeeping']
            bk.reconcile_supplier_bills(state)
            bill = self._bk_bill(payload.get('id'))
            if bill.get('difference_approved'):
                raise ValueError('这笔已经认可补差了。')
            if bill.get('source_kind') == 'adjustment':
                raise ValueError('补差账本身不能再认可。')
            opposite = 'customer' if bill['role'] == 'supplier' else 'supplier'
            adjustment = {
                'id': uuid.uuid4().hex[:12],
                'contact_id': bill.get('contact_id'),
                'role': opposite,
                'display': '补差（认可）',
                'session': bill.get('session'),
                'scope': bill.get('scope'),
                'void': False, 'edited': False, 'supplements': [],
                'created_at': int(time.time()),
                'source_message_ids': [],
                'source_kind': 'adjustment',
                'source_text': f"认可补差：对应{bill.get('display')} "
                               f"{bill.get('source_time') or bill.get('date')} 的账",
                'source_media_hashes': [],
                'source_time': bill.get('source_time') or '',
                'source_timestamp': bill.get('source_timestamp') or 0,
                'date': bill.get('date'),
                'region': bill.get('region') or 'mo',
                'items': copy.deepcopy(
                    bill.get('items')
                    or (bill.get('previous_recognition') or {}).get('items')
                    or []),
                'issues': [],
                'confirmed': True,
                'forward_status': 'matched',
                'match_status': 'matched',
                'adjustment_for': bill['id'],
            }
            if not adjustment['items']:
                raise ValueError('这笔账没有识别出金额，先纠正或补充后再认可。')
            state['bills'].append(adjustment)
            bill['difference_approved'] = True
            bill['adjustment_bill_id'] = adjustment['id']
            bill['updated_at'] = int(time.time())
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_unapprove_difference(self, payload):
        with self.lock:
            state = self.config['bookkeeping']
            bill = self._bk_bill(payload.get('id'))
            adjustment_id = bill.get('adjustment_bill_id')
            state['bills'] = [b for b in state['bills']
                              if b['id'] != adjustment_id]
            bill['difference_approved'] = False
            bill.pop('adjustment_bill_id', None)
            bill['updated_at'] = int(time.time())
            bk.reconcile_supplier_bills(state)
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_edit_bill(self, payload):
        with self.lock:
            state = self.config['bookkeeping']
            bill = self._bk_bill(payload.get('id'))
            if bill.get('void'):
                raise ValueError('已作废的账单不能修改。')
            raw_items = [{'product': i.get('name'), 'amount': i.get('amount'),
                          'source_message_ids': bill.get('source_message_ids', [])}
                         for i in payload.get('items', []) if isinstance(i, dict)
                         and str(i.get('name') or '').strip()]
            items, issues = bk._finish_items(state['products'], raw_items, [])
            bill['items'], bill['issues'] = items, issues
            if payload.get('region') in bk.REGIONS:
                bill['region'] = payload['region']
            bill['edited'] = True
            bill['confirmed'] = not issues and not any(
                item.get('problem') for item in items)
            bk.learn_from_correction(state, bill)
            bill['updated_at'] = int(time.time())
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_void_bill(self, payload):
        with self.lock:
            bill = self._bk_bill(payload.get('id'))
            bill['void'] = True
            bill['updated_at'] = int(time.time())
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_confirm_bill(self, payload):
        """纠正页「确认无误」: bill leaves the correction list."""
        with self.lock:
            bill = self._bk_bill(payload.get('id'))
            bill['confirmed'] = True
            bk.learn_from_correction(self.config['bookkeeping'], bill)
            bill['updated_at'] = int(time.time())
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_restore_duplicate(self, payload):
        with self.lock:
            bill = self._bk_bill(payload.get('id'))
            bill['dup_suppressed'] = False
            bill.pop('dup_of', None)
            bill['updated_at'] = int(time.time())
            self.save()
            return self.bookkeeping_state()

    def bookkeeping_refresh_special_api(self, payload):
        import urllib.request
        with self.lock:
            state = self.config['bookkeeping']
            url = str(payload.get('url') or
                      state['settings'].get('special_api_url') or '').strip()
            if not url.startswith(('http://', 'https://')):
                raise ValueError('请先填写特价/平价接口地址（http/https 开头）。')
            state['settings']['special_api_url'] = url
        request = urllib.request.Request(
            url, headers={'User-Agent': 'Moect/4.15',
                          'Accept': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read(2_000_000)
        except Exception as error:
            raise ValueError(f'接口请求失败：{error}')
        try:
            data = json.loads(raw.decode('utf-8-sig'))
        except Exception:
            raise ValueError('接口返回的不是 JSON，请检查地址。')
        with self.lock:
            state = self.config['bookkeeping']
            result = bk.apply_special_api_data(state, data)
            self.save()
            return {'result': result, 'state': self.bookkeeping_state()}

    def bookkeeping_delete_bill(self, payload):
        with self.lock:
            self._bk_bill(payload.get('id'))
            state = self.config['bookkeeping']
            state['bills'] = [b for b in state['bills']
                              if b.get('id') != payload.get('id')]
            self.save()
            return self.bookkeeping_state()

    def _bookkeeping_supplement_sync(self, payload):
        """补充说明: original message + all supplements re-recognised;
        failure keeps the original bill (Android behaviour)."""
        text = str(payload.get('text') or '').strip()
        if not text:
            raise ValueError('先写补充说明')
        with self.lock:
            state = self.config['bookkeeping']
            bill = self._bk_bill(payload.get('id'))
            if bill.get('void'):
                raise ValueError('已作废的账单不能补充。')
            contact = next((c for c in state['contacts']
                            if c.get('id') == bill.get('contact_id')), None)
            settings = dict(state['settings'])
            products = [dict(p) for p in state['products']]
            supplements = list(bill.get('supplements', [])) + [text]
            source_text = bill.get('source_text', '')
            bill_id, region = bill['id'], bill.get('region') or 'mo'
            last_slots = dict(
                (contact or {}).get('last_model_by_message') or {})
            if bill.get('recognized_by') in (1, 2):
                for mid in bill.get('source_message_ids') or []:
                    last_slots.setdefault(mid, bill['recognized_by'])
            scope, epoch = self._bk_scope(), self._library_epoch
        # Re-recognise from the original message(s) AND their images:
        # a bill that came from a handwritten photo must send the photo
        # again, or the supplement would re-bill from empty text.
        wanted = set(bill.get('source_message_ids') or [])
        messages = []
        if contact and wanted:
            with self._read_session(contact['session'], scope) as (archive, _):
                for msg in archive.messages(contact['session'], {}):
                    if bk.message_id(msg) in wanted:
                        msg['_bk_session'] = contact['session']
                        messages.append(msg)
        if not messages:
            fallback = {'shard': 0, 'local_id': 0,
                        'server_id': (bill.get('source_message_ids')
                                      or [bill_id])[0],
                        'time_str': bill.get('date', ''), 'sender': '',
                        'is_sender': False, 'text': source_text,
                        'kind': 'text'}
            messages = [fallback]
        image_urls, _unavailable = self._bk_image_urls(messages, scope, settings)
        extra = "\n".join(f"补充说明：{item}" for item in supplements)
        bill_datas, _info = bk.analyze_messages(
            bill['role'], bill.get('display', ''), messages, settings,
            image_urls, products=products, default_region=region,
            extra_text=extra, last_model_by_message=last_slots)
        if not bill_datas:
            raise ValueError('补充重新识别没有出账，已保留原账单。')
        with self.lock:
            if epoch != self._library_epoch:
                raise ValueError('分析期间账号已更换，已保留原账单。')
            state = self.config['bookkeeping']
            live = self._bk_bill(bill_id)
            recognized_text = next(
                (d.get('recognized_text') for d in bill_datas
                 if d.get('recognized_text')), '')
            if recognized_text:
                live['recognized_text'] = recognized_text
            live.update(items=[i for d in bill_datas for i in d['items']],
                        issues=[i for d in bill_datas for i in d['issues']],
                        region=bk.detect_region(
                            text, live.get('region') or bill_datas[0]['region']),
                        supplements=supplements, edited=False,
                        recognized_by=bill_datas[0].get('recognized_by'),
                        recognition_note=next(
                            (d.get('recognition_note') for d in bill_datas
                             if d.get('recognition_note')), ''),
                        updated_at=int(time.time()))
            live_contact = next(
                (c for c in state['contacts']
                 if c.get('id') == live.get('contact_id')), None)
            if live_contact is not None:
                slots = dict(live_contact.get('last_model_by_message')
                             or {})
                slots.update(_info.get('model_by_message') or {})
                live_contact['last_model_by_message'] = dict(
                    list(slots.items())[-2000:])
            self.save()
            return self.bookkeeping_state()

    def _ai_chat_all(self, payload, on_chunk=None):
        with self.lock:
            state = self.config['bookkeeping']
            snapshot = {'settings': dict(state['settings']),
                        'products': [dict(p) for p in state['products']],
                        'contacts': [dict(c) for c in self._bk_visible(state['contacts'])],
                        'bills': [dict(b) for b in self._bk_visible(state['bills'])]}
            scope = self._bk_scope()
            cleared_at = state.get('cleared_at') or 0
        # All customer/supplier chat records as context (bounded).
        chunks, total_chars = [], 0
        for contact in snapshot['contacts']:
            lines = []
            try:
                with self._read_session(contact['session'], scope) as (archive, _):
                    bounds = {'start': cleared_at + 1} if cleared_at else {}
                    for msg in archive.messages(contact['session'], bounds):
                        if msg.get('kind') == 'image':
                            body = '[图片]'
                        elif (msg.get('text') or '').strip():
                            body = msg['text'].strip()
                        else:
                            continue
                        who = '我' if msg.get('is_sender') else contact['display']
                        lines.append(f"{msg.get('time_str', '')} {who}：{body}")
            except Exception:
                lines = ['（聊天记录读取失败）']
            chunk = (f"【{bk.ROLE_LABEL[contact['role']]} {contact['display']}】\n"
                     + '\n'.join(lines[-500:]))
            chunks.append(chunk)
            total_chars += len(chunk)
            if total_chars > 150000:
                chunks.append('（聊天记录过长，后面的已截断）')
                break
        bills_lines = []
        for bill in snapshot['bills']:
            if bill.get('void'):
                continue
            items = '，'.join(f"{i['name']} ¥{bk.plain_amount(i)}"
                              for i in bill.get('items', []))
            bills_lines.append(
                f"{bill.get('date')} {bk.ROLE_LABEL.get(bill.get('role'), '')} "
                f"{bill.get('display')} [{bk.REGION_LABEL.get(bill.get('region', ''), '')}] "
                f"{items} 普通合计 ¥{bk.plain_bill_total(bill)}")
        context = ('\n'.join(chunks) + '\n\n【全部账单】\n'
                   + ('\n'.join(bills_lines) or '（暂无账单）'))
        content = bk.ai_chat_all(snapshot, payload.get('messages') or [], context,
                                 on_chunk=on_chunk)
        return {'content': content}

    def bookkeeping_ai_chat_all(self, payload):
        return self._ai_chat_all(payload)

    def bookkeeping_ai_stream_start(self, payload):
        """Start a streaming AI reply; frontend polls for increments."""
        import threading
        import uuid as _uuid
        kind = payload.get('kind') if payload.get('kind') in ('chat', 'chat_all') else 'chat'
        stream_id = _uuid.uuid4().hex[:12]
        entry = {'text': '', 'done': False, 'error': ''}
        self._bk_streams[stream_id] = entry
        def on_chunk(text):
            entry['text'] += text
        def work():
            try:
                if kind == 'chat_all':
                    self._ai_chat_all(payload, on_chunk=on_chunk)
                else:
                    with self.lock:
                        state = self.config['bookkeeping']
                        snapshot = {'settings': dict(state['settings']),
                                    'products': [dict(p) for p in state['products']],
                                    'contacts': [dict(c) for c in self._bk_visible(state['contacts'])],
                                    'bills': [dict(b) for b in self._bk_visible(state['bills'])]}
                    bk.ai_chat(snapshot, payload.get('messages') or [],
                               on_chunk=on_chunk)
            except Exception as error:
                entry['error'] = str(error)
            finally:
                entry['done'] = True
        threading.Thread(target=work, daemon=True).start()
        return {'stream_id': stream_id}

    def bookkeeping_ai_stream_poll(self, payload):
        entry = self._bk_streams.get(payload.get('stream_id'))
        if not entry:
            raise ValueError('流式会话不存在，请重试。')
        offset = int(payload.get('offset') or 0)
        result = {'text': entry['text'][offset:], 'done': entry['done'],
                  'error': entry['error'], 'length': len(entry['text'])}
        if entry['done']:
            self._bk_streams.pop(payload.get('stream_id'), None)
        return result

    def bookkeeping_export_table(self, payload):
        with self.lock:
            state = self.config['bookkeeping']
            snapshot = {'settings': dict(state['settings']),
                        'products': [dict(p) for p in state['products']],
                        'contacts': [dict(c) for c in self._bk_visible(state['contacts'])],
                        'bills': [dict(b) for b in self._bk_visible(state['bills'])]}
            export_dir = Path(self.config['export_dir'])
        day = snapshot['settings'].get('bookkeeping_date') or bk.today()
        mode = payload.get('mode') if payload.get('mode') in ('plain', 'final') else 'plain'
        region = payload.get('region') if payload.get('region') in ('all', 'hk', 'mo') else 'all'
        folder = export_dir / '账单'
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(WECHAT_TIME_ZONE).strftime('%Y%m%d-%H%M%S')
        label = '总账单表格' if mode == 'plain' else '最终结算表格'
        target = folder / f"{label}-{day}-{stamp}.csv"
        target.write_text(bk.render_table_csv(snapshot, day, mode, region),
                          encoding='utf-8')
        return {'path': str(target), 'name': target.name}

    def _bk_snapshot(self):
        with self.lock:
            state = self.config['bookkeeping']
            bk.reconcile_supplier_bills(state)
            return {'settings': dict(state['settings']),
                    'products': [dict(p) for p in state['products']],
                    'contacts': [dict(c) for c in
                                 self._bk_visible(state['contacts'])],
                    'bills': [dict(b) for b in
                              self._bk_visible(state['bills'])]}

    def bookkeeping_excel_data(self, payload):
        snapshot = self._bk_snapshot()
        day = payload.get('date') or \
            snapshot['settings'].get('bookkeeping_date') or bk.today()
        return bk.excel_data(snapshot, str(day)[:10])

    def bookkeeping_export_excel(self, payload):
        snapshot = self._bk_snapshot()
        day = str(payload.get('date') or
                  snapshot['settings'].get('bookkeeping_date')
                  or bk.today())[:10]
        folder = Path(self.config['export_dir']) / '账单'
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"Moect账单-{day}.xlsx"
        target.write_bytes(bk.render_excel(snapshot, day))
        return {'path': str(target), 'name': target.name, 'date': day}

    def bookkeeping_export_html(self, payload):
        """Export the day's bill as an offline HTML file with exactly
        the mobile report page's layout (data embedded, no lock)."""
        snapshot = self._bk_snapshot()
        day = str(payload.get('date') or
                  snapshot['settings'].get('bookkeeping_date')
                  or bk.today())[:10]
        folder = Path(self.config['export_dir']) / '账单'
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"Moect账单-{day}.html"
        target.write_text(bk.render_report_html(snapshot, day),
                          encoding='utf-8')
        return {'path': str(target), 'name': target.name, 'date': day}

    def bookkeeping_excel_bytes(self, day=None):
        snapshot = self._bk_snapshot()
        day = str(day or snapshot['settings'].get('bookkeeping_date')
                  or bk.today())[:10]
        return bk.render_excel(snapshot, day), day

    def bookkeeping_supplement(self, payload):
        """补充说明重识别 also runs in background: switching menus
        must not interrupt it; failure keeps the original bill."""
        text = str((payload or {}).get('text') or '').strip()
        if not text:
            raise ValueError('先写补充说明')
        with self.lock:
            bill = self._bk_bill(payload.get('id'))
            if bill.get('void'):
                raise ValueError('已作废的账单不能补充。')
            target = bill.get('contact_id') or bill['id']
            label = bill.get('display') or '账单'
        job = self._start_bk_job(
            'supplement', f'补充重识别 {label}', [target],
            lambda: self._bookkeeping_supplement_sync(dict(payload)),
            mark_targets_on_error=False,
            detail=f"{payload.get('id')}:"
                   f"{hashlib.sha256(text.encode()).hexdigest()[:12]}")
        return self._bk_job_started(job)

    def bookkeeping_ai_chat(self, payload):
        with self.lock:
            state = self.config['bookkeeping']
            snapshot = {'settings': dict(state['settings']),
                        'products': [dict(p) for p in state['products']],
                        'contacts': [dict(c) for c in self._bk_visible(state['contacts'])],
                        'bills': [dict(b) for b in self._bk_visible(state['bills'])]}
        content = bk.ai_chat(snapshot, payload.get('messages') or [])
        return {'content': content}

    def bookkeeping_export(self, payload):
        with self.lock:
            state = self.config['bookkeeping']
            settings = dict(state['settings'])
            bills = self._bk_visible(state['bills'])
            export_dir = Path(self.config['export_dir'])
        bill_id, role = payload.get('bill_id'), payload.get('role')
        if bill_id:
            bills = [b for b in bills if b.get('id') == bill_id]
            if not bills:
                raise ValueError('未找到该账单。')
        elif role in bk.ROLES:
            bills = [b for b in bills if b['role'] == role]
        if not bills:
            raise ValueError('暂无可导出的账单，请先分析客户/供应商会话出账。')
        fmt = payload.get('format') if payload.get('format') in ('html', 'csv') else 'html'
        folder = export_dir / '账单'
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(WECHAT_TIME_ZONE).strftime('%Y%m%d-%H%M%S')
        if fmt == 'csv':
            name = f"总账单-{stamp}.csv"
            content = bk.render_csv(bills, settings, state['products'])
        elif bill_id:
            name = f"{bk.ROLE_LABEL[bills[0]['role']]}账单-{safe_name(bills[0]['display'])}-{stamp}.html"
            content = bk.render_bill_html(bills[0], settings, state['products'])
        else:
            name = f"总账单-{stamp}.html"
            content = bk.render_ledger_html(bills, settings, state['products'], settings.get('bookkeeping_date') or bk.today())
        target = folder / name
        target.write_text(content, encoding='utf-8')
        return {'path': str(target), 'name': name}

    def bookkeeping_file(self, path):
        """Only files previously exported under the export dir may be opened."""
        target = Path(str(path or '')).resolve()
        root = Path(self.config['export_dir']).resolve()
        if root not in target.parents or not target.is_file():
            raise ValueError('账单文件不存在或不在导出目录中。')
        return target


    def call(self, action, payload):
        handlers={'state':self.state, 'demo':self.demo, 'return_from_demo':self.return_from_demo,'detect':self.detect,
                  'task_session_progress':lambda:self.task_session_progress(payload),
                  'session_stats':lambda:self.session_stats(payload.get('scope')),
                  'preview_incremental':lambda:self.preview_incremental(payload.get('id'), request=payload.get('request')),
                  'cancel_incremental_preview':lambda:self.cancel_incremental_preview(payload.get('request')),
                  'start_incremental':lambda:self.start_incremental(payload.get('token'), payload.get('direction','both')),
                  'startup_reconnect':self.startup_reconnect, 'reconnect':self.reconnect,'logout':self.logout,
                  'avatar':lambda:self.avatar(payload.get('url')),
                  'sessions':self.sessions, 'messages':lambda:self.messages(payload),
                  'hidden_sessions':lambda:self.hidden_sessions(payload.get('scope')),
                  'set_sessions_hidden':lambda:self.set_sessions_hidden(payload),
                  'qce_preview':lambda:self.qce_preview(payload),
                  'preview_media':lambda:self.preview_media(payload),
                  'archive_preferences':lambda:self.archive_preferences(payload),
                  'storage_info':self.get_storage_info,
                  'storage_cleanup':lambda:self.storage_job('storage_cleanup'),
                  'storage_reset':self.reset_storage,
                  'connect':lambda:self.connect(payload.get('accountId')),
                  'export':lambda:self.export(payload),
                  'last_export_sessions':self.last_export_sessions,
                  'account_assets':lambda:self.account_assets(payload),
                  'favorite_preview':lambda:self.favorite_preview(payload),
                  'refresh_assets':lambda:self.refresh_assets(payload),'export_account':lambda:self.export_account(payload),
                  'recover_images':self.recover_images,
                  'cancel':lambda:self.cancel(payload.get('id')),
                  'delete_task':lambda:self.delete_task(payload.get('id')),
                  'delete_tasks':lambda:self.delete_tasks(payload),
                  'tutorial_status':lambda:self.asset_tutorial(payload),
                  'tutorial_seen':lambda:self.asset_tutorial(payload,mark=True),
                  'online_status':lambda:self.online.status(True),
                  'online_check':lambda:self.online.check(payload.get('startup') is True),
                  'notice_focus':lambda:self.online.notice_focus(payload),
                  'notice_read':lambda:self.online.notice_read(payload),
                  'online_image':lambda:self.online.image(payload),
                  'update_download':self.online.download_update,
                  'settings':lambda:self.settings(payload),
                  'bookkeeping_state':lambda:self.bookkeeping_state(),
                  'bookkeeping_progress':lambda:self.bookkeeping_progress(),
                  'bookkeeping_save_settings':lambda:self.bookkeeping_save_settings(payload),
                  'bookkeeping_test_ai':lambda:self.bookkeeping_test_ai(payload),
                  'bookkeeping_api_history':lambda:self.bookkeeping_api_history(payload),
                  'bookkeeping_add_contact':lambda:self.bookkeeping_add_contact(payload),
                  'bookkeeping_remove_contact':lambda:self.bookkeeping_remove_contact(payload),
                  'bookkeeping_clear_all':lambda:self.bookkeeping_clear_all(payload),
                  'bookkeeping_analyze':lambda:self.bookkeeping_analyze(payload),
                  'bookkeeping_analyze_message':lambda:self.bookkeeping_analyze_message(payload),
                  'bookkeeping_analyze_all':lambda:self.bookkeeping_analyze_all(payload),
                  'bookkeeping_parse_all':lambda:self.bookkeeping_parse_all(payload),
                  'bookkeeping_server_auto_run':lambda:self.bookkeeping_server_auto_run(payload),
                  'bookkeeping_ai_match_forwards':lambda:self.bookkeeping_ai_match_forwards(payload),
                  'bookkeeping_match_forward':lambda:self.bookkeeping_match_forward(payload),
                  'bookkeeping_ai_pair':lambda:self.bookkeeping_ai_pair(payload),
                  'bookkeeping_ai_review_mismatches':lambda:self.bookkeeping_ai_review_mismatches(payload),
                  'bookkeeping_adjudicate_pair':lambda:self.bookkeeping_adjudicate_pair(payload),
                  'bookkeeping_apply_adjudication':lambda:self.bookkeeping_apply_adjudication(payload),
                  'bookkeeping_resolve_mismatch':lambda:self.bookkeeping_resolve_mismatch(payload),
                  'bookkeeping_ignore_mismatch':lambda:self.bookkeeping_ignore_mismatch(payload),
                  'bookkeeping_approve_difference':lambda:self.bookkeeping_approve_difference(payload),
                  'bookkeeping_unapprove_difference':lambda:self.bookkeeping_unapprove_difference(payload),
                  'bookkeeping_edit_bill':lambda:self.bookkeeping_edit_bill(payload),
                  'bookkeeping_void_bill':lambda:self.bookkeeping_void_bill(payload),
                  'bookkeeping_delete_bill':lambda:self.bookkeeping_delete_bill(payload),
                  'bookkeeping_restore_duplicate':lambda:self.bookkeeping_restore_duplicate(payload),
                  'bookkeeping_confirm_bill':lambda:self.bookkeeping_confirm_bill(payload),
                  'bookkeeping_refresh_special_api':lambda:self.bookkeeping_refresh_special_api(payload),
                  'bookkeeping_supplement':lambda:self.bookkeeping_supplement(payload),
                  'bookkeeping_ai_chat':lambda:self.bookkeeping_ai_chat(payload),
                  'bookkeeping_ai_chat_all':lambda:self.bookkeeping_ai_chat_all(payload),
                  'bookkeeping_ai_stream_start':lambda:self.bookkeeping_ai_stream_start(payload),
                  'bookkeeping_ai_stream_poll':lambda:self.bookkeeping_ai_stream_poll(payload),
                  'bookkeeping_export_table':lambda:self.bookkeeping_export_table(payload),
                  'bookkeeping_export_excel':lambda:self.bookkeeping_export_excel(payload),
                  'bookkeeping_export_html':lambda:self.bookkeeping_export_html(payload),
                  'bookkeeping_excel_data':lambda:self.bookkeeping_excel_data(payload),
                  'bookkeeping_export':lambda:self.bookkeeping_export(payload),
                  'bookkeeping_save_product':lambda:self.bookkeeping_save_product(payload),
                  'bookkeeping_delete_product':lambda:self.bookkeeping_delete_product(payload),
                  'bookkeeping_import_products':lambda:self.bookkeeping_import_products(payload)}
        if action not in handlers: raise ValueError('不支持的操作')
        return handlers[action]()

    def shutdown(self):
        with self.lock:
            if self._closed:
                return
            self._closed=True
            try:
                self._scheduler_stop.set()
                if self._storage_timer is not None:
                    self._storage_timer.cancel()
                    self._storage_timer = None
                self.online.close()
                for event in self.events.values(): event.set()
                self.pool.shutdown(wait=False,cancel_futures=True)
                self.save()
            finally:
                self._config_file.close()
