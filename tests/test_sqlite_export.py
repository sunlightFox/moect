"""Exercise the real conversation export queue against fictional messages and media."""
import io
import json
import re
import sqlite3
import tempfile
import unittest
import wave
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import pyzipper

from core.service import Service
from core.exporting import export_session, readable_text
from core.archive_packaging import folder_sizes
from core.sqlite_export import arrange_sqlite_media, merge_sqlite_exports, message_table, write_sqlite_session
from edge_app import Api
from tests.test_core import SESSION, USER
from tests.test_resources import ASSETS, PNG, media_fixture
from wx4 import WECHAT_TIME_ZONE


def sqlite_fixture(root):
    library = media_fixture(root)
    database = root/'db'
    with closing(sqlite3.connect(database/'session'/'session.db')) as db, db:
        db.executemany('INSERT INTO SessionTable VALUES (?, ?, ?, ?)',
                       [(name, 1800000017, 1800000017, '') for name in ('friend', 'hidden')])
    group = message_table(SESSION)
    with closing(sqlite3.connect(database/'message'/'message_0.db')) as db, db:
        for name in ('friend', 'hidden'):
            table = message_table(name)
            db.execute(f'CREATE TABLE {table} AS SELECT * FROM {group} WHERE 0')
            db.execute(f'INSERT INTO {table} VALUES (1, ?, 1, 1, 1, ?, ?, NULL, NULL)',
                       ('9007199254740993', 1800000017, f'合成正文 {name}'))
        db.executemany(f'INSERT INTO {group} VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL)', [
            (31, '31', 34, 31, 2, 1800000016, '<msg><voicemsg/></msg>'),
            (32, '32', 1, 32, 1, 1800000120, '排除在日期外'),
            (33, '33', 10000, 33, 2, 1800000018, '合成系统消息'),
            (34, '34', 1, 34, 2, 1799900000, '更早的消息'),
        ])
        db.execute(f'UPDATE {group} SET message_content=? WHERE server_id=?',
                   ('<msg><appmsg><type>6</type><title>fixture.pdf</title>'
                    '<appattach><totallen>18</totallen></appattach></appmsg></msg>', '14'))
    audio = io.BytesIO()
    with wave.open(audio, 'wb') as output:
        output.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        output.writeframes(b'\x00\x00' * 800)
    with closing(sqlite3.connect(database/'message'/'media_0.db')) as db, db:
        db.executescript('CREATE TABLE Name2Id(user_name TEXT);'
                         'CREATE TABLE VoiceInfo(chat_name_id INTEGER, svr_id INTEGER, create_time INTEGER, voice_data BLOB);')
        db.execute('INSERT INTO Name2Id VALUES (?)', (SESSION,))
        db.execute('INSERT INTO VoiceInfo VALUES (1, 31, 1800000016, ?)', (audio.getvalue(),))
    return library


def run_sqlite_export(service, **payload):
    with patch.object(service.pool, 'submit') as submit:
        response = service.export({'format': 'sqlite', **payload})
        run, task, work = submit.call_args.args
        run(task, work)
    return task, response['job']


class SqliteExportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.service = Service(ASSETS, self.root/'settings')
        self.addCleanup(self.service.shutdown)
        self.service.library = sqlite_fixture(self.root/'fixture')
        self.service.config['export_dir'] = str(self.root/'exports')

    def test_export_applies_keyword_filter_without_exporting_media_in_quick_mode(self):
        task, job_id = run_sqlite_export(self.service, sessions=['friend'], query='合成正文', quickExport=True)
        self.assertEqual(task['status'], 'completed', task['detail'])
        path = self.service.task_file(job_id)
        with closing(sqlite3.connect(path)) as db:
            rows = db.execute(f'SELECT server_id, message_content FROM {message_table("friend")}').fetchall()
            self.assertEqual(rows, [('9007199254740993', '合成正文 friend')])
        self.assertFalse((path.parent/'media').exists())

    def test_recent_range_and_quick_export_preserve_media_types_and_metadata(self):
        with patch('core.service.datetime', wraps=datetime) as calendar:
            calendar.now.side_effect = lambda tz=None: datetime(2027, 4, 15, tzinfo=tz)
            with patch('core.resources.ResourceStore._download', side_effect=AssertionError('Quick export attempted a download')):
                task, job_id = run_sqlite_export(
                    self.service, sessions=[SESSION], timeRange='recent', quickExport=True,
                    includeSystemMessages=False, allowRemoteMedia=True,
                )
        self.assertEqual(task['status'], 'completed', task['detail'])
        path = self.service.task_file(job_id)
        with closing(sqlite3.connect(path)) as db:
            rows = {row[0]: row[1:] for row in db.execute(
                f'SELECT server_id, local_type, message_content FROM {message_table(SESSION)}'
            )}
        self.assertNotIn('33', rows)
        self.assertNotIn('34', rows)
        self.assertIn('32', rows)
        for server_id, message_type in (('10', 3), ('11', 43), ('14', 49), ('31', 34)):
            self.assertEqual(rows[server_id][0], message_type)
            self.assertNotIn('<md5>', rows[server_id][1])
        self.assertIn('<title>fixture.pdf</title>', rows['14'][1])
        self.assertIn('<totallen>18</totallen>', rows['14'][1])
        self.assertFalse((path.parent/'media').exists())

    def test_batch_merges_selected_rows_and_their_media_into_one_archive(self):
        minute = datetime.fromtimestamp(1800000010, WECHAT_TIME_ZONE).strftime('%Y-%m-%dT%H:%M')
        task, job_id = run_sqlite_export(self.service, sessions=[SESSION, 'friend'], start=minute, end=minute)
        self.assertEqual(task['status'], 'completed', task['detail'])
        path = self.service.task_file(job_id)
        self.assertEqual(list(path.parent.rglob('*.db')), [path])
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone(), ('ok',))
            self.assertEqual(set(db.execute('SELECT username FROM SessionTable')), {(SESSION,), ('friend',)})
            self.assertNotIn(('hidden',), list(db.execute('SELECT username FROM contact')))
            group_rows = dict(db.execute(f'SELECT server_id, message_content FROM {message_table(SESSION)}'))
            sender = db.execute(f'SELECT n.user_name FROM {message_table("friend")} m JOIN Name2Id n '
                                'ON n.rowid=m.real_sender_id').fetchone()
            self.assertEqual(sender, (USER,))
            self.assertTrue(db.execute('SELECT 1 FROM SendInfo').fetchone())
        self.assertNotIn('32', group_rows)
        for server_id, suffix in (('10', '.png'), ('11', '.mp4'), ('14', '.pdf'), ('31', '.wav')):
            identifier = re.search(r'<md5>([a-f0-9]{32})</md5>', group_rows[server_id]).group(1)
            media, = (path.parent/'media').rglob(identifier + suffix)
            if suffix == '.png':
                self.assertEqual(media.read_bytes(), PNG)
        self.assertNotIn('<md5>', group_rows['15'])
        self.assertFalse(any(path.parent.rglob('unrelated-private.txt')))
        self.assertIn('image', task['size_info']['resources'])

        task, job_id = run_sqlite_export(self.service, sessions=[SESSION, 'friend'], archiveZip=True,
                                         skipDownloadResourceTypes=['video', 'audio'])
        self.assertEqual(task['status'], 'completed', task['detail'])
        with ZipFile(self.service.task_file(job_id)) as archive:
            paths = archive.namelist()
            self.assertEqual(sum(name.endswith('/chatlog.db') for name in paths), 1)
            self.assertTrue(any('/media/image/' in name for name in paths))
            self.assertFalse(any('/media/video/' in name or '/media/audio/' in name for name in paths))

    def test_batch_keyword_filter_leaves_out_conversations_with_no_matching_messages(self):
        task, job_id = run_sqlite_export(self.service, sessions=[SESSION, 'friend'], query='合成正文', quickExport=True)
        self.assertEqual(task['status'], 'completed', task['detail'])
        self.assertEqual(task['session_exported'], 1)
        self.assertEqual(task['session_failed'], 0)
        self.assertIn('1 个会话无匹配消息', task['detail'])
        self.assertEqual(self.service.last_export_sessions(), ['friend'])
        progress = self.service.task_session_progress({'id':job_id})['rows']
        self.assertEqual({(row['status'], row['count']) for row in progress}, {('completed', 1), ('no_match', 0)})
        path = self.service.task_file(job_id)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('SELECT username FROM SessionTable').fetchall(), [('friend',)])
            self.assertEqual(db.execute('SELECT username FROM contact ORDER BY username').fetchall(),
                             [('friend',), (USER,)])
            self.assertFalse(db.execute('SELECT 1 FROM sqlite_master WHERE name=?', (message_table(SESSION),)).fetchone())
        self.assertFalse(any(path.parent.glob('*/')))
        empty, _ = run_sqlite_export(self.service, sessions=[SESSION, 'friend'], query='缺失的合成关键词',
                                     quickExport=True, archiveZip=True)
        self.assertEqual(empty['status'], 'failed')
        self.assertIn('没有符合当前筛选条件的消息', empty['detail'])
        self.assertEqual(list((self.root/'exports').iterdir()), [path.parent])

    def test_large_message_remains_readable_and_keeps_its_full_text_after_batch_merge(self):
        original = '超长正文' + '界' * 360_000
        source = self.root/'fixture'/'db'/'message'/'message_0.db'
        table = message_table('friend')
        with closing(sqlite3.connect(source)) as db, db:
            db.execute(f'UPDATE {table} SET message_content=?', (original,))
        task, job_id = run_sqlite_export(self.service, sessions=[SESSION, 'friend'], quickExport=True)
        self.assertEqual(task['status'], 'completed', task['detail'])
        with closing(sqlite3.connect(self.service.task_file(job_id))) as db:
            preview, full = db.execute(f'SELECT message_content, full_message_content FROM {table}').fetchone()
        self.assertEqual(full, original)
        self.assertTrue(preview.startswith('超长正文'))
        self.assertIn('数据库保留了原文', preview)
        self.assertLess(len(preview.encode('utf-8')), 1024**2)

    def test_media_batches_keep_browser_limits_and_update_resource_paths(self):
        folder = self.root/'browser-import'
        paths = ['media/file/'+str(index)+'.txt' for index in range(201)]
        paths.extend(['media/file/empty.txt', 'media/file/large.bin', 'media/original/raw.dat'])
        report_rows = []
        for path in paths:
            destination = folder/path
            destination.parent.mkdir(parents=True, exist_ok=True)
            body = b'123456' if 'large' in path else b'' if 'empty' in path else b'x'
            destination.write_bytes(body)
            report_rows.append(json.dumps({'resources':[{'path':path}]}))
        report = folder/'resource-report.jsonl'
        report.write_text('\n'.join(report_rows) + '\n', encoding='utf-8')
        with patch('core.sqlite_export.CHATLOG_MEDIA_FILE_BYTES', 5):
            arrange_sqlite_media(folder, lambda: None)
        self.assertEqual([len(list((folder/'media'/number/'file').iterdir())) for number in ('001','002')], [200,1])
        self.assertFalse((folder/'media'/'file').exists())
        self.assertEqual((folder/'media-extra'/'file'/'large.bin').read_bytes(), b'123456')
        self.assertTrue((folder/'media-extra'/'file'/'empty.txt').is_file())
        self.assertTrue((folder/'media-extra'/'original'/'raw.dat').is_file())
        for row in report.read_text(encoding='utf-8').splitlines():
            self.assertTrue((folder/json.loads(row)['resources'][0]['path']).is_file())
        self.assertEqual(folder_sizes(folder)['resources'], {'file':207,'original':1})

    def test_media_batch_split_counts_bytes_as_well_as_files(self):
        folder = self.root/'media-sizes'
        files = folder/'media'/'file'
        files.mkdir(parents=True)
        for name in ('a','b','c'):
            (files/(name+'.txt')).write_bytes(b'abc')
        with patch('core.sqlite_export.CHATLOG_MEDIA_BATCH_BYTES', 6):
            arrange_sqlite_media(folder, lambda: None)
        self.assertEqual({f.name for f in (folder/'media'/'001'/'file').iterdir()}, {'a.txt','b.txt'})
        self.assertEqual({f.name for f in (folder/'media'/'002'/'file').iterdir()}, {'c.txt'})

    def test_forward_and_quote_paths_follow_media_without_editing_literal_text(self):
        image = 'media/image/' + 'a' * 32 + '.png'
        original = 'media/original/' + 'b' * 32 + '.dat'
        literal = '正文中的路径\n' + image + '\n' + original
        quoted = dict(text='图片', resources=[dict(path=image)])
        nested = dict(text='原件', resources=[dict(path=original)], quote=quoted)
        message = dict(kind='quote', create_time=1800000010, text=literal, quote=quoted,
                       forward=dict(messages=[nested, dict(text='界' * 360000), quoted]))
        for batch in (False, True):
            with self.subTest(batch=batch):
                folder = self.root / ('batch' if batch else 'single')
                child = folder/'child' if batch else folder
                for name in (image, original, 'media/image/other.png'):
                    path = child/name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(PNG)
                db_path = child/'chatlog.db'
                write_sqlite_session(db_path, dict(username=SESSION, display='测试群'),
                                     [message], readable_text, lambda _: None, lambda: None)
                if batch:
                    db_path = merge_sqlite_exports(folder, [dict(path=db_path, sqlite_session=SESSION)], lambda: None)
                with patch('core.sqlite_export.CHATLOG_MEDIA_BATCH_FILES', 1):
                    arrange_sqlite_media(folder, lambda: None)
                with closing(sqlite3.connect(db_path)) as db:
                    preview, full = db.execute(f'SELECT message_content,full_message_content FROM {message_table(SESSION)}').fetchone()
                new_image = 'media/001/image/' + Path(image).name
                new_original = 'media-extra/original/' + Path(original).name
                for body in (preview, full):
                    self.assertTrue(body.startswith(literal))
                    self.assertIn(new_image, body)
                    self.assertIn(new_original, body)
                self.assertTrue(full.endswith(new_image))
                self.assertEqual(full.count(new_image), 3)
                self.assertTrue((folder/new_image).is_file() and (folder/new_original).is_file())
                self.assertFalse(list(folder.glob('*.jsonl')))

    def test_batch_keeps_voice_files_separate_when_conversations_share_a_server_id(self):
        source = self.root/'fixture'/'db'/'message'
        friend = message_table('friend')
        with closing(sqlite3.connect(source/'message_0.db')) as db, db:
            db.execute(f'INSERT INTO {friend} VALUES (2, ?, 34, 2, 2, ?, ?, NULL, NULL)',
                       ('31', 1800000017, '<msg><voicemsg/></msg>'))
        with closing(sqlite3.connect(source/'media_0.db')) as db, db:
            sound, = db.execute('SELECT voice_data FROM VoiceInfo').fetchone()
            pcm_start = sound.index(b'data') + 8
            different_sound = sound[:pcm_start] + b'\x00\x16' * ((len(sound)-pcm_start)//2)
            db.execute('INSERT INTO Name2Id VALUES (?)', ('friend',))
            db.execute('INSERT INTO VoiceInfo VALUES (2, 31, 1800000017, ?)', (different_sound,))
        task, job_id = run_sqlite_export(self.service, sessions=[SESSION, 'friend'])
        self.assertEqual(task['status'], 'completed', task['detail'])
        path = self.service.task_file(job_id)
        with closing(sqlite3.connect(path)) as db:
            for username, audible in ((SESSION, False), ('friend', True)):
                body, = db.execute(f'SELECT message_content FROM {message_table(username)} WHERE server_id=?', ('31',)).fetchone()
                reference = re.search(r'<md5>([a-f0-9]{32})</md5>', body).group(1)
                with wave.open(str(path.parent/'media'/'audio'/(reference+'.wav')), 'rb') as output:
                    self.assertEqual(any(output.readframes(output.getnframes())), audible)

    def test_encrypted_zip_uses_destination_at_submission_and_zip_can_be_turned_off(self):
        destination = self.root/'自定义位置 #1'
        next_destination = self.root/'另一处'
        destination.mkdir()
        next_destination.mkdir()
        self.service.set_export_directory(destination)
        password = 'Moect-仅用于测试'
        with patch.object(self.service.pool, 'submit') as submit:
            response = self.service.export({'format':'sqlite', 'sessions':[SESSION, 'friend'],
                                            'archiveZip':True, 'archiveEncrypt':True, 'archivePassword':password})
            run, job, work = submit.call_args.args
            self.service.set_export_directory(next_destination)
            run(job, work)
        self.assertEqual(job['status'], 'completed', job['detail'])
        path = self.service.task_file(response['job'])
        self.assertEqual(path.parent, destination.resolve())
        self.assertEqual(list(destination.iterdir()), [path])
        self.assertFalse(list(next_destination.iterdir()))
        self.assertTrue(job['compressed'] and job['encrypted'])
        with pyzipper.AESZipFile(path) as archive:
            database, = (name for name in archive.namelist() if name.endswith('/chatlog.db'))
            with self.assertRaises(RuntimeError):
                archive.read(database)
            archive.setpassword(password.encode('utf-8'))
            database_copy = self.root/'校验.db'
            database_copy.write_bytes(archive.read(database))
            image, = (name for name in archive.namelist() if '/media/image/' in name)
            self.assertEqual(archive.read(image), PNG)
        with closing(sqlite3.connect(database_copy)) as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone(), ('ok',))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM SessionTable').fetchone(), (2,))

        task, job_id = run_sqlite_export(self.service, sessions=['friend'], archiveZip=False, archiveEncrypt=False)
        self.assertEqual(task['status'], 'completed', task['detail'])
        self.assertFalse(task['compressed'] or task['encrypted'])
        self.assertTrue(self.service.task_file(job_id).is_relative_to(next_destination.resolve()))

    def test_sqlite_history_reopens_and_resolves_normal_and_zipped_output(self):
        items = []
        for zipped in (False, True):
            task, job_id = run_sqlite_export(self.service, sessions=[SESSION, 'friend'], archiveZip=zipped)
            self.assertEqual(task['status'], 'completed', task['detail'])
            items.append((job_id, self.service.task_file(job_id)))
        reopened = Service(ASSETS, self.service.root)
        self.addCleanup(reopened.shutdown)
        history = {task['id']: task for task in reopened.state()['tasks']}
        api = Api(reopened)
        for job_id, path in items:
            task = history[job_id]
            self.assertEqual((task['category'], task['format'], task['status'], task['progress']),
                             ('sessions', 'sqlite', 'completed', 100))
            self.assertTrue(task['has_session_progress'])
            self.assertEqual(task['resource_summary']['missing'], 1)
            self.assertIn('audio', task['size_info']['resources'])
            with patch('edge_app.reveal_file') as reveal, patch('edge_app.os.startfile') as open_file:
                self.assertEqual(api.invoke('open_task_folder', {'id':job_id}), {'result':{'ok':True}})
                reveal.assert_called_once_with(path)
                self.assertEqual(api.invoke('open_export', {'id':job_id}), {'result':{'ok':True}})
                open_file.assert_called_once_with(str(path.parent if path.suffix=='.db' else path))
        result = reopened.delete_tasks({'category':'sessions', 'ids':[job_id for job_id, _ in items]})
        self.assertEqual(result['deleted'], 2)
        self.assertFalse(result['state']['tasks'])
        self.assertTrue(all(path.is_file() for _, path in items))

    def test_partial_sqlite_batch_retains_successful_sessions_and_reports_failure(self):
        def worker(archive, session, *args, **kwargs):
            if session['username'] == SESSION:
                raise ValueError('Synthetic export failure')
            return export_session(archive, session, *args, **kwargs)

        with patch('core.service.export_session', side_effect=worker):
            task, job_id = run_sqlite_export(self.service, sessions=[SESSION, 'friend'], quickExport=True)
        self.assertEqual(task['status'], 'completed', task['detail'])
        self.assertEqual((task['session_exported'], task['session_failed']), (1, 1))
        self.assertIn('1 个会话未导出', task['detail'])
        rows = self.service.task_session_progress({'id':job_id})['rows']
        self.assertEqual({row['status'] for row in rows}, {'completed', 'failed'})
        self.assertTrue(self.service.task_file(job_id).is_file())

    def test_cancel_during_batch_merge_leaves_a_cancelled_task_without_archive(self):
        with patch.object(self.service.pool, 'submit') as submit:
            response = self.service.export({'format':'sqlite', 'sessions':[SESSION, 'friend'], 'quickExport':True})
            run, task, work = submit.call_args.args
        job_id = response['job']
        self.assertEqual(task['status'], 'queued')

        def cancel_merge(folder, records, check):
            self.assertEqual(task['status'], 'running')
            self.service.cancel(job_id)
            return merge_sqlite_exports(folder, records, check)

        with patch('core.service.merge_sqlite_exports', side_effect=cancel_merge):
            run(task, work)
        self.assertEqual(task['status'], 'cancelled')
        self.assertEqual({row['status'] for row in self.service.task_session_progress({'id':job_id})['rows']},
                         {'discarded'})
        self.assertFalse(list((self.root/'exports').iterdir()))
        with self.assertRaises(ValueError):
            self.service.task_file(job_id)
