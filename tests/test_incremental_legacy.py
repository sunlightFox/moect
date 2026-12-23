"""Older HTML is parsed only as data and must match an actual snapshot prefix."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from core.data import Archive
from core.service import Service
from core.exporting import export_session
from core.incremental_legacy import upgrade
from core.incremental_source import SourceCheck
from tests.test_core import SESSION
from tests import test_incremental as single
from tests.test_incremental import files, manifest
from tests.test_resources import ASSETS
from tests.test_sqlite_export import sqlite_fixture
from wx4.game_emojis import DICE
from wx4.reader import Wx4Data


class LegacyHtmlTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch('core.media_codec.app_data_root', return_value=self.root/'cache'))
        self.enterContext(patch('core.resources.ResourceStore._download', side_effect=AssertionError('offline only')))
        self.lib = sqlite_fixture(self.root/'fixture')
        self.db = Path(self.lib['root'])/'message/message_0.db'
        self.table = Wx4Data.msg_table_for(SESSION)

    def insert(self, rows):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executemany(f'INSERT INTO "{self.table}" VALUES (?, ?, ?, ?, 1, ?, ?, NULL, NULL)',
                           ((n, str(n), kind, n, stamp, text) for n, kind, stamp, text in rows))

    def legacy(self, session=SESSION, batch=False, **options):
        folder = self.root/session
        folder.mkdir()
        with closing(Archive(self.lib)) as archive:
            info = next(s for s in archive.sessions() if s['username'] == session)
            result = export_session(archive, info, dict(format='html', **options), folder, ASSETS,
                                    lambda _: None, lambda: None, batch=batch)
        path = Path(result['path'])
        view = manifest(path)
        self.assertNotIn('incremental', view)
        return path, view

    def test_old_chunks_restore_checkpoint_and_keep_same_second_additions(self):
        self.insert([(40, 47, 1800000121, f'<msg><md5>{DICE[0]}</md5></msg>')])
        self.insert((n, 1, 1800000121, '有序消息') for n in range(41, 541))
        path, view = self.legacy()
        self.assertGreater(len(view['chunks']), 1)
        before = files(path.parent)
        self.insert([(541, 1, 1800000121, '同秒新增')])
        with closing(Archive(self.lib)) as archive:
            checkpoint = upgrade(path, view, archive, lambda: None)
            self.assertEqual(checkpoint['rows'], view['count'])
            pending = archive.messages(SESSION, source_check=SourceCheck(checkpoint))
            self.assertEqual([m['text'] for m in pending], ['同秒新增'])
        self.assertEqual(files(path.parent), before)

    def test_batch_child_preserves_start_and_filtered_system_rows(self):
        self.insert([(40, 1, 1800000020, '本人发言'), (41, 10000, 1800000021, '系统通知')])
        path, view = self.legacy(batch=True, start=1800000016, end=1800000021, includeSystemMessages=False)
        self.insert([(42, 1, 1800000022, '下一条')])
        with closing(Archive(self.lib)) as archive:
            checkpoint = upgrade(path, view, archive, lambda: None)
            self.assertEqual(checkpoint['rows'], view['count']+2)
            pending = archive.messages(SESSION, {'start':1800000016}, source_check=SourceCheck(checkpoint))
            # Removing the old end also exposes the fixture's existing later message.
            self.assertEqual([m['server_id'] for m in pending], ['42', '32'])

    def test_direct_incoming_id_can_confirm_a_private_chat_but_not_a_group(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute(f'UPDATE {Wx4Data.msg_table_for("friend")} SET real_sender_id=2')
        private = self.legacy('friend')
        group = self.legacy(start=1800000010, end=1800000015)
        with closing(Archive(self.lib)) as archive:
            self.assertEqual(upgrade(*private, archive, lambda: None)['rows'], 1)
            with self.assertRaises(ValueError):
                upgrade(*group, archive, lambda: None)

    def test_range_upgrade_via_service_preserves_chunks_and_marks_archive(self):
        self.insert([(40, 1, 1800000020, '本人发言')])
        path, view = self.legacy(start=1800000016, end=1800000020)
        original = files(path.parent)
        self.insert([(41, 1, 1800000021, '下一条')])
        self.service = Service(ASSETS, self.root/'state')
        self.addCleanup(self.service.shutdown)
        self.service.library = self.lib
        preview = self.service.preview_incremental(folder=path.parent)
        self.assertTrue(preview['legacy'] and preview['before'] and preview['after'])
        self.assertEqual(original, files(path.parent))
        task = single.IncrementalExportTests.run_job(self, 'start_incremental',
                                                    {'token':preview['token'], 'direction':'both'})
        self.assertEqual(task['status'], 'completed', task['detail'])
        for name, content in original.items():
            if name != Path('index.html'):
                self.assertEqual((path.parent/name).read_bytes(), content)
        after = self.service.preview_incremental(folder=path.parent)
        self.assertEqual(after['count'], view['count']+preview['added'])
        self.assertFalse(after['legacy'] or after['added'])

    def test_missing_legacy_attachment_cannot_be_adopted(self):
        path, _ = self.legacy()
        next((path.parent/'resources'/'image').glob('*.png')).unlink()
        self.insert([(40, 1, 1800000122, '新增')])
        service = Service(ASSETS, self.root/'state')
        self.addCleanup(service.shutdown)
        service.library = self.lib
        with self.assertRaisesRegex(ValueError, '不完整'):
            service.preview_incremental(folder=path.parent)

    def test_unverified_or_edited_history_cannot_be_adopted(self):
        path, view = self.legacy()
        with closing(Archive(self.lib)) as archive:
            with patch.object(archive.data, 'wxid', 'wxid_other'), self.assertRaises(ValueError):
                upgrade(path, view, archive, lambda: None)
            with self.assertRaises(ValueError):
                upgrade(path, dict(view, count=0, chunks=[]), archive, lambda: None)
            chunk = path.parent/view['chunks'][0]['file']
            raw = chunk.read_text(encoding='utf-8')
            for broken in (raw + 'window.other=true;', raw[:-3], raw.replace('message 0', 'edited', 1)):
                chunk.write_text(broken, encoding='utf-8')
                with self.assertRaises(ValueError):
                    upgrade(path, view, archive, lambda: None)
            chunk.write_text(raw, encoding='utf-8')
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute(f'UPDATE "{self.table}" SET server_id=? WHERE local_id=1', ('changed',))
            with self.assertRaises(ValueError):
                upgrade(path, view, archive, lambda: None)
