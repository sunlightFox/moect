"""Resolve message identities, normalize media, then publish portable references.

The resource-index and structured-reply stages follow QCE's export pipeline;
WeChat ChatName2Id/MessageResourceInfo and DAT decryption remain WeChat-specific.
"""
import hashlib
import os
import re
import sqlite3
import ssl
import stat
import tempfile
import threading
import time
import uuid
import urllib.request
import urllib.error
from itertools import chain
from contextlib import ExitStack, closing
from functools import cached_property, lru_cache, partial
from pathlib import Path
from urllib.parse import urlparse
from .avatars import AvatarStore,image_type
from .data import message_projection
from .media_codec import ImageKeys,MediaCodec,media_type,encrypted_media_variants,is_flac_message
from wx4.reader import reference_text,_xml,normalize_local_type
from wx4.game_emojis import describe_game,from_hash
from .game_emojis import game_image
from wx4.forward import build_forward
from .export_options import RESOURCE_TYPES,export_preferences,is_system_message
from .streaming import json_line, write_payload

HASH=re.compile(r'(?i)(?<![a-f0-9])[a-f0-9]{32}(?![a-f0-9])')
# Start once per run of filename characters; long packed fields can contain no extension.
FILE_CHARS = r'[\w\-.\u4e00-\u9fff ()]'
FILENAME = re.compile(rf'(?<!{FILE_CHARS}){FILE_CHARS}+\.(?:mp4|mov|mkv|webm|jpg|jpeg|png|gif|webp|pic|dat|pdf|docx?|xlsx?|pptx?|zip|txt|silk|mp3)', re.I)
FILE_INDEX = """
    CREATE TABLE files (name TEXT,stem TEXT,path TEXT,scoped INTEGER,modified REAL);
    CREATE INDEX by_name ON files(name);
    CREATE INDEX by_stem ON files(stem);
"""
FORWARD_EXTENSIONS = {'.dat','.pic','.jpg','.jpeg','.png','.gif','.webp','.wxgf','.mp4','.mov','.silk','.mp3','.wav'}
INDEX_EXCLUSIONS = {'.db','.db-wal','.db-shm','.log','.ini'}

def media_url(url):
    try:
        p=urlparse(url);host=(p.hostname or '').lower()
        domains=('qpic.cn','qlogo.cn','weixin.qq.com','wxs.qq.com','wxapp.tc.qq.com','vweixinf.tc.qq.com','vweixin.tc.qq.com')
        return len(url)<=8192 and p.scheme in ('http','https') and not p.username and p.port in (None,80,443) and any(host==d or host.endswith('.'+d) for d in domains)
    except ValueError:return False


def quoted_identifier(value):return '"'+value.replace('"','""')+'"'


def thumbnail_candidate(path,hints):
    stem=path.stem.lower()
    if path.suffix.lower()=='.thumb' or stem.endswith(('_t','.t','_thumb','.thumb')):return True
    base=re.sub(r'(?:_h|\.h|_hd|\.hd)$','',stem)
    return base in hints.get('thumbnail_hashes',[]) and base not in hints.get('main_hashes',[])


class CachedAttachmentUnavailable(OSError):
    pass


def read_cached(read, *args):
    try:
        return read(*args)
    except OSError as error:
        raise CachedAttachmentUnavailable('本机附件已清理或暂时无法读取。') from error


def media_index_rows(bases, cancel, *, forward=False):
    seen = set()
    deadline = time.monotonic() + 12
    remaining = 200000
    for base, scoped in bases:
        if not base or not Path(base).is_dir():
            continue
        allowed = Path(base).resolve()
        if allowed in seen:
            continue
        seen.add(allowed)
        pending = [allowed]
        while pending:
            cancel()
            directory = pending.pop()
            children = []
            try:
                # DirEntry reuses the metadata returned by Windows directory enumeration.
                # Never traverse symlinks or junctions into unrelated directories.
                with os.scandir(directory) as entries:
                    for entry in entries:
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if stat.S_ISLNK(info.st_mode):
                            continue
                        reparse = getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        if reparse and not Path(entry.path).resolve().is_relative_to(allowed):
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            if not reparse:
                                children.append(entry.path)
                            continue
                        if not stat.S_ISREG(info.st_mode):
                            continue
                        if forward:
                            if not remaining or time.monotonic() >= deadline:
                                return
                            remaining -= 1
                        name = entry.name.casefold()
                        stem, suffix = os.path.splitext(name)
                        if (forward and suffix not in FORWARD_EXTENSIONS) or (not forward and suffix in INDEX_EXCLUSIONS):
                            continue
                        yield name, stem, entry.path, scoped, info.st_mtime
            except OSError:
                continue
            pending.extend(reversed(children))


class BatchMediaIndex:
    """Build each account-wide index once, then attach it read-only in each worker."""

    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.locks = {name: threading.Lock() for name in ('common_media', 'forward_media')}
        self.ready = set()

    def attach(self, connection, bases, cancel, *, forward=False):
        name = 'forward_media' if forward else 'common_media'
        path = self.directory/(name+'.db')
        with self.locks[name]:
            cancel()
            if name not in self.ready:
                with closing(sqlite3.connect(path)) as index:
                    index.executescript('DROP TABLE IF EXISTS files;' + FILE_INDEX)
                    index.executemany('INSERT INTO files VALUES (?,?,?,?,?)', media_index_rows(bases, cancel, forward=forward))
                    index.commit()
                self.ready.add(name)
        connection.execute(f'ATTACH DATABASE ? AS {name}', (path.as_uri()+'?mode=ro',))
        return name+'.files'


class ResourceStore:
    def __init__(self,data,session,destination,cancel=lambda:None,status=None,options=None,preview=False, *, remote_media=True, batch_media=None, report=True, media_folder='resources', write=write_payload):
        self.data=data;self.session=session;self.out=Path(destination);self.cancel=cancel
        self.preview=preview;self.retry=False;self.sticker_decoder=None
        self.preview_flac = False
        self.preferences=export_preferences(options or {})
        self.remote_media = remote_media
        self.skipped=set(self.preferences['skip_resource_types'])
        self.avatars=AvatarStore.for_archive(data)
        self._avatar = lru_cache(maxsize=2048)(partial(self.avatars.export, folder=self.out, download=remote_media))
        self._media_dirs = set()
        self._saved_images = {}
        self._write = write
        self.batch_media = batch_media
        self.media_folder = media_folder
        self.file_tables = ['main.files']
        self.dat_samples = None
        with ExitStack() as handles:
            self.tmp=tempfile.TemporaryDirectory(prefix='wce-resource-')
            handles.callback(self.tmp.cleanup)
            self.indexed=False;self.refs_indexed=False;self.messages_indexed=False;self.forward_indexed=False;self.forward_remaining=5000
            self.codec=MediaCodec(cancel);self.keys=ImageKeys(data,cancel,self.codec,status)
            if preview:self.keys.scan_remaining=0
            self.stats={'available':0,'missing':0,'encrypted':0,'unsupported':0,'corrupt':0,'skipped':0}
            self.failed_downloads=set()
            self.download_outcomes={};self.prefer_direct=False
            self.report=handles.enter_context(open(self.out/'resource-report.jsonl','w',encoding='utf-8')) if report else None
            self._handles = handles.pop_all()

    @cached_property
    def index(self):
        connection = sqlite3.connect((Path(self.tmp.name)/'index.db').as_uri(), uri=True)
        try:
            connection.executescript('BEGIN;' + FILE_INDEX + '''
                CREATE TABLE refs (server TEXT,local TEXT,kind INTEGER,ctime INTEGER,source TEXT);
                CREATE INDEX ref_server ON refs(server); CREATE INDEX ref_local ON refs(local,kind,ctime);
                CREATE TABLE messages (server TEXT,shard INTEGER,row_key INTEGER,mode TEXT);
                CREATE INDEX message_server ON messages(server);
                COMMIT;
            ''')
        except BaseException:
            connection.close()
            raise
        self._handles.callback(connection.close)
        return connection

    def close(self):
        self._handles.close()

    def _index(self):
        if self.indexed:return
        scoped = [(self.data.attach_dir(self.session), 1)]
        bases = []
        for name in ('video','file','emoji','emotion','emoticon','record','recorditem'):
            if not self.preview or (self.preview_flac and name == 'file') or name in ('emoji','emotion','emoticon'):
                bases.append((str(Path(self.data.msg_dir())/name),0))
        account=Path(self.data.account_dir())
        if not self.preview or self.retry:
            bases.extend((str(account/p),0) for p in ('cache','emotion','business/emoticon','FileStorage/CustomEmotion'))
        if self.batch_media:
            self.file_tables.append(self.batch_media.attach(self.index, bases, self.cancel))
            bases = []
        self.index.executemany('INSERT INTO files VALUES (?,?,?,?,?)', media_index_rows(scoped+bases, self.cancel))
        self.index.commit()
        self.indexed = True

    def _index_forward_media(self):
        if self.forward_indexed:return
        self._index()
        bases = [(Path(self.data.msg_dir())/'attach', 0)]
        # A forwarded image may retain the original conversation's file hash.
        # Only index names here; copying still requires an explicit item match.
        if self.batch_media:
            self.file_tables.append(self.batch_media.attach(self.index, bases, self.cancel, forward=True))
        else:
            self.index.executemany('INSERT INTO files VALUES (?,?,?,?,?)', media_index_rows(bases, self.cancel, forward=True))
            self.index.commit()
        self.dat_samples = None
        self.forward_indexed = True

    def _files(self):
        return ' UNION ALL '.join(f'SELECT * FROM {table}' for table in self.file_tables)

    def _dat_paths(self):
        if self.dat_samples is None:
            self.dat_samples = [Path(path) for path, in self.index.execute(
                f"SELECT path FROM ({self._files()}) WHERE name LIKE '%.dat' "
                "ORDER BY scoped DESC,modified DESC,name LIMIT 40")]
        yield from self.dat_samples

    def _index_refs(self):
        if self.refs_indexed:return
        self.refs_indexed=True
        self.has_refs=False
        for rel,con in self.data._conns.items():
            if not con or 'resource' not in rel.lower():continue
            tables=self.data.tables_of(con)
            chat_ids={self.session}
            # The resource database has its OWN ChatName2Id map. Message DB
            # Name2Id rowids are not interchangeable with resource chat IDs.
            for mapping in ('ChatName2Id','Name2Id'):
                if mapping not in tables:continue
                cols={r[1].lower():r[1] for r in con.execute('PRAGMA table_info('+quoted_identifier(mapping)+')')}
                user=cols.get('user_name') or cols.get('username')
                if user:
                    for row in con.execute('SELECT rowid FROM '+quoted_identifier(mapping)+' WHERE '+quoted_identifier(user)+'=?',(self.session,)):
                        chat_ids.update((row[0], str(row[0])))
            for table in tables:
                q=quoted_identifier
                cols={r[1].lower().replace('_',''):r[1] for r in con.execute('PRAGMA table_info('+q(table)+')')}
                def column(*names):return next((cols[n] for n in names if n in cols),None)
                server=column('messagesvrid','msgsvrid','svrid','serverid')
                local=column('messagelocalid','msglocalid','localid','messageid','msgid')
                chat=column('chatid','chatnameid','username','session')
                timestamp=column('messagecreatetime','createtime','timestamp')
                kind=column('messagelocaltype','localtype','messagetype','type')
                if not server and not(local and chat):continue
                sql = 'SELECT * FROM '+q(table)
                params = ()
                if chat:
                    # Bind both types to preserve untyped older shards and allow indexed lookups.
                    params = tuple(chat_ids)
                    sql += ' WHERE '+q(chat)+' IN ('+','.join('?' for _ in params)+')'
                for row in con.execute(sql, params):
                    self.cancel()
                    if chat and str(row[chat]) not in chat_ids:continue
                    self.has_refs=True
                    text='\n'.join(reference_text(v) for v in row if isinstance(v,(bytes,str)))
                    self.index.execute('INSERT INTO refs VALUES (?,?,?,?,?)',
                        (str(row[server]) if server and row[server] else None,
                         str(row[local]) if local and chat and row[local] else None,
                         (int(row[kind] or 0)&0xffffffff) if kind else 0,
                         int(row[timestamp] or 0) if timestamp else 0,text))
        self.index.commit()

    def _source(self,msg):
        source=msg.get('_resource_source') or msg.get('content','')
        if msg.get('_forward_item'):return source
        self._index_refs()
        if not self.has_refs:return source
        rows=[]
        server=str(msg.get('server_id') or '')
        if server and server!='0':
            rows=list(self.index.execute('SELECT source FROM refs WHERE server=? ORDER BY ctime DESC LIMIT 8',(server,)))
        if not rows and msg.get('local_id'):
            args=(str(msg['local_id']),int(msg.get('type') or 0),int(msg.get('create_time') or 0))
            rows=list(self.index.execute('SELECT source FROM refs WHERE local=? AND kind IN (?,0) AND ctime=?',args))
            if not rows:
                # A reused local_id must never silently attach a different
                # message's media. Timestamp-less fallback is unambiguous only.
                alternatives=list(self.index.execute('SELECT ctime,source FROM refs WHERE local=? AND kind IN (?,0)',args[:2]))
                if len({t for t,_ in alternatives})==1:rows=[(s,) for _,s in alternatives]
        return source+'\n'+'\n'.join(s for s, in rows)

    def _candidates(self,msg):
        source=self._source(msg)
        hints=msg.get('_media') or {};values=list(hints.get('hashes') or [])
        values+=HASH.findall(source);values+=hints.get('paths') or []
        if msg.get('extra',{}).get('filename'):values.append(msg['extra']['filename'])
        values+=FILENAME.findall(source)
        if not values:
            return []
        self._index()
        paths={};kind=msg.get('kind')
        expected=Path(msg.get('extra',{}).get('filename') or '').suffix.lower()
        for value in dict.fromkeys(values):
            name=Path(str(value).replace(chr(92),'/')).name.casefold()
            if HASH.fullmatch(name):
                suffixes = ('', '_h', '_t', '.h', '.t', '_hd', '.hd', '_thumb', '.thumb') if kind in ('image', 'emoji') else ('', '_h', '_t')
                # One indexed query per digest, retaining suffix, scope and path priority.
                terms = ','.join(f'({i},?)' for i in range(len(suffixes)))
                lookups = ' UNION ALL '.join(
                    f'SELECT ord,path,scoped FROM terms CROSS JOIN {table} f ON f.name=t OR f.stem=t'
                    for table in self.file_tables)
                matches = self.index.execute(f'WITH terms(ord,t) AS (VALUES {terms}) {lookups} ORDER BY ord,scoped DESC,path',
                                             tuple(name+s for s in suffixes))
            else:
                matches=list(self.index.execute(f'SELECT 0,path,scoped FROM ({self._files()}) WHERE name=? OR stem=? ORDER BY scoped DESC,path',(name,name)))
                if len(matches)>1 and not any(s for _,_,s in matches):continue
            for _,path,_ in matches:
                p=Path(path);ext=p.suffix.lower()
                if kind in ('image','emoji') and ext not in ('','.dat','.pic','.thumb','.jpg','.jpeg','.png','.gif','.webp','.bmp','.wxgf'):continue
                if kind=='video' and ext not in ('.mp4','.mov','.m4v','.avi','.mkv','.webm'):continue
                if kind=='file' and expected and ext!=expected and ext in ('.jpg','.jpeg','.png','.gif','.webp','.bmp'):continue
                paths[p]=None
        found=list(paths)
        # Prefer the downloaded HD original, then the normal original, then a
        # thumbnail. Never let a successful thumbnail hide an available original.
        if kind in ('image','emoji'):
            def tier(path):
                stem=path.stem.lower()
                return 2 if thumbnail_candidate(path,hints) else 0 if stem.endswith(('_h','.h','_hd','.hd')) else 1
            found.sort(key=tier)
        if not found and kind in ('image','emoji') and not self.forward_indexed and (not self.preview or self.retry):
            self._index_forward_media()
            return self._candidates(msg)
        return found

    def _copy(self,source,category,blob=None,extension=None,status='available',role='main',identity_source=None):
        self.cancel()
        identity_source = str(identity_source or source)
        ext=extension or Path(source).suffix
        if self.media_folder == 'media':
            media_extension = ext.casefold()
            identity = hashlib.sha256('\0'.join((self.session, category, identity_source, media_extension)).encode()).hexdigest()[:32]
            if media_extension in ('.db', '.db-wal', '.db-shm'):
                media_extension = '.bin'
        else:
            identity = hashlib.sha256(identity_source.encode()).hexdigest()[:24]
            media_extension = ext
        dest=self.out/self.media_folder/category/(identity+media_extension)
        if dest.parent not in self._media_dirs:
            dest.parent.mkdir(parents=True,exist_ok=True)
            self._media_dirs.add(dest.parent)
        if blob is not None:
            self._write(dest, blob, media=True)
        elif not dest.exists():
            temporary = dest.with_name(dest.name + '.' + uuid.uuid4().hex + '.part')
            try:
                with read_cached(open, source, 'rb') as src, temporary.open('wb') as out:
                    while True:
                        self.cancel()
                        chunk = read_cached(src.read, 1024*1024)
                        if not chunk:break
                        out.write(chunk)
                os.replace(temporary, dest)
            finally:
                temporary.unlink(missing_ok=True)
        self.stats[status]+=1
        name=Path(source).stem+ext if extension else Path(source).name
        return {'kind':category,'path':dest.relative_to(self.out).as_posix(),'name':name,'status':status,'role':role}

    def _download(self,url,limit):
        identity=hashlib.sha256(url.encode()).hexdigest()
        if not media_url(url):
            if len(self.download_outcomes)<2048:self.download_outcomes[identity]={'status':'host_not_supported'}
            return None
        if url in self.failed_downloads:return None
        cache=self.keys.path.parent/'downloads';path=cache/(identity+'.media')
        try:
            cache.mkdir(parents=True,exist_ok=True)
            if path.is_file() and 0<path.stat().st_size<=limit:
                if len(self.download_outcomes)<2048:self.download_outcomes[identity]={'status':'cached'}
                return path
        except OSError:
            if len(self.download_outcomes)<2048:self.download_outcomes[identity]={'status':'cache_unavailable'}
            return None
        if self.preview or not self.remote_media:
            self.download_outcomes[identity]={'status':'not_cached'}
            return None
        class Redirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self,req,fp,code,msg,headers,newurl):
                if not media_url(newurl):raise ValueError('Invalid media redirect')
                return super().redirect_request(req,fp,code,msg,headers,newurl)
        # A broken inherited proxy blocked both emoji downloads on this machine.
        # Retry the SAME allowlisted resource directly; never alter system proxy
        # settings or disable TLS verification. Remember a working transport.
        transports=(True,False) if self.prefer_direct else (False,True)
        errors=[]
        for direct in transports:
            self.cancel();temp=path.with_name(path.name + '.' + uuid.uuid4().hex + '.part')
            try:
                handlers=[Redirect()]
                if direct:handlers.append(urllib.request.ProxyHandler({}))
                opener=urllib.request.build_opener(*handlers)
                req=urllib.request.Request(url,headers={'User-Agent':'Mozilla/5.0','Accept':'*/*'})
                deadline=time.monotonic()+25
                with opener.open(req,timeout=4) as response,open(temp,'wb') as stream:
                    length=0
                    while True:
                        self.cancel()
                        if time.monotonic()>deadline:raise TimeoutError()
                        chunk=response.read(65536)
                        if not chunk:break
                        length+=len(chunk)
                        if length>limit:raise ValueError('Media size limit')
                        stream.write(chunk)
                if not length:raise ValueError('Empty media response')
                os.replace(temp,path);self.prefer_direct=direct
                if len(self.download_outcomes)<2048:
                    self.download_outcomes[identity]={'status':'downloaded','transport':'direct' if direct else 'configured',
                        'recovered_after_retry':bool(errors)}
                return path
            except (OSError,ValueError,TimeoutError) as exc:
                temp.unlink(missing_ok=True)
                reason=getattr(exc,'reason',exc)
                category=('tls_error' if isinstance(reason,ssl.SSLCertVerificationError) else
                    'http_'+str(exc.code) if isinstance(exc,urllib.error.HTTPError) else
                    'timeout' if isinstance(reason,(TimeoutError,)) else 'connection_error')
                errors.append({'transport':'direct' if direct else 'configured','reason':category})
            finally:
                temp.unlink(missing_ok=True)
        if len(self.failed_downloads)<2048:self.failed_downloads.add(url)
        if len(self.download_outcomes)<2048:self.download_outcomes[identity]={'status':'download_failed','attempts':errors}
        return None

    def _emoticon_hints(self,msg):
        """Read same-account emoticon metadata when message URLs are absent/stale."""
        if msg.get('kind')!='emoji':return
        hints=msg['_media'];hashes=list(dict.fromkeys(hints.get('hashes') or []))[:12]
        if not hashes:return
        for rel,con in self.data._conns.items():
            if not con or not any(s in rel.lower() for s in ('emoticon','emoji')):continue
            for table in self.data.tables_of(con):
                q=quoted_identifier
                cols={r[1].lower().replace('_',''):r[1] for r in con.execute('PRAGMA table_info('+q(table)+')')}
                md5=cols.get('md5')
                if not md5 or not any(k in cols for k in ('cdnurl','encrypturl','externurl')):continue
                for value in hashes:
                    for row in con.execute('SELECT * FROM '+q(table)+' WHERE '+q(md5)+'=? LIMIT 4',(value,)):
                        for name in ('aeskey','encryptkey'):
                            if name in cols and isinstance(row[cols[name]],str) and row[cols[name]]:
                                key=row[cols[name]]
                                if key not in hints['keys']:hints['keys'].append(key)
                        for name in ('externmd5',):
                            digest=row[cols[name]] if name in cols else None
                            if isinstance(digest,str) and HASH.fullmatch(digest) and digest not in hints['hashes']:hints['hashes'].append(digest)
                        for name in ('cdnurl','encrypturl','externurl','thumburl','tpurl'):
                            url=row[cols[name]] if name in cols else None
                            if isinstance(url,str) and url.startswith(('http://','https://')) and not any(h['url']==url for h in hints['urls']):
                                hints['urls'].append({'url':url,'role':'thumbnail' if name=='thumburl' else 'main',
                                    'encrypted':name in ('encrypturl','externurl'),'field':'emoticon_db_'+name})

    def _network(self,msg,resources):
        kind=msg.get('kind');hints=msg.get('_media') or {}
        have_main=any(r['status']=='available' and r.get('role')=='main' for r in resources)
        seen=set();diagnostics=[]
        for hint in hints.get('urls') or []:
            role=hint.get('role','main')
            if role in ('thumbnail','source_icon') and 'image' in self.skipped:
                self._skip(msg,'卡片图片');continue
            identity=(hint['url'],role,bool(hint.get('encrypted')))
            if identity in seen:continue
            seen.add(identity)
            if have_main and (role=='main' or kind in ('image','emoji')):continue
            if kind in ('image','emoji') and (role=='source_icon' or role=='thumbnail' and any(r['kind']=='image' and r['status']=='available' and r.get('role')=='thumbnail' for r in resources)):
                continue
            if kind not in ('image','emoji','video','file','link','miniprogram','appmsg','location') or (kind in ('link','miniprogram','appmsg','location') and role not in ('thumbnail','source_icon')):continue
            if kind=='emoji':self.keys.progress('正在获取表情原文件…')
            source=self._download(hint['url'],128*1024*1024 if kind=='video' and role=='main' else 24*1024*1024)
            result=self.download_outcomes.get(hashlib.sha256(hint['url'].encode()).hexdigest(),{})
            entry={'field':hint.get('field','media'),'host':urlparse(hint['url']).hostname,**result}
            diagnostics.append(entry)
            if not source:continue
            try:raw=source.read_bytes()
            except OSError:
                entry['content']='cache_read_failed';continue
            variants=chain((raw,),encrypted_media_variants(raw,hints.get('keys') or [],self.cancel))
            accepted=False
            for blob in variants:
                if role in ('thumbnail','source_icon') or kind in ('image','emoji'):
                    image=self.codec.image(blob)
                    if image:
                        ext=image_type(image)[0]
                        resources.append(self._copy(source,'image',image,'.'+ext,role=role));accepted=True;break
                elif kind=='video' and media_type(blob) and media_type(blob)[1].startswith('video/'):
                    temp=Path(self.tmp.name)/'cdn-video.mp4';temp.write_bytes(blob)
                    video=self.codec.video(temp,Path(self.tmp.name)/'cdn-playback.mp4')
                    if video:resources.append(self._copy(video,'video',extension='.mp4',identity_source=source));accepted=True;break
                elif kind=='file' and not hint.get('encrypted'):
                    filename=Path(msg.get('extra',{}).get('filename') or 'attachment.bin').name
                    extension=Path(filename).suffix
                    if not re.fullmatch(r'\.[a-zA-Z0-9]{1,10}',extension):extension='.bin'
                    resource=self._copy(source,'file',blob,extension)
                    if extension.lower() == '.flac' and blob.startswith(b'fLaC'):
                        resource['playback'] = 'audio'
                    resource['name']=filename;resource['size']=len(blob);resources.append(resource);accepted=True;break
            entry['content']='accepted' if accepted else 'not_decoded'
            have_main=any(r['status']=='available' and r.get('role')=='main' for r in resources)
        return diagnostics

    def _lookup_reference(self,server):
        if not server or str(server)=='0':return None
        table=self.data.msg_table_for(self.session);q=quoted_identifier
        if not self.messages_indexed:
            self.messages_indexed=True
            for shard,con in enumerate(self.data.msg_dbs):
                if table not in self.data.tables_of(con):continue
                try:cursor=con.execute('SELECT rowid,server_id FROM '+q(table));mode='rowid'
                except sqlite3.OperationalError:cursor=con.execute('SELECT local_id,server_id FROM '+q(table));mode='local_id'
                for row in cursor:
                    self.cancel()
                    if row[1]:self.index.execute('INSERT INTO messages VALUES (?,?,?,?)',(str(row[1]),shard,row[0],mode))
            self.index.commit()
        found=self.index.execute('SELECT shard,row_key,mode FROM messages WHERE server=? LIMIT 1',(str(server),)).fetchone()
        if not found:return None
        shard,row_key,mode=found;con=self.data.msg_dbs[shard]
        _,select=message_projection(con,table)
        row=con.execute('SELECT '+select+' FROM '+q(table)+' WHERE '+q(mode)+'=? LIMIT 1',(row_key,)).fetchone()
        return self.data._build_msg(row,self.data._name2id(con),self.session,shard) if row else None

    def _quote(self,msg,depth):
        quote=msg.get('_quote')
        if not quote:return None
        reference=self._lookup_reference(quote.get('server_id'))
        if reference is None:
            try:timestamp=int(quote.get('create_time') or msg['create_time'])
            except (TypeError,ValueError):timestamp=msg['create_time']
            if timestamp<=0 or timestamp>253402300799:timestamp=msg['create_time']
            r={'local_id':0,'server_id':quote.get('server_id') or '','local_type':quote.get('type') or 1,
                'real_sender_id':1,'create_time':timestamp,
                'message_content':quote.get('content') or quote.get('text',''),'compress_content':None,'packed_info_data':None}
            reference=self.data._build_msg(r,{1:quote.get('sender_wxid','')},self.session,0)
            reference['sender']=quote.get('sender') or reference['sender']
        if not self.preferences['include_system_messages'] and is_system_message(reference):return None
        reference=self.enrich(reference,depth=depth+1)
        return {k:reference.get(k) for k in ('server_id','sender','sender_wxid','time_str','text','kind','extra','avatar','resources','resource_status','resource_notice','forward')}

    def _forward_avatar(self,msg):
        url=msg.get('avatar_url') or ''
        if not url:return ''
        source=self._download(url,2*1024*1024)
        if not source:return ''
        try:image=self.codec.image(source.read_bytes())
        except (OSError,ValueError):return ''
        if not image:return ''
        path=self.out/'avatars'/(hashlib.sha256(url.encode()).hexdigest()[:24]+'.'+image_type(image)[0])
        path.parent.mkdir(exist_ok=True)
        if not path.exists():path.write_bytes(image)
        return path.relative_to(self.out).as_posix()

    def _skip(self,msg,label):
        if msg.get('resource_status')!='skipped':self.stats['skipped']+=1
        msg['resource_status']='skipped'
        msg['resource_notice']='已按导出设置跳过'+label+'，保留消息与已有元数据。'

    def enrich(self,msg,depth=0):
        self.cancel()
        if depth==0:self.forward_remaining=5000
        msg=dict(msg);msg['extra']=dict(msg.get('extra') or {})
        msg['avatar']=self._avatar(msg.get('sender_wxid','')) if self.preferences['include_avatars'] else ''
        if self.preferences['include_avatars'] and not msg['avatar'] and msg.get('_forward_item'):msg['avatar']=self._forward_avatar(msg)
        kind=msg.get('kind')
        if kind=='text' and not msg.get('_media'):
            msg['resources']=[]
            return msg
        resources=[];fallback=None;image_diagnostics={};fallback_diagnostics={}
        category={'image':'image','emoji':'image','video':'video','voice':'audio','file':'file'}.get(kind)
        skip=category in self.skipped
        skip_all=self.skipped==set(RESOURCE_TYPES)
        if skip:self._skip(msg,{'image':'图片/动画表情','video':'视频','audio':'语音','file':'文件内容'}[category])
        if kind=='emoji':
            game=msg['extra'].get('game_emoji') or describe_game(_xml(msg.get('content') or msg.get('_resource_source','')))
            if not game:
                game=next((found for digest in (msg.get('_media') or {}).get('hashes',[]) if (found:=from_hash(digest))),None)
            if game:
                msg['extra']['game_emoji']=game;msg['text']='['+game['label']+']'
                image=game_image(game) if not skip else None
                if image:resources.append(self._copy('wechat-game:'+game['md5'],'image',image,'.png'))
        if kind=='emoji' and not skip and not resources:
            original=msg.get('_media') or {}
            msg['_media']={name:list(original.get(name) or []) for name in ('keys','hashes','urls','paths','thumbnail_hashes','main_hashes')}
            self._emoticon_hints(msg)
            from .sticker_cache import StickerCache
            if self.sticker_decoder is None:
                self.sticker_decoder=StickerCache(self.data,self.codec,self.cancel,self.keys.progress)
                if self.preview:
                    self.sticker_decoder.scan_timeout=8 if self.retry else 0
            for digest in msg['_media']['hashes'][:12]:
                if not HASH.fullmatch(digest):continue
                member={'md5':digest,'metadata':{'aes_key':next(iter(msg['_media']['keys']),'')}}
                image,quality=self.sticker_decoder.resolve(member,self,download=False)
                if image:
                    resources.append(self._copy('emoticon:'+digest,'image',image,'.'+image_type(image)[0],
                                                role='thumbnail' if quality=='thumbnail' else 'main'))
                    break
        audio_diagnostics={}
        if kind=='voice' and not skip:
            candidates=self.data.voice_blobs(self.session,msg.get('server_id'))
            blob=next(candidates,None)
            if blob:
                identity='voice_'+str(msg['server_id'])+'.silk'
                converted=None;checked=0
                for checked,candidate in enumerate(chain((blob,),candidates),1):
                    self.cancel()
                    converted=self.codec.audio(candidate,Path(self.tmp.name)/'playback.wav')
                    if converted:break
                audio_diagnostics={'candidates_checked':checked}
                if converted:
                    resources.append(self._copy(converted,'audio',extension='.wav',identity_source=identity))
                else:
                    audio_diagnostics['reason']=self.codec.audio_reason
                    # A failed conversion is an unsupported original, rather
                    # than an available audio resource that browsers cannot play.
                    resources.append(self._copy(identity,'original',blob,'.silk',status='unsupported'))
        oversized_preview = False
        unavailable = False
        if kind in ('image','emoji','video','file') and not skip and not any(r['role']=='main' for r in resources):
            candidates=self._candidates(msg)
            for source in candidates:
                self.cancel()
                try:
                    if kind in ('image','emoji'):
                        info=read_cached(source.stat)
                        if info.st_size>128*1024*1024:continue
                        thumb=thumbnail_candidate(source,msg.get('_media') or {})
                        # Repeated images share an output, but each message needs its own
                        # mutable paths and resource counts. Never cache failures or file bytes.
                        stamp=(source,info.st_size,info.st_mtime_ns,info.st_ino,thumb)
                        saved=self._saved_images.get(stamp)
                        if saved:
                            items,image_diagnostics=saved
                            resources.extend(map(dict,items))
                            self.stats['available']+=len(items)
                            break
                        raw=read_cached(source.read_bytes)
                        decoded=self.keys.decode(raw,source,self._dat_paths(),(msg.get('_media') or {}).get('keys') or [])
                        image=self.keys.rendered or (self.codec.image(decoded) if decoded else None)
                        if image:
                            first=len(resources)
                            resource=self._copy(source,'image',image,'.'+image_type(image)[0],role='thumbnail' if thumb else 'main')
                            resource['quality']='thumbnail' if thumb else 'original'
                            resources.append(resource)
                            if decoded and decoded.startswith(b'wxgf'):
                                original=self._copy(source,'original',decoded,'.wxgf',role='original')
                                original['name']='已解密的微信原图.wxgf';resources.append(original)
                            image_diagnostics=dict(self.keys.diagnostics)
                            if not self.preview:
                                if len(self._saved_images)>=512:self._saved_images.clear()
                                self._saved_images[stamp]=([dict(item) for item in resources[first:]],image_diagnostics)
                            break
                        status='encrypted' if self.keys.reason in ('aes_key_unavailable','xor_unresolved','encrypted_media_unresolved') else 'unsupported' if decoded and decoded.startswith(b'wxgf') else 'corrupt'
                        if fallback is None:
                            fallback=(source,status);fallback_diagnostics={**self.keys.diagnostics,'reason':self.keys.reason}
                            image_diagnostics=fallback_diagnostics
                    elif kind=='video':
                        converted=self.codec.video(source,Path(self.tmp.name)/'playback.mp4')
                        if converted:
                            resources.append(self._copy(converted,'video',extension='.mp4',identity_source=source));break
                        if fallback is None:fallback=(source,'unsupported')
                    else:
                        size = read_cached(source.stat).st_size
                        if self.preview_flac and size > 8 * 1024**2:
                            oversized_preview = True
                            continue
                        flac = False
                        if is_flac_message(msg) or source.suffix.lower() == '.flac':
                            with read_cached(source.open, 'rb') as stream:
                                flac = read_cached(stream.read, 4) == b'fLaC'
                        if self.preview_flac and not flac:
                            continue
                        resource=self._copy(source,'file',extension='.flac' if flac else None)
                        resource['size']=size
                        resource['name']=msg.get('extra',{}).get('filename') or resource['name']
                        if flac:
                            resource['playback'] = 'audio'
                        resources.append(resource);break
                except CachedAttachmentUnavailable:
                    unavailable = True
                except ValueError:
                    if fallback is None:fallback=(source,'corrupt')
        if not skip and skip_all and any(h.get('role') in ('thumbnail','source_icon') for h in (msg.get('_media') or {}).get('urls',[])):
            self._skip(msg,'卡片图片')
        network_diagnostics=[] if skip or skip_all else self._network(msg,resources)
        main=any(r['status']=='available' and r['role']=='main' for r in resources)
        if kind in ('image','emoji','video','voice','file') and not main and not skip:
            status='missing'
            if fallback:
                source, fallback_status = fallback
                try:
                    resources.append(self._copy(source,'original',status=fallback_status))
                except CachedAttachmentUnavailable:
                    unavailable = True
                else:
                    status = fallback_status
                    if kind in ('image','emoji'):image_diagnostics=fallback_diagnostics
            elif kind=='voice' and resources:
                status='unsupported'
            if status=='missing':
                self.stats['missing']+=1
            notices={'missing':'本机附件或有效 CDN 资源尚不可用，请在微信下载原文件后重新导出。',
                'encrypted':'未取得通过完整校验的图片解密材料，已保留加密原文件。请保持微信登录，在微信打开原图后重新导出。',
                'unsupported':'原文件已保存，但浏览器格式转换未成功。',
                'corrupt':'文件内容未能通过格式校验，已保留原文件。'}
            msg['resource_status']=status;msg['resource_notice']=notices[status]
            if status=='missing' and not self.remote_media:
                msg['resource_notice']='本机未找到可用附件，已保留消息。'
            if unavailable and status=='missing':
                msg['resource_notice']='导出时本机附件已清理或暂时无法读取，已保留消息。'
            if oversized_preview and status=='missing':
                msg['resource_notice']='这段音频较大，请导出 HTML 后在对话里播放。'
            if kind=='voice' and status=='missing':
                msg['resource_notice']='当前快照没有这条语音的数据。请在电脑微信完整播放语音，再点击预览右下角“刷新”重新连接并整理；图片恢复不会更新语音数据库。'
            if kind=='voice' and status=='unsupported':
                reason=audio_diagnostics.get('reason')
                msg['resource_notice']={
                    'invalid_audio_size':'语音数据为空或超过转换大小限制，已保留原始文件。',
                    'invalid_silk_packets':'SILK 语音数据不完整或封装暂不支持，已保留原始文件。请在微信完整播放该条语音，刷新聊天快照后重新导出。',
                    'silk_decoder_unavailable':'SILK 语音解码组件未能加载，已保留原始文件。',
                    'silk_decode_failed':'SILK 语音解码未成功，已保留原始文件。',
                }.get(reason,'语音数据未能转换为可播放格式，已保留原始文件。')
            if status=='encrypted':
                reason=image_diagnostics.get('reason')
                if reason=='aes_key_unavailable':msg['resource_notice']='尚未找到通过完整 AES 校验的图片密钥，已保留加密原文件。保持微信登录并打开原图后重新导出；若微信以管理员运行，请以同等权限打开本软件。'
                elif reason=='xor_unresolved':msg['resource_notice']='AES 图片头已通过校验，但 XOR 尾段未能恢复为完整图像，已保留加密原文件。请在微信打开原图后重新导出。'
                elif reason=='encrypted_media_unresolved':msg['resource_notice']='表情缓存尚未还原为可用图像，CDN 备用资源也未取得。已保留缓存原文件；下载失败原因见资源明细。'
            if any(r['role']=='thumbnail' for r in resources):
                msg['resource_notice']=('已显示本机缩略图，原图尚未缓存或未能取得。' if status=='missing'
                    else '已提供缩略图；'+msg['resource_notice'])
        msg['resources']=resources
        if kind=='quote':
            if depth<6:msg['quote']=self._quote(msg,depth)
            if not self.preferences['include_system_messages']:
                fallback=msg['extra'].get('reply') or {}
                if (msg.get('_quote') and depth<6 and msg['quote'] is None
                        or is_system_message({'type':normalize_local_type(fallback.get('type'))})):
                    msg['extra'].pop('reply',None)
        if kind=='chatrecord' and depth<6:
            record=dict(msg.get('forward') or build_forward(self.data,msg))
            if not skip_all:self._index_forward_media()
            children=[child for child in record.get('messages',[]) if self.preferences['include_system_messages'] or not is_system_message(child)]
            available=max(0,self.forward_remaining)
            if len(children)>available:
                children=children[:available];record.update(truncated=True,notice='转发与引用的展开消息数达到处理上限，已保留可读取内容。')
            self.forward_remaining-=len(children)
            record['messages']=[]
            for child in children:
                self.cancel();record['messages'].append(self.enrich(child,depth+1))
            record['count']=len(record['messages'])
            msg['forward']=record
        if resources or msg.get('resource_status') or network_diagnostics:
            self.report.write(json_line({'message_id':str(msg.get('server_id') or ''),'kind':kind,
                'status':msg.get('resource_status','available'),'notice':msg.get('resource_notice',''),
                'resources':resources,'image_diagnostics':image_diagnostics,'audio_diagnostics':audio_diagnostics,
                'network_diagnostics':network_diagnostics}))
        return msg
