"""Bidirectional HTML updates through Service with synthetic two-shard snapshots."""
import json
import os
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from core.exporting import FORMATS
from core.service import Service
from tests import test_incremental as single
from tests.test_core import SESSION, fixture
from tests.test_resources import ASSETS
from wx4 import WECHAT_TIME_ZONE
from wx4.reader import Wx4Data


MINUTE = '2026-01-16T12:00'
BASE = int(datetime.fromisoformat(MINUTE).replace(tzinfo=WECHAT_TIME_ZONE).timestamp())
# (message id, seconds from the selected minute, database shard)
ROWS = {
    SESSION: [(11, -2, 0), (12, -1, 1), (13, 0, 0), (14, 0, 1), (15, 59, 0), (16, 60, 0), (17, 60, 1)],
    'friend': [(21, 2, 0), (22, 61, 1)],
    'unchanged': [(31, 10, 0)],
}


class IncrementalBatchTests(unittest.TestCase):
    run_job = single.IncrementalExportTests.run_job
    export = single.IncrementalExportTests.export
    preview = single.IncrementalExportTests.preview

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        root = self.root/'db'
        library = fixture(root, count=0)
        with closing(sqlite3.connect(root/'session'/'session.db')) as db, db:
            db.executemany('INSERT INTO SessionTable VALUES (?, ?, ?, ?)',
                           [(name, BASE, BASE, '') for name in ROWS if name != SESSION])
        for shard in range(2):
            with closing(sqlite3.connect(root/'message'/f'message_{shard}.db')) as db, db:
                for name, records in ROWS.items():
                    table = Wx4Data.msg_table_for(name)
                    if name != SESSION:
                        db.execute(f'CREATE TABLE {table} AS SELECT * FROM {Wx4Data.msg_table_for(SESSION)} WHERE 0')
                    db.executemany(f'INSERT INTO {table} VALUES (?, ?, 1, ?, 2, ?, ?, NULL, NULL)',
                                   [(i, str(i), i, BASE+offset, f'合成消息 {i}')
                                    for i, offset, part in records if part == shard])
        self.enterContext(patch('core.media_codec.app_data_root', return_value=self.root/'cache'))
        self.enterContext(patch('core.resources.ResourceStore._download', side_effect=AssertionError('offline only')))
        self.service = Service(ASSETS, self.root/'state')
        self.addCleanup(self.service.shutdown)
        self.service.library = library
        self.service.config['export_dir'] = str(self.root/'exports')

    def check_messages(self, entry, expected):
        view = single.manifest(entry)
        self.assertEqual(view['count'], len(expected))
        ids = []
        for chunk in view['chunks']:
            text = (entry.parent/chunk['file']).read_text(encoding='utf8')
            rows = json.loads(text.removeprefix('window.__wxChunk=').removesuffix(';'))
            self.assertEqual(len(rows), chunk['count'])
            stamps = [row['create_time'] for row in rows]
            self.assertEqual((chunk['start_time'], chunk['end_time']), (min(stamps), max(stamps)))
            ids.extend(int(row['server_id']) for row in rows)
        self.assertEqual(ids, expected)

    def test_range_both_directions_keeps_order_and_same_second_messages(self):
        original = self.export(start=MINUTE, end=MINUTE)
        entry = self.service.task_file(original['id'])
        self.check_messages(entry, [13, 14, 15])
        preview = self.service.preview_incremental(original['id'])
        self.assertEqual((preview['before'], preview['after'], preview['added']), (2, 2, 4))
        updated = self.run_job('start_incremental', {'token':preview['token']})
        self.assertEqual(updated['status'], 'completed', updated['detail'])
        self.assertEqual(self.service.task_file(updated['id']), entry)
        self.check_messages(entry, [11, 12, 13, 14, 15, 16, 17])
        stats = self.service.call('session_stats', {'scope':self.service.state()['session_scope']})['group:'+SESSION]
        self.assertEqual((stats['successfulExportCount'],stats['exportedMessageCount']),(2,7))
        self.assertEqual(self.preview(updated)['added'], 0)

    def test_end_minute_includes_fractional_seconds_in_preview_export_and_incremental(self):
        path = Path(self.service.library['root'])/'message'/'message_0.db'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(f"INSERT INTO {Wx4Data.msg_table_for(SESSION)} VALUES (18,'18',1,1,2,?,'小数时间',NULL,NULL)",
                       (BASE+59.9999,))
        preview = self.service.qce_preview(dict(peer={'peerUid':SESSION},
            filter={'startTime':BASE*1000, 'endTime':BASE*1000+59999}))
        self.assertEqual(preview['totalCount'], 4)
        for fmt in sorted(FORMATS):
            with self.subTest(fmt=fmt):
                job = self.export(format=fmt, start=MINUTE, end=MINUTE)
                self.assertEqual(job['count'], 4)
                if fmt == 'html':
                    self.check_messages(self.service.task_file(job['id']), [13, 14, 15, 18])
                    delta = self.preview(job)
                    self.assertEqual((delta['before'], delta['after']), (2, 2))
                    updated = self.run_job('start_incremental', {'token':delta['token']})
                    self.check_messages(self.service.task_file(updated['id']), [11,12,13,14,15,18,16,17])
                    self.assertEqual(self.preview(updated)['added'], 0)

    def test_backfill_keeps_fractional_seconds_and_checkpoint(self):
        path = Path(self.service.library['root'])/'message'/'message_0.db'
        with closing(sqlite3.connect(path)) as db, db:
            db.executemany(f"INSERT INTO {Wx4Data.msg_table_for(SESSION)} VALUES (?,?,1,1,2,?,'小数时间',NULL,NULL)",
                           [(10, '10', BASE-3.5), (18, '18', BASE-0.5)])
        original = self.export(start=MINUTE, end=MINUTE)
        preview = self.preview(original)
        self.assertEqual((preview['before'], preview['after']), (4, 2))
        updated = self.run_job('start_incremental', {'token':preview['token']})
        self.assertEqual(updated['status'], 'completed', updated['detail'])
        self.check_messages(self.service.task_file(updated['id']), [10,11,12,18,13,14,15,16,17])
        self.assertEqual(self.preview(updated)['added'], 0)

    def test_invalid_times_keep_the_same_order_as_a_full_export(self):
        original = self.export(start=MINUTE)
        path = Path(self.service.library['root'])/'message'/'message_0.db'
        with closing(sqlite3.connect(path)) as db, db:
            db.executemany(f"INSERT INTO {Wx4Data.msg_table_for(SESSION)} VALUES (?,?,1,1,2,?,'无时间',NULL,NULL)",
                           [(10, '10', None), (18, '18', 'invalid')])
        preview = self.preview(original)
        self.assertEqual((preview['before'], preview['after']), (3, 1))
        updated = self.run_job('start_incremental', {'token':preview['token']})
        self.assertEqual(updated['status'], 'completed', updated['detail'])
        self.check_messages(self.service.task_file(updated['id']), list(range(10,19)))
        self.assertEqual(self.preview(updated)['added'], 0)

    def test_later_snapshot_can_add_even_earlier_messages_after_a_backfill(self):
        task = self.export(start=MINUTE, end=MINUTE)
        first = self.run_job('start_incremental', {'token':self.preview(task)['token'], 'direction':'before'})
        self.assertEqual(first['status'], 'completed', first['detail'])
        db_path = Path(self.service.library['root'])/'message'/'message_0.db'
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute(f'INSERT INTO {Wx4Data.msg_table_for(SESSION)} VALUES (10,"10",1,10,2,?,"更早",NULL,NULL)',
                       (BASE-3,))
        preview = self.preview(first)
        self.assertEqual((preview['before'], preview['after']), (1, 2))
        final = self.run_job('start_incremental', {'token':preview['token'], 'direction':'both'})
        self.assertEqual(final['status'], 'completed', final['detail'])
        self.check_messages(self.service.task_file(final['id']), list(range(10,18)))
        self.assertEqual(self.preview(final)['added'], 0)

    def test_empty_range_and_batch_single_direction(self):
        empty = self.export(start='2026-01-16T11:00', end='2026-01-16T11:01')
        preview = self.preview(empty)
        self.assertEqual((preview['count'],preview['before'],preview['after']), (0,0,7))
        updated = self.run_job('start_incremental', {'token':preview['token'], 'direction':'after'})
        self.assertEqual(updated['status'], 'completed', updated['detail'])
        self.check_messages(self.service.task_file(updated['id']), list(range(11,18)))

        task = self.export(sessions=list(ROWS), start=MINUTE, end=MINUTE)
        preview = self.preview(task)
        self.assertEqual([(c['direction'],c['changed'],c['added']) for c in preview['choices']],
                         [('before',1,2), ('after',2,3), ('both',2,5)])
        first = self.run_job('start_incremental', {'token':preview['token'], 'direction':'before'})
        self.assertEqual(first['status'], 'completed', first['detail'])
        self.assertEqual((first['count'], first['session_exported']), (7,1))
        preview = self.preview(first)
        self.assertEqual((preview['before'],preview['after'],preview['changed']), (0,3,2))
        second = self.run_job('start_incremental', {'token':preview['token'], 'direction':'after'})
        self.assertEqual(second['status'], 'completed', second['detail'])
        self.assertEqual(self.preview(second)['added'], 0)

    def test_mixed_batch_keeps_each_start_even_without_visible_earlier_messages(self):
        table = Wx4Data.msg_table_for
        path = Path(self.service.library['root'])/'message'/'message_0.db'
        with closing(sqlite3.connect(path)) as db, db:
            db.executemany(f'INSERT INTO {table("unchanged")} VALUES (?,?,?,1,2,?,"测试",NULL,NULL)',
                           [(30,"30",10000,BASE-2), (32,"32",1,BASE+61)])
        task = self.export(sessions=list(ROWS), start=MINUTE, end=MINUTE, includeSystemMessages=False)
        updated = self.run_job('start_incremental', {'token':self.preview(task)['token'], 'direction':'both'})
        self.assertEqual(updated['status'], 'completed', updated['detail'])
        with closing(sqlite3.connect(path)) as db, db:
            for session in ('friend', 'unchanged'):
                db.execute(f'INSERT INTO {table(session)} VALUES (19,"19",1,19,2,?,"更早",NULL,NULL)', (BASE-5,))
        preview = self.preview(updated)
        self.assertEqual((preview['before'], preview['after'], preview['changed']), (2, 0, 2))
        final = self.run_job('start_incremental', {'token':preview['token'], 'direction':'before'})
        self.assertEqual(final['status'], 'completed', final['detail'])
        self.assertEqual(self.preview(final)['added'], 0)

    def test_batch_forward_returns_to_directory_and_size_tracks_growing_counts(self):
        task = self.export(sessions=list(ROWS), start=MINUTE, end=MINUTE)
        entry = self.service.task_file(task['id'])
        xml = ('<msg><appmsg><type>19</type><title>转发</title><recorditem><![CDATA[<recordinfo>'
               '<datalist count="1"><dataitem datatype="1"><datadesc>内容</datadesc></dataitem>'
               '</datalist></recordinfo>]]></recorditem></appmsg></msg>')
        with closing(sqlite3.connect(Path(self.service.library['root'])/'message'/'message_0.db')) as db, db:
            db.executemany(f'INSERT INTO {Wx4Data.msg_table_for(SESSION)} VALUES (?,?,?,1,2,?,?,NULL,NULL)',
                           [(i, str(i), 49 if i == 18 else 1, BASE+i+60, xml if i == 18 else '新增') for i in range(18,21)])
        updated = self.run_job('start_incremental', {'token':self.preview(task)['token']})
        self.assertEqual(updated['status'], 'completed', updated['detail'])
        page, = entry.parent.rglob('forward_*.html')
        for viewer in (page, page.parent.parent/'index.html'):
            link = re.search(r'<a href="([^"]+)">返回会话目录</a>', viewer.read_text(encoding='utf8'))
            self.assertEqual((viewer.parent/link[1]).resolve(), entry)
        self.assertEqual(updated['size_info']['bytes'], sum(map(len, single.files(entry.parent).values())))

    def test_unselected_batch_child_moved_after_preview_aborts_without_changing_other_files(self):
        task = self.export(sessions=list(ROWS), start=MINUTE, end=MINUTE)
        root = self.service.task_file(task['id']).parent
        preview = self.preview(task)
        quiet = next(p for p in root.glob('*/index.html') if single.manifest(p)['session'] == 'unchanged')
        quiet.rename(quiet.with_name('moved.html'))
        original = single.files(root)
        failed = self.run_job('start_incremental', {'token':preview['token']})
        self.assertEqual(failed['status'], 'failed', failed['detail'])
        self.assertEqual(single.files(root), original)

    def test_cancel_queued_batch_persists_details_and_immediately_allows_retry(self):
        task = self.export(sessions=list(ROWS), start=MINUTE, end=MINUTE)
        with patch.object(self.service.pool, 'submit') as submit:
            self.service.start_incremental(self.preview(task)['token'])
        run, job, work = submit.call_args.args
        saved = json.loads(self.service.config_path.read_text(encoding='utf8'))['tasks'][-1]
        self.assertEqual(saved, job)
        self.service.cancel(job['id'])
        self.assertEqual(job['status'], 'cancelled')
        fresh = self.preview(task)
        self.service.delete_task(job['id'])
        run(job, work)
        self.assertEqual(job['status'], 'cancelled')
        retry = self.run_job('start_incremental', {'token':fresh['token']})
        self.assertEqual(retry['status'], 'completed', retry['detail'])

    def test_range_one_side_then_the_other_in_either_order(self):
        for first, ids in [('after', [13, 14, 15, 16, 17]), ('before', [11, 12, 13, 14, 15])]:
            with self.subTest(first=first):
                task = self.export(start=MINUTE, end=MINUTE)
                entry = self.service.task_file(task['id'])
                remaining = 'after' if first == 'before' else 'before'
                for direction, expected in [(first, ids), (remaining, [11, 12, 13, 14, 15, 16, 17])]:
                    preview = self.preview(task)
                    self.assertEqual(preview[direction], 2)
                    if direction == remaining:
                        self.assertEqual((preview[first], preview['added']), (0, 2))
                    task = self.run_job('start_incremental', {'token':preview['token'], 'direction':direction})
                    self.assertEqual(task['status'], 'completed', task['detail'])
                    self.check_messages(entry, expected)
                self.assertEqual(self.preview(task)['added'], 0)

    def test_batch_updates_only_changed_sessions_and_refreshes_directory_and_progress(self):
        task = self.export(sessions=list(ROWS), start=MINUTE, end=MINUTE)
        entry = self.service.task_file(task['id'])
        children = {single.manifest(p)['session']:p for p in entry.parent.glob('*/index.html')}
        self.assertEqual(set(children), set(ROWS))
        quiet = children['unchanged'].parent
        original = single.files(quiet)
        stamp = children['unchanged'].stat()
        preview = self.service.preview_incremental(folder=entry.parent)
        self.assertEqual([preview[k] for k in ('count','before','after','added','batch','changed')], [5,2,3,5,3,2])
        progress = []
        update = self.service._update

        def track(job, **values):
            update(job, **values)
            if job.get('kind') == 'export' and 'progress' in values:
                progress.append(job['progress'])

        with patch.object(self.service, '_update', track):
            updated = self.run_job('start_incremental', {'token':preview['token'], 'direction':'both'})
        self.assertEqual(updated['status'], 'completed', updated['detail'])
        self.assertEqual((updated['progress'], updated['count']), (100, 10))
        stats = self.service.session_stats(self.service.state()['session_scope'])
        self.assertEqual(sum(row['exportedMessageCount'] for row in stats.values()),10)
        self.assertEqual(stats['friend:unchanged']['successfulExportCount'],1)
        self.assertTrue(any(0 < n < 100 for n in progress), progress)
        self.assertEqual(progress, sorted(progress))
        detail = self.service.task_session_progress({'id':updated['id']})
        self.assertEqual(detail['total'], 2)
        self.assertEqual({row['status'] for row in detail['rows']}, {'completed'})
        self.assertEqual({row['name'] for row in detail['rows']},
                         {single.manifest(children[name])['name'] for name in (SESSION, 'friend')})
        self.assertEqual(self.service.task_file(updated['id']), entry)
        self.assertEqual(single.files(quiet), original)
        now = children['unchanged'].stat()
        self.assertEqual((now.st_mtime_ns, now.st_ino), (stamp.st_mtime_ns, stamp.st_ino))
        directory = entry.read_text(encoding='utf8')
        for name, child in children.items():
            expected = [row[0] for row in ROWS[name]]
            self.check_messages(child, expected)
            link = quote(child.relative_to(entry.parent).as_posix())
            self.assertRegex(directory, rf'href="{re.escape(link)}"[^>]*>[^<]*</a>\s*<span>{len(expected)} 条')
            self.assertIn('../index.html', child.read_text(encoding='utf8'))
        self.assertEqual(self.preview(updated)['added'], 0)

    def test_batch_cancel_or_directory_publish_failure_keeps_original_archive(self):
        task = self.export(sessions=list(ROWS), start=MINUTE, end=MINUTE)
        entry = self.service.task_file(task['id'])
        original = single.files(entry.parent)
        cancelled = self.run_job('start_incremental', {'token':self.preview(task)['token']}, cancel=True)
        self.assertEqual(cancelled['status'], 'cancelled')
        self.assertEqual(single.files(entry.parent), original)
        preview = self.preview(task)
        replace = os.replace

        def fail_directory(source, target):
            if Path(target).resolve() == entry:
                raise OSError('synthetic batch directory write failure')
            return replace(source, target)

        with patch('os.replace', fail_directory):
            failed = self.run_job('start_incremental', {'token':preview['token'], 'direction':'both'})
        self.assertEqual(failed['status'], 'failed', failed['detail'])
        self.assertEqual(single.files(entry.parent), original)
        self.assertEqual(self.preview(task)['added'], 5)
