"""Round-trip HTML updates through the real job queue using synthetic snapshots."""
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from core import incremental
from core.service import Service
from tests.test_core import SESSION
from tests.test_game_emojis import game_xml
from tests.test_resources import ASSETS, PNG, media_fixture
from tests.test_sqlite_export import sqlite_fixture
from wx4.reader import Wx4Data


def manifest(index):
    text = index.read_text(encoding='utf-8')
    return json.JSONDecoder().raw_decode(text.split('const manifest=', 1)[1])[0]


def files(folder):
    return {path.relative_to(folder): path.read_bytes() for path in folder.rglob('*') if path.is_file()}


class IncrementalExportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.library = media_fixture(self.root/'fixture')
        self.service = Service(ASSETS, self.root/'state')
        self.addCleanup(self.service.shutdown)
        self.service.library = self.library
        self.service.config['export_dir'] = str(self.root/'exports')
        self.table = Wx4Data.msg_table_for(SESSION)
        self.source = Path(self.library['root'])/'message'/'message_0.db'
        self.enterContext(patch('core.media_codec.app_data_root', return_value=self.root/'cache'))
        self.enterContext(patch('core.resources.ResourceStore._download', side_effect=AssertionError('offline only')))

    def add(self, number, body='新消息', kind=1, stamp=1800000015, server_id=None):
        # The original fixture ends at 1800000015 in shard 0.
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute(f'INSERT INTO "{self.table}" VALUES (?,?,?,?,?,?,?,NULL,NULL)',
                       (number, str(server_id or number), kind, number, 2, stamp, body))

    def run_job(self, action, payload, *, cancel=False):
        with patch.object(self.service.pool, 'submit') as submit:
            result = self.service.call(action, payload)
        run, task, work = submit.call_args.args
        self.assertEqual(task['id'], result['job'])
        if cancel:
            self.service.cancel(task['id'])
        run(task, work)
        return task

    def export(self, **options):
        task = self.run_job('export', {'sessions':[SESSION], 'format':'html', 'archiveZip':False, **options})
        self.assertEqual(task['status'], 'completed', task['detail'])
        return task

    def preview(self, task):
        return self.service.call('preview_incremental', {'id':task['id']})

    def start(self, preview, **kwargs):
        return self.run_job('start_incremental', {'token':preview.get('token')}, **kwargs)

    def rejected(self, preview):
        try:
            task = self.start(preview)
        except ValueError:
            return
        self.assertEqual(task['status'], 'failed', task['detail'])

    def test_other_formats_content_filters_and_zip_are_ineligible(self):
        self.service.library = sqlite_fixture(self.root/'others')
        for options in ({'format':'json'}, {'query':'message'}, {'kind':'image'},
                        {'archiveZip':True}):
            with self.subTest(options=options):
                task = self.export(**options)
                self.assertFalse(task.get('incremental'))
                with self.assertRaises(ValueError):
                    self.preview(task)

    def test_same_second_updates_preserve_history_resources_faces_and_preferences(self):
        self.add(16, '[微笑]')
        original = self.export(includeAvatars=False, skipDownloadResourceTypes=['video'])
        self.assertTrue(original['incremental'])
        index = self.service.task_file(original['id'])
        before = manifest(index)
        previous = {c['file']:(index.parent/c['file']).read_bytes() for c in before['chunks']}
        self.add(17, '[呲牙]')
        self.add(18, '<msg><img md5="' + 'a'*32 + '"/></msg>', 3)
        self.add(19, game_xml('dice', 6), 47)
        self.add(20, '<msg><videomsg md5="' + 'b'*32 + '"/></msg>', 43)
        self.add(21, '[呲牙]', server_id=17)
        preview = self.preview(original)
        self.assertEqual((preview['count'], preview['added']), (original['count'], 4))
        self.assertTrue(preview['name'] and preview['updated_at'])
        updated = self.start(preview)
        self.assertEqual((updated['status'], updated['progress'], updated['count']),
                         ('completed', 100, original['count']+4), updated['detail'])
        self.assertTrue(updated['incremental'])
        self.assertEqual(self.service.task_file(updated['id']), index)
        empty = self.preview(updated)
        self.assertEqual(empty['added'], 0)
        self.rejected(empty)
        self.add(22, stamp=1800000016)
        again = self.start(self.preview(updated))
        self.assertEqual(again['status'], 'completed', again['detail'])
        current = manifest(index)
        self.assertEqual(current['export_options'], before['export_options'])
        self.assertEqual(current['count'], again['count'])
        self.assertEqual(current['resource_summary'], again['resource_summary'])
        for name, data in previous.items():
            self.assertEqual((index.parent/name).read_bytes(), data)
        rows = []
        for chunk in current['chunks']:
            raw = (index.parent/chunk['file']).read_text(encoding='utf-8')
            rows.extend(json.loads(raw.removeprefix('window.__wxChunk=').removesuffix(';')))
        messages = {row['server_id']:row for row in rows}
        self.assertEqual(len(rows), original['count']+5)
        self.assertEqual(len(messages), len(rows))
        self.assertEqual([row['server_id'] for row in rows[-5:]], ['17','18','19','20','22'])
        self.assertFalse(any(row['avatar'] for row in rows))
        self.assertEqual(messages['20']['resource_status'], 'skipped')
        for number in ('18','19'):
            resource = messages[number]['resources'][0]
            self.assertTrue((index.parent/resource['path']).is_file())
            if number == '18':
                self.assertEqual((index.parent/resource['path']).read_bytes(), PNG)
        faces = current['incremental']['faces']
        for token in ('[微笑]', '[呲牙]'):
            self.assertTrue((index.parent/faces[token]).is_file())
        self.assertEqual(len(list(index.parent.rglob('builtin-faces/*.png'))), 2)

    def test_moved_outer_or_inner_folder_can_be_resumed_after_restart(self):
        task = self.export()
        outer = self.service.task_folder(task['id'])
        inner = self.service.task_file(task['id']).relative_to(outer).parent
        moved = self.root/'已移动的归档'
        self.assertEqual(outer.resolve().parent, self.root/'exports')
        outer.rename(moved)
        self.service.shutdown()
        self.service = Service(ASSETS, self.root/'state')
        self.addCleanup(self.service.shutdown)
        self.service.library = self.library
        self.add(16)
        for folder in (moved, moved/inner):
            preview = self.service.preview_incremental(folder=folder)
            self.assertEqual(preview['added'], 1)
        updated = self.start(preview)
        self.assertEqual(updated['status'], 'completed', updated['detail'])
        self.assertEqual(self.service.task_file(updated['id']), moved/inner/'index.html')
        self.assertEqual(self.preview(updated)['added'], 0)

    def test_wrong_account_and_changes_to_history_are_rejected(self):
        task = self.export()
        self.add(16)
        with patch.dict(self.library, wxid='wxid_other'):
            with self.assertRaises(ValueError):
                self.preview(task)
        preview = self.preview(task)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute(f'UPDATE "{self.table}" SET message_content=? WHERE local_id=1', ('历史内容被改动',))
        self.rejected(preview)
        with self.assertRaises(ValueError):
            self.preview(task)

    def test_missing_chunk_cannot_be_reported_as_up_to_date(self):
        task = self.export()
        index = self.service.task_file(task['id'])
        (index.parent/manifest(index)['chunks'][0]['file']).unlink()
        with self.assertRaisesRegex(ValueError, '不完整'):
            self.preview(task)

    def test_modified_chunk_is_rejected_even_after_preview(self):
        task = self.export()
        self.add(16)
        preview = self.preview(task)
        index = self.service.task_file(task['id'])
        chunk = index.parent/manifest(index)['chunks'][0]['file']
        chunk.write_bytes(chunk.read_bytes().replace(b'message 0', b'message x', 1))
        self.assertIn(b'message x', chunk.read_bytes())
        old = files(index.parent)
        self.rejected(preview)
        with self.assertRaises(ValueError):
            self.preview(task)
        self.assertEqual(files(index.parent), old)

    def test_preview_cancellation_and_expired_confirmations(self):
        task = self.export()
        self.add(16)
        old = self.service.preview_incremental(task['id'], request=1)
        fresh = self.service.preview_incremental(task['id'], request=2)
        self.service.call('cancel_incremental_preview', {'request':1})
        self.rejected(old)
        self.assertEqual(self.service._incremental['token'], fresh['token'])
        self.service.call('cancel_incremental_preview', {'request':2})
        self.rejected(fresh)

        def cancel_scan(path, groups, check):
            self.service.call('cancel_incremental_preview', {'request':3})
            check()

        with patch.object(incremental, 'verify', cancel_scan), self.assertRaises(ValueError):
            self.service.preview_incremental(task['id'], request=3)
        preview = self.preview(task)
        self.add(17)
        self.rejected(preview)
        self.assertEqual(self.preview(task)['added'], 2)

    def test_cancel_after_new_files_are_written_and_concurrent_publish(self):
        task = self.export()
        self.add(16)
        index = self.service.task_file(task['id'])
        original = files(index.parent)
        preview = self.preview(task)
        verify = incremental.verify

        def cancel_before_publish(*args):
            self.service.cancel(self.service.config['tasks'][-1]['id'])
            return verify(*args)

        with patch.object(incremental, 'verify', cancel_before_publish):
            self.assertEqual(self.start(preview)['status'], 'cancelled')
        self.assertEqual(files(index.parent), original)

        preview = self.preview(task)
        stale = dict(self.service._incremental)
        replace = os.replace
        blocked = []

        def attempt_second_writer(source, target):
            if Path(target) == index:
                with self.assertRaisesRegex(ValueError, '锁定归档'):
                    incremental.publish(stale, [])
                blocked.append(True)
            return replace(source, target)

        with patch('os.replace', attempt_second_writer):
            updated = self.start(preview)
        self.assertEqual(updated['status'], 'completed', updated['detail'])
        self.assertEqual(blocked, [True])
        self.rejected(preview)
        with self.assertRaisesRegex(ValueError, '已变化'):
            incremental.publish(stale, [])
        self.assertEqual(self.preview(updated)['added'], 0)

    def test_queued_archive_cannot_be_queued_again_from_either_entry_point(self):
        task = self.export()
        self.add(16)
        preview = self.preview(task)
        with patch.object(self.service.pool, 'submit') as submit:
            self.service.start_incremental(preview['token'])
        run, job, work = submit.call_args.args
        with self.assertRaisesRegex(ValueError,'正在更新'):
            self.preview(task)
        with self.assertRaisesRegex(ValueError,'正在更新'):
            self.service.preview_incremental(folder=self.service.task_folder(task['id']))
        run(job,work)
        self.assertEqual(job['status'], 'completed', job['detail'])
        self.assertEqual(self.preview(job)['choices'], [])

    def test_preview_counts_without_rendering_and_reuses_the_existing_face(self):
        self.add(16, '[微笑]')
        task = self.export()
        path = self.service.task_file(task['id'])
        initial = manifest(path)['incremental']['faces']
        self.add(17, '[微笑] 同一表情')
        with patch.object(Wx4Data, '_build_msg', side_effect=AssertionError('unneeded rendering')):
            preview = self.preview(task)
        updated = self.start(preview)
        self.assertEqual(updated['status'], 'completed', updated['detail'])
        self.assertEqual(initial, manifest(path)['incremental']['faces'])
        self.assertEqual(len(list(path.parent.rglob('builtin-faces/*.png'))), 1)

    def test_cancelled_and_failed_updates_keep_the_original_archive(self):
        task = self.export()
        self.add(16, '[微笑]')
        index = self.service.task_file(task['id'])
        outer = self.service.task_folder(task['id'])
        old = files(outer)
        cancelled = self.start(self.preview(task), cancel=True)
        self.assertEqual(cancelled['status'], 'cancelled')
        self.assertEqual(files(outer), old)
        replace = os.replace

        def fail_commit(source, target):
            if Path(target).resolve() == index:
                raise OSError('synthetic write failure')
            return replace(source, target)

        with patch('os.replace', fail_commit):
            failed = self.start(self.preview(task))
        self.assertEqual(failed['status'], 'failed', failed['detail'])
        self.assertEqual(files(outer), old)
        self.assertEqual(self.preview(task)['added'], 1)
