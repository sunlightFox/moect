"""Regression checks for single-session export using synthetic snapshots only."""
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from core.data import Archive
from core.archive_packaging import archive_files, package_folder
from core.exporting import export_folder_name, export_session, safe_name
from core.resources import ResourceStore, FILENAME, media_index_rows
from core.service import Cancelled, Service
from core.streaming import export_writes, write_payload
from wx4.reader import Wx4Data
from tests.test_core import SESSION, fixture
from tests.test_resources import ASSETS, PNG, media_fixture


class ExportPipelineTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        data_dir = patch('core.media_codec.app_data_root', return_value=self.root/'state')
        data_dir.start()
        self.addCleanup(data_dir.stop)

    def test_archive_does_not_silently_skip_an_unreadable_subfolder(self):
        folder = self.root/'archive'
        media = folder/'resources'
        media.mkdir(parents=True)
        (folder/'index.html').write_bytes(b'viewer')
        (media/'image.png').write_bytes(PNG)
        target = self.root/'partial.zip'
        scan = os.scandir

        def unavailable(path):
            if Path(path) == media.resolve():
                raise PermissionError('media unavailable')
            return scan(path)

        with patch('os.scandir', unavailable), self.assertRaises(PermissionError):
            package_folder(folder, target, None, lambda: None, lambda _: None)
        self.assertFalse(target.exists())

    def test_changed_files_do_not_produce_valid_looking_zip_archives(self):
        folder = self.root/'archive'
        folder.mkdir()
        entry = folder/'index.html'
        entry.write_bytes(b'viewer')
        target = self.root/'partial.zip'
        files = list(archive_files(folder, lambda: None))
        for password, content in [(None, b''), (b'test', b'larger file')]:
            entry.write_bytes(content)
            with self.assertRaisesRegex(ValueError, '压缩过程中发生变化'):
                package_folder(folder, target, password, lambda: None, lambda _: None, files=files)
            self.assertFalse(target.exists())

    def test_long_multibyte_names_fit_linux_filename_limits(self):
        name = '🎂' * 70
        stem = safe_name(name)
        self.assertTrue(name.startswith(stem))
        self.assertLessEqual(len((stem + '_12345678_assets').encode()), 255)
        folder = export_folder_name(name, '长昵称' * 20)
        self.assertLessEqual(len((folder + '_1234.zip').encode()), 255)

    def test_single_writer_preserves_order_and_joins_before_return(self):
        path = self.root/'asset'
        started, resume = threading.Event(), threading.Event()
        calls = []

        def write(target, blob, *, media):
            calls.append((target, blob, media, threading.get_ident()))
            started.set()
            self.assertTrue(resume.wait(5))

        with patch('core.streaming.write_payload', write), export_writes(True) as submit:
            try:
                submit(path, b'first', media=True)
                self.assertTrue(started.wait(5))
                submit(path, b'second', media=True)
                self.assertEqual(len(calls), 1)
            finally:
                resume.set()
        self.assertEqual([c[1] for c in calls], [b'first', b'second'])
        self.assertNotEqual(calls[0][-1], threading.get_ident())
        with export_writes(True) as submit:
            submit(path, b'first', media=True)
            submit(path, b'second', media=True)
        self.assertEqual(path.read_bytes(), b'first')

    def test_writer_error_reaches_export_and_batch_does_not_create_another_pool(self):
        lib = fixture(self.root/'db', count=4)
        out = self.root/'out'
        out.mkdir()
        with closing(Archive(lib)) as arc:
            def export(batch):
                return export_session(arc, arc.sessions()[0], {'format':'html'}, out,
                                      ASSETS, lambda _: None, lambda: None, batch=batch)
            with patch('core.streaming.write_payload', side_effect=OSError('no space')):
                with self.assertRaisesRegex(OSError, 'no space'):
                    export(False)
            with patch('core.streaming.ThreadPoolExecutor', side_effect=AssertionError('nested pool')):
                self.assertEqual(export(True)['count'], 4)

    def test_scan_finishes_before_slow_final_write_without_publishing_early(self):
        service = Service(ASSETS, self.root/'state')
        self.addCleanup(service.shutdown)
        service.library = fixture(self.root/'db', count=497)
        output = self.root/'exports'
        service.config['export_dir'] = str(output)
        started, resume = threading.Event(), threading.Event()

        def slow_write(path, data, *, media=False):
            if path.suffix == '.js':
                started.set()
                if not resume.wait(10):
                    raise TimeoutError('write not released')
            write_payload(path, data, media=media)

        with patch('core.streaming.write_payload', slow_write):
            try:
                job = service.export(dict(sessions=[SESSION], format='html', query='压缩关键词', archiveZip=True))['job']
                self.assertTrue(started.wait(10))
                task = service.state()['tasks'][0]
                self.assertEqual((task['status'], task['progress'], task['count']), ('running', 88, 1))
                self.assertIn('正在写入', task['detail'])
                self.assertFalse(list(output.glob('*.zip')))
                with self.assertRaises(ValueError):
                    service.task_file(job)
            finally:
                resume.set()
            service.pool.submit(lambda: None).result(timeout=10)
        task = service.state()['tasks'][0]
        self.assertEqual((task['status'], task['progress'], task['count']), ('completed', 100, 1))
        self.assertTrue(service.task_file(job).is_file())

    def test_cancel_and_writer_failure_release_live_shard_cursors_immediately(self):
        lib = fixture(self.root/'db', count=30)
        with closing(Archive(lib)) as arc:
            session = arc.sessions()[0]
            def stop():
                raise Cancelled()
            rows = arc._raw(SESSION)
            with patch.object(arc, '_raw', return_value=rows):
                try:
                    next(arc.messages(SESSION, cancel=stop))
                except Cancelled:
                    # Check before the traceback (which retains the iterator) is released.
                    self.assertIsNone(rows.gi_frame)
                else:
                    self.fail('Cancellation ignored')
            source = arc.messages(SESSION, for_export=True)
            with patch.object(arc, 'messages', return_value=source), \
                 patch.object(ResourceStore, 'enrich', side_effect=OSError('write failed')):
                with self.assertRaisesRegex(OSError, 'write failed'):
                    export_session(arc, session, {'format':'json'}, self.root, ASSETS, lambda _: None, lambda: None)
                self.assertIsNone(source.gi_frame)
            self.assertEqual(len(list(arc.messages(SESSION))), 30)

    def test_reused_image_keeps_independent_metadata_and_relative_paths(self):
        lib = media_fixture(self.root)
        out = self.root/'out'
        out.mkdir()
        with closing(Archive(lib)) as arc:
            image = next(m for m in arc.messages(SESSION) if m['server_id'] == '10')
            with closing(ResourceStore(arc.data, SESSION, out, remote_media=False)) as store:
                with patch.object(store.avatars, 'blob', wraps=store.avatars.blob) as avatar, \
                     patch.object(store.codec, 'image', wraps=store.codec.image) as decode:
                    first = store.enrich(image)
                    path = first['resources'][0]['path']
                    first['resources'][0]['path'] = 'other/'+path
                    second = store.enrich(dict(image, server_id='10000'))
                    self.assertEqual(avatar.call_count, 1)
                    self.assertEqual(decode.call_count, 1)
                self.assertEqual(first['avatar'], second['avatar'])
                self.assertEqual(second['resources'][0]['path'], path)
                self.assertEqual((out/path).read_bytes(), PNG)
                self.assertEqual(store.stats['available'], 2)
            rows = (out/'resource-report.jsonl').read_text(encoding='utf8').splitlines()
            self.assertEqual([json.loads(row)['message_id'] for row in rows], ['10', '10000'])

    def test_shared_sender_map_is_scoped_to_each_shard_and_survives_worker_close(self):
        lib = fixture(self.root/'db', count=6)
        with closing(sqlite3.connect(self.root/'db/message/message_0.db')) as db, db:
            db.execute("INSERT INTO Name2Id VALUES ('legacy_user')")
            db.execute('UPDATE "'+Wx4Data.msg_table_for(SESSION)+'" SET real_sender_id=0,message_content=? WHERE local_id=1',
                       ('legacy_user:\nHello',))
        with closing(Archive(lib)) as identity:
            with closing(Archive(lib, identity_from=identity.data)) as a:
                row = next(a.messages(SESSION, for_export=True))
                self.assertEqual((row['sender_wxid'], row['text']), ('legacy_user','Hello'))
                first = a.data._name2id(a.data.msg_dbs[0])
                self.assertNotIn('_resource_source', row)
            with closing(Archive(lib, identity_from=identity.data)) as b:
                self.assertIs(b.data._name2id(b.data.msg_dbs[0]), first)
                self.assertNotIn(3, b.data._name2id(b.data.msg_dbs[1]))
                self.assertIn('_resource_source', next(b.messages(SESSION)))

    def test_lookup_prefers_original_and_skips_unrelated_files(self):
        lib = media_fixture(self.root)
        with closing(Archive(lib)) as arc:
            base = Path(arc.data.attach_dir(SESSION))
            digest = 'b'*32
            for suffix in ('_t.dat', '.dat', '_h.dat', '.db'):
                (base/(digest+suffix)).write_bytes(PNG)
            self.assertFalse(any(name.endswith('.db') for name, *_ in media_index_rows([(base, 1)], lambda: None)))
            with closing(ResourceStore(arc.data, SESSION, self.root, remote_media=False)) as store:
                paths = store._candidates({'kind':'image','_media':{'hashes':[digest]}})
                self.assertEqual([p.name for p in paths], [digest+s for s in ('_h.dat','.dat','_t.dat')])
        self.assertEqual(FILENAME.findall('x'*30000+'\n附件 2026.pdf\n例子.flac'), ['附件 2026.pdf'])
