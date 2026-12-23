"""Visibility preferences must never alter the synthetic archive or the previous export."""
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile, is_zipfile

from core.data import Archive
from core.exporting import FORMATS
from core.service import Service
from wx4.reader import Wx4Data
from tests.test_core import SESSION
from tests.test_resources import ASSETS
from tests.test_sqlite_export import sqlite_fixture


class HiddenSessionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('core.media_codec.app_data_root', return_value=self.root/'cache'))
        self.start_service()
        self.service.config['export_dir'] = str(self.root/'exports')
        self.service.library = self.service.config['library'] = sqlite_fixture(self.root/'initial')
        self.original = self.rows()
        self.assertEqual(set(self.original), {SESSION, 'friend', 'hidden'})

    def start_service(self):
        self.service = Service(ASSETS, self.root/'state')
        self.addCleanup(self.service.shutdown)

    def rows(self, action='sessions'):
        return {row['username']:row['display'] for row in self.service.call(action, {})}

    def change(self, sessions, hidden=True, scope=None):
        if scope is None:
            scope = self.service.state()['session_scope']
        return self.service.call('set_sessions_hidden', dict(scope=scope, sessions=sessions, hidden=hidden))

    def test_hide_restart_batch_restore_preserves_previous_export_and_databases(self):
        ids = ['friend', 'hidden']
        self.service.call('export', dict(sessions=ids, format='txt', quickExport=True, archiveZip=False))
        self.service.pool.submit(lambda: None).result(timeout=15)
        previous = self.service.call('last_export_sessions', {})
        self.assertCountEqual(previous, ids)
        files = {p:p.read_bytes() for p in Path(self.service.library['root']).rglob('*.db')}
        self.assertFalse(self.service.state()['hide_help_seen'])
        state = self.change(['friend'])
        self.assertTrue(state['hide_help_seen'])
        self.assertEqual(self.service.call('last_export_sessions', {}), ['hidden'])
        self.assertEqual(self.change(['hidden'])['hidden_session_count'], 2)
        self.assertEqual(self.service.call('last_export_sessions', {}), [])
        self.service.shutdown()
        self.start_service()
        self.assertEqual(self.rows(), {SESSION:self.original[SESSION]})
        self.assertEqual(self.rows('hidden_sessions'), {uid:self.original[uid] for uid in ids})
        self.assertTrue(self.service.state()['hide_help_seen'])
        state = self.change(ids, hidden=False)
        self.assertTrue(state['hide_help_seen'])
        self.assertEqual(state['hidden_session_count'], 0)
        self.assertEqual(self.rows(), self.original)
        self.assertEqual(self.service.call('last_export_sessions', {}), previous)
        for path, original in files.items():
            self.assertEqual(path.read_bytes(), original)

    def test_hidden_preferences_follow_account_across_snapshots_and_isolate_demo(self):
        self.change(['friend', SESSION])
        updated = sqlite_fixture(self.root/'refreshed')
        self.service.library = self.service.config['library'] = updated
        self.assertEqual(set(self.rows()), {'hidden'})
        original_scope = self.service.state()['session_scope']
        self.service.library = self.service.config['library'] = dict(updated, wxid='wxid_other', profile={})
        self.assertEqual(set(self.rows()), set(self.original))
        self.assertEqual(self.rows('hidden_sessions'), {})
        with self.assertRaises(ValueError):
            self.change(['friend'], scope=original_scope)
        self.service.library = self.service.config['library'] = updated
        self.service.call('demo', {})
        demo = self.rows()
        self.assertEqual(self.rows('hidden_sessions'), {})
        self.change([next(iter(demo))])
        self.assertEqual(len(self.rows()), len(demo)-1)
        self.service.call('return_from_demo', {})
        self.assertEqual(set(self.rows()), {'hidden'})
        self.assertEqual(set(self.rows('hidden_sessions')), {'friend', SESSION})

    def test_switch_during_read_discards_rows_and_rejects_old_scope(self):
        scope = self.service.state()['session_scope']
        self.change(['friend'])
        read = Archive.sessions

        def switch(archive):
            rows = read(archive)
            self.service.demo()
            return rows

        with patch.object(Archive, 'sessions', switch):
            self.assertEqual(self.rows(), {})
        with self.assertRaises(ValueError):
            self.service.call('hidden_sessions', {'scope':scope})
        self.assertEqual(self.rows('hidden_sessions'), {})

    def test_hidden_chat_follows_the_same_message_table_when_identity_disappears_and_returns(self):
        self.change(['hidden'])
        fresh = sqlite_fixture(self.root/'no-contact')
        with closing(sqlite3.connect(Path(fresh['root'])/'session/session.db')) as con, con:
            con.execute("DELETE FROM SessionTable WHERE username='hidden'")
        with self.service.lock:
            self.service._invalidate_connections()
            self.service.library = self.service.config['library'] = fresh
        alias = 'local-msg:' + Wx4Data.msg_table_for('hidden')[4:]
        with self.assertRaisesRegex(ValueError,'已隐藏'):
            self.service.qce_preview({'peer':{'peerUid':alias}})
        with self.assertRaises(ValueError):
            self.service.export({'sessions':[alias]})
        self.assertEqual(set(self.rows()), {SESSION, 'friend'})
        alias, = self.rows('hidden_sessions')
        self.assertEqual(Wx4Data.msg_table_for(alias), Wx4Data.msg_table_for('hidden'))
        self.service.shutdown()
        self.start_service()
        self.service.library = self.service.config['library'] = sqlite_fixture(self.root/'restored')
        self.assertEqual(set(self.rows()), {SESSION, 'friend'})
        self.assertEqual(set(self.rows('hidden_sessions')), {'hidden'})
        self.change(['hidden'], False)
        self.assertEqual(self.rows(), self.original)

    def test_group_size_counts_members_once_even_without_contact_cards(self):
        root = Path(self.service.library['root'])
        with closing(sqlite3.connect(root/'contact/contact.db')) as con, con:
            con.execute('CREATE TABLE chat_room (id INTEGER, username TEXT)')
            con.execute('INSERT INTO chat_room VALUES(1,?)', (SESSION,))
            con.execute('CREATE TABLE chatroom_member(room_id INTEGER, member_id INTEGER)')
            con.executemany('INSERT INTO chatroom_member VALUES(1,?)', [(1,),(2,),(2,),(999,)])
        group = next(s for s in self.service.sessions() if s['username'] == SESSION)
        self.assertEqual(group['member_count'], 3)

    def test_preview_selection_and_actual_files_agree_for_every_format(self):
        def contents(blob):
            # A ZIP package can itself contain XLSX files.
            stream = io.BytesIO(blob)
            if is_zipfile(stream):
                with ZipFile(stream) as archive:
                    for entry in archive.namelist():
                        yield from contents(archive.read(entry))
            else:
                yield blob

        prefix = 'w'*205
        ids = [SESSION,'friend','hidden']
        source = Path(self.service.library['root'])/'message/message_0.db'
        with closing(sqlite3.connect(source)) as db, db:
            for n, uid in enumerate(ids):
                table = Wx4Data.msg_table_for(uid)
                for i, tag in enumerate(('matched','different')):
                    db.execute(f'INSERT INTO {table} VALUES (?,?,1,0,1,1800000000,?,NULL,NULL)',
                               (200+i,str(210+n*10+i),prefix+tag+'-TESTMARK'+str(n)))
        scope = self.change(['hidden'])['session_scope']
        keyword = prefix+'matched'
        for uid in ids[:2]:
            preview = self.service.qce_preview(dict(scope=scope,peer={'peerUid':uid},filter={'query':keyword}))
            self.assertEqual(preview['totalCount'],1)
        for fmt in sorted(FORMATS):
            for packed in (False, True):
                with self.subTest(format=fmt,zip=packed):
                    job = self.service.export(dict(scope=scope,sessions=ids,format=fmt,query=keyword,
                                                   quickExport=True,archiveZip=packed))['job']
                    self.service.pool.submit(lambda:None).result(timeout=30)
                    task = self.service.config['tasks'][-1]
                    self.assertEqual((task['status'],task['count'],task['session_total']),('completed',2,2),task['detail'])
                    files = [self.service.task_file(job)] if packed else self.service.task_folder(job).rglob('*')
                    data = b'\n'.join(part for f in files if f.is_file() for part in contents(f.read_bytes()))
                    for tag in (b'matched-TESTMARK0',b'matched-TESTMARK1'):
                        self.assertIn(tag,data)
                    self.assertNotIn(b'TESTMARK2',data)
                    self.assertNotIn(b'different-TESTMARK',data)
                    self.assertCountEqual(self.service.last_export_sessions(),ids[:2])
        stats = self.service.session_stats(scope)
        self.assertEqual(set(stats),{'group:'+SESSION,'friend:friend'})
        for row in stats.values():
            self.assertEqual((row['exportedMessageCount'],row['successfulExportCount']),(len(FORMATS)*2,)*2)
        self.service.shutdown()
        self.start_service()
        self.assertEqual(self.service.session_stats(scope),stats)

    def test_new_completion_survives_queue_of_cancelled_tasks(self):
        with patch.object(self.service.pool,'submit') as submit:
            job = self.service.export(dict(sessions=['friend'],format='txt',quickExport=True,archiveZip=False))
        run,task,work = submit.call_args.args
        for _ in range(80):
            self.service.cancel(self.service._new_job('export','合成')['id'])
        run(task,work)
        self.assertEqual(task['status'],'completed',task['detail'])
        self.service.shutdown()
        self.start_service()
        self.assertEqual(len(self.service.state()['tasks']),80)
        self.assertTrue(self.service.task_file(job['job']).is_file())

    def test_last_export_separates_two_accounts_in_the_same_directory(self):
        current = self.service.library
        self.service.export(dict(sessions=[SESSION], format='txt', quickExport=True, archiveZip=False))
        self.service.pool.submit(lambda:None).result(timeout=15)
        self.assertEqual(self.service.last_export_sessions(), [SESSION])
        self.service.library = dict(current, wxid='wxid_different_account')
        self.assertFalse(self.service.state()['last_export_available'])
        self.assertEqual(self.service.last_export_sessions(), [])
        self.service.library = current
        self.assertEqual(self.service.last_export_sessions(), [SESSION])

    def test_unidentified_import_reuses_selection_only_for_the_same_backup(self):
        root = Path(self.service.library['root'])
        self.service.import_archive(root)
        self.service.export(dict(sessions=['friend'], format='txt', quickExport=True, archiveZip=False))
        self.service.pool.submit(lambda:None).result(timeout=15)
        self.service.import_archive(root)
        self.assertEqual(self.service.last_export_sessions(), ['friend'])
        with closing(sqlite3.connect(root/'contact'/'contact.db')) as db, db:
            db.execute("UPDATE contact SET username='different_account' WHERE username='wxid_fixture'")
        self.service.import_archive(root)
        self.assertEqual(self.service.last_export_sessions(), [])
        self.assertFalse(self.service.state()['last_export_available'])

    def test_path_only_snapshot_keeps_preferences_during_storage_migration(self):
        root = self.service.root/'archives'/'local'/'snapshot_123456abcdef'
        local = sqlite_fixture(root)
        self.service.import_archive(local['root'])
        self.rows()
        self.service.set_export_directory(self.service.storage_root)
        size = self.service.get_storage_info()['bytes']
        self.assertGreater(size,0)
        job = self.service.export(dict(sessions=['friend','hidden'],format='txt',quickExport=True,archiveZip=False))
        self.service.pool.submit(lambda:None).result(timeout=15)
        export = self.service.task_file(job['job'])
        old_scope = self.change(['friend'])['session_scope']
        self.assertEqual(self.service.last_export_sessions(),['hidden'])
        with patch.object(self.service.pool, 'submit') as submit:
            self.service.storage_job('storage_migrate', str(self.root/'new-cache'))
        run, job, work = submit.call_args.args
        run(job, work)
        self.assertEqual(job['status'], 'completed', job['detail'])
        scope = self.service.state()['session_scope']
        self.assertNotEqual(scope, old_scope)
        self.assertTrue(export.is_file())
        self.assertTrue(Path(self.service.library['root']).is_relative_to(self.service.storage_root))
        self.assertGreaterEqual(self.service.get_storage_info()['bytes'],size)
        self.assertEqual(self.service.last_export_sessions(),['hidden'])
        self.assertFalse(self.service.session_stats(old_scope))
        self.assertEqual(self.service.session_stats(scope)['friend:hidden']['successfulExportCount'],1)
        self.assertNotIn('friend', self.rows())
        self.assertEqual(set(self.rows('hidden_sessions')), {'friend'})

    def test_restore_still_works_when_new_snapshot_no_longer_contains_the_chat(self):
        self.change(['friend'])
        with patch.object(Archive, 'sessions', return_value=[]):
            self.assertEqual(self.rows(), {})
        self.assertEqual(self.service.call('hidden_sessions', {}), [
            dict(username='friend', display='friend', missing=True)])
        self.change(['friend'], hidden=False)
        self.assertEqual(self.rows(), self.original)

    def test_same_chat_id_in_other_account_cannot_be_previewed_or_exported(self):
        scope = self.service.state()['session_scope']
        self.service.library = dict(self.service.library, wxid='wxid_other', profile={})
        self.rows()
        for action, payload in [('qce_preview', {'peer':{'peerUid':'friend'}}),
                                ('preview_media', {'session':'friend'}),
                                ('export', {'sessions':['friend'], 'format':'txt'})]:
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, '账号'):
                self.service.call(action, dict(payload, scope=scope))
        self.assertFalse(self.service.config['tasks'])

    def test_stale_rows_are_dropped_even_on_same_account_reconnect(self):
        fresh = sqlite_fixture(self.root/'new-snapshot')
        read = Archive.sessions
        def refresh(archive):
            rows = read(archive)
            with self.service.lock:
                self.service._invalidate_connections()
                self.service.library = fresh
            return rows
        with patch.object(Archive,'sessions',refresh):
            self.assertEqual(self.rows(), {})
        self.assertEqual(self.rows(), self.original)

    def test_change_during_export_preparation_does_not_queue_stale_selection(self):
        for change in ('hide', 'switch'):
            with self.subTest(change=change):
                scope = self.service.state()['session_scope']
                def interrupt(_):
                    if change=='hide':
                        self.change(['friend'])
                    else:
                        self.service.demo()
                    return 0
                with patch('core.service.storage.source_database_bytes', side_effect=interrupt), self.assertRaises(ValueError):
                    self.service.export(dict(scope=scope, sessions=['friend', SESSION], format='txt'))
                self.assertFalse(self.service.config['tasks'])

    def test_hidden_session_is_removed_from_regular_batch_but_preserved_in_snapshot(self):
        scope = self.change(['friend'])['session_scope']
        with self.assertRaisesRegex(ValueError, '隐藏'):
            self.service.qce_preview(dict(peer={'peerUid':'friend'}, scope=scope))
        with self.service.read_archive() as archive:
            self.assertTrue(archive.has_session('friend'))
        with patch.object(self.service.pool, 'submit') as submit:
            self.service.export(dict(scope=scope, sessions=['friend', SESSION], format='txt'))
        run, job, work = submit.call_args.args
        run(job,work)
        self.assertEqual(job['status'], 'completed', job['detail'])
        self.assertEqual(job['session_total'], 1)
        self.assertEqual(self.service.last_export_sessions(), [SESSION])
        self.change(['friend'], hidden=False)
        self.assertTrue(self.service.qce_preview(dict(peer={'peerUid':'friend'}, scope=scope))['messages'])

    def test_invalid_requests_and_failed_writes_are_atomic(self):
        for ids, scope in [([], None), (['friend','unknown'], None), (['friend'], 'wrong-scope')]:
            with self.subTest(ids=ids, scope=scope), self.assertRaises(ValueError):
                self.change(ids, scope=scope)
        with patch.object(self.service, 'save', side_effect=OSError('synthetic disk full')):
            with self.assertRaises((ValueError, OSError)):
                self.change(['friend'])
        self.assertFalse(self.service.state()['hide_help_seen'])
        self.assertEqual(self.rows(), self.original)
        self.assertEqual(self.rows('hidden_sessions'), {})
        self.change(['friend'])
        with patch.object(self.service, 'save', side_effect=OSError('synthetic disk full')):
            with self.assertRaises((ValueError, OSError)):
                self.change(['friend'], hidden=False)
        self.assertEqual(self.rows('hidden_sessions'), {'friend':self.original['friend']})
        self.assertNotIn('friend', self.rows())
