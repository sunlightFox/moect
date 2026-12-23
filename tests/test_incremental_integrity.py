"""Integrity checks include quiet HTML viewers without rereading unchanged media."""
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from core import incremental
from tests import test_incremental_batch as batch
from tests.test_incremental import files, manifest
from tests.test_resources import media_fixture


class IncrementalIntegrityTests(unittest.TestCase):
    setUp = batch.IncrementalBatchTests.setUp
    export = batch.IncrementalBatchTests.export
    run_job = batch.IncrementalBatchTests.run_job
    preview = batch.IncrementalBatchTests.preview

    def directory(self):
        task = self.export(sessions=list(batch.ROWS), start=batch.MINUTE, end=batch.MINUTE)
        entry = self.service.task_file(task['id'])
        chunks = {}
        for child in entry.parent.glob('*/index.html'):
            view = manifest(child)
            chunks[view['session']] = child.parent/view['chunks'][0]['file']
        return task, entry, chunks

    def test_label_cannot_be_mistaken_for_viewer_code(self):
        with closing(sqlite3.connect(self.root/'db/contact/contact.db')) as db, db:
            db.execute("UPDATE contact SET remark='const manifest=同事' WHERE username='friend'")
        task, entry, _ = self.directory()
        self.assertIn('const manifest=同事', entry.read_text('utf8'))
        preview = self.preview(task)
        self.assertEqual((preview['batch'], preview['added']), (3, 5))
        job = self.run_job('start_incremental', {'token':preview['token']})
        self.assertEqual(job['status'], 'completed', job['detail'])
        self.assertEqual(self.preview(job)['added'], 0)

    def test_damaged_quiet_child_is_rejected_even_with_original_size_and_mtime(self):
        task, _, chunks = self.directory()
        chunk = chunks['unchanged']
        original = chunk.stat()
        for data in (b'', b'x' * original.st_size):
            with self.subTest(size=len(data)):
                chunk.write_bytes(data)
                os.utime(chunk, ns=(original.st_atime_ns, original.st_mtime_ns))
                with self.assertRaisesRegex(ValueError, 'unchanged.*不完整'):
                    self.preview(task)

    def test_unselected_children_are_checked_again_before_committing(self):
        for name in ('unchanged', 'friend'):
            with self.subTest(session=name):
                task, entry, chunks = self.directory()
                preview = self.preview(task)
                chunks[name].write_bytes(b'')
                before = files(entry.parent)
                job = self.run_job('start_incremental', {'token':preview['token'], 'direction':'before'})
                self.assertEqual(job['status'], 'failed', job['detail'])
                self.assertEqual(files(entry.parent), before)

    def test_metadata_change_can_fall_back_to_full_checksum(self):
        task, _, chunks = self.directory()
        chunk = chunks['unchanged']
        os.utime(chunk, (1600000000, 1600000000))
        self.assertEqual(self.preview(task)['added'], 5)

    def test_quiet_viewer_does_not_reread_unchanged_media(self):
        self.service.library = media_fixture(self.root/'media')
        task = self.export()
        video, = self.service.task_file(task['id']).parent.rglob('*.mp4')
        with patch.object(incremental, 'open', create=True, wraps=open) as reads:
            self.assertEqual(self.preview(task)['added'], 0)
        self.assertNotIn(video, [Path(call.args[0]) for call in reads.call_args_list])
        video.write_bytes(b'')
        with self.assertRaisesRegex(ValueError, '不完整'):
            self.preview(task)
