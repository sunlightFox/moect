"""Synthetic backup integrity checks shared by all desktop builds."""
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from core.data import Archive, validate_root
from core.service import Service
from tests.test_core import SESSION, fixture
from wx4.reader import database_files

BIZ_METADATA = ('TimeStamp', 'wcdb_builtin_compression_record')


class BackupIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.base = self.root/'backup'
        self.library = fixture(self.base, count=12)
        self.shard = self.base/'message'/'message_1.db'
        self.copy = self.shard.with_name('message_1 (copy).db')

    def assert_count(self, count, library=None):
        with closing(Archive(library or self.library)) as archive:
            self.assertEqual(archive.message_count(SESSION, {}), count)
            self.assertEqual(len(list(archive.messages(SESSION))), count)

    def test_flat_snapshot_inside_wrapper_excludes_other_message_folders(self):
        (self.base/'session'/'session.db').rename(self.base/'session.db')
        other = self.root/'leftover'
        fixture(other, count=8)
        (other/'session'/'session.db').unlink()
        self.assert_count(12, dict(self.library, root=validate_root(self.root)))

    def test_copies_in_same_folder_are_read_once_and_not_removed(self):
        shutil.copyfile(self.shard, self.copy)
        self.assert_count(12)
        self.assertNotIn(self.copy, list(database_files(self.base)))
        self.assertTrue(self.copy.exists())
        self.shard.unlink()
        self.assert_count(12)

    def test_different_copies_are_not_silently_combined_or_dropped(self):
        shutil.copyfile(self.shard, self.copy)
        with closing(sqlite3.connect(self.copy)) as db, db:
            db.execute('UPDATE Name2Id SET user_name = "other"')
        with self.assertRaisesRegex(ValueError, '内容不同'):
            Archive(self.library)

    def test_different_journals_prevent_deduplication(self):
        shutil.copyfile(self.shard, self.copy)
        self.copy.with_name(self.copy.name+'-wal').write_bytes(b'pending changes')
        with self.assertRaisesRegex(ValueError, '内容不同'):
            Archive(self.library)

    def test_same_shard_number_in_another_subfolder_is_valid(self):
        second = self.shard.parent/'2025'
        second.mkdir()
        self.shard.rename(second/'message_0.db')
        self.assert_count(12)

    def service_with_backup(self):
        previous = self.root/'previous'
        fixture(previous, count=2)
        service = Service(Path('ui'), self.root/'state')
        self.addCleanup(service.shutdown)
        service.import_archive(previous)
        return service, previous

    def test_broken_shard_blocks_reopening_and_does_not_replace_current_backup(self):
        service, previous = self.service_with_backup()
        for content in (b'', b'corrupted'):
            with self.subTest(size=len(content)):
                self.shard.write_bytes(content)
                with self.assertRaisesRegex(ValueError, 'message_1.db'):
                    service.import_archive(self.base)
                self.assertEqual(service.library['root'], str(previous))
                with self.assertRaisesRegex(ValueError, 'message_1.db'):
                    Archive(self.library)

    def test_wrong_schema_is_not_a_message_database(self):
        self.shard.unlink()
        with closing(sqlite3.connect(self.shard)) as db, db:
            db.execute('CREATE TABLE unrelated (id INTEGER)')
        with self.assertRaisesRegex(ValueError, 'message_1.db'):
            Archive(self.library)

    def test_optional_media_is_not_required_but_fts_alone_is_insufficient(self):
        for name in ('media_0.db', 'message_fts.db', 'message_resource.db'):
            self.shard.with_name(name).write_bytes(b'unavailable')
        self.assert_count(12)
        self.shard.unlink()
        self.shard.with_name('message_0.db').unlink()
        with self.assertRaisesRegex(ValueError, '请选择'):
            validate_root(self.base)

    def test_biz_message_shards_also_support_backup_suffixes(self):
        self.shard.rename(self.shard.with_name('biz_message_1 (1).db'))
        self.shard.with_name('message_0.db').unlink()
        validate_root(self.base)
        self.assert_count(6)

    def add_shard(self, name, tables):
        path = self.shard.with_name(name)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('PRAGMA user_version = 1')  # Keep the zero-table case a valid SQLite file.
            for table in tables:
                db.execute(f'CREATE TABLE "{table}" (id INTEGER)')
        return path

    def test_empty_wechat_message_db_is_skipped(self):
        self.add_shard('biz_message_0.db', BIZ_METADATA)
        self.add_shard('biz_message_1 (1).db', BIZ_METADATA)
        self.assert_count(12)
        with closing(Archive(self.library)) as archive:
            self.assertEqual(len(archive.data.msg_dbs), 2)

    def test_incomplete_message_shard_is_not_mistaken_for_empty_biz_db(self):
        path = self.add_shard('message_2.db', BIZ_METADATA)
        try:
            with self.assertRaisesRegex(ValueError, 'message_2.db'):
                Archive(self.library).close()
        finally:
            path.unlink()

    def test_empty_biz_db_variants_are_skipped(self):
        # Accounts that never received biz messages have an empty or
        # metadata-only biz_message db whose exact tables vary; it must
        # not fail the whole connection.
        for tables in (('TimeStamp',), ('wcdb_builtin_compression_record',),
                       BIZ_METADATA + ('unrelated',), ()):
            with self.subTest(tables=tables):
                path = self.add_shard('biz_message_0.db', tables)
                try:
                    self.assert_count(12)
                finally:
                    path.unlink()

    def test_only_empty_biz_shard_cannot_replace_current_backup(self):
        service, previous = self.service_with_backup()
        self.shard.unlink()
        self.shard.with_name('message_0.db').unlink()
        self.add_shard('biz_message_0.db', BIZ_METADATA)
        with self.assertRaises(ValueError):
            service.import_archive(self.base)
        self.assertEqual(service.library['root'], str(previous))
