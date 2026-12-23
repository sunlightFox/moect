"""Synthetic Moments paging and selection through the real service and archive writer."""
import json
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from core.account_assets import moment_from_row
from core.account_exporting import MomentResources
from core.service import Service
from tests.test_core import USER, fixture
from tests.test_resources import ASSETS, PNG
from wx4 import WECHAT_TIME_ZONE


class MomentsSelectionTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        library = fixture(root/'db', count=0)
        library['account_dir'] = str(root/'account')
        self.database = root/'db/sns/sns.db'
        self.database.parent.mkdir()
        start = int(datetime(2026, 12, 1, tzinfo=WECHAT_TIME_ZONE).timestamp())
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('CREATE TABLE SnsTimeLine(tid INTEGER, user_name TEXT, content TEXT)')
            for i in range(27):
                # Two distinct posts straddling the page boundary share both IDs and the author.
                tid = 2**53 + (14 if i == 15 else i)
                author = 'friend' if i % 3 == 1 else USER
                stamp = start + {0:-1, 1:0, 25:86399, 26:86400}.get(i, i)
                xml = (f'<TimelineObject><id>{tid}</id><username>{author}</username>'
                       f'<createTime>{stamp}</createTime><contentDesc>synthetic-{i:02d}</contentDesc></TimelineObject>')
                db.execute('INSERT INTO SnsTimeLine VALUES (?,?,?)', (tid, author, xml))
        self.enterContext(patch('core.media_codec.app_data_root', return_value=root/'cache'))
        self.enterContext(patch('core.resources.ResourceStore._download', side_effect=AssertionError('offline only')))
        self.service = Service(ASSETS, root/'state')
        self.addCleanup(self.service.shutdown)
        self.service.library = library
        self.exports = root/'exports'
        self.service.config['export_dir'] = str(self.exports)
        self.options = dict(kind='moments', scope='timeline')

    def preview(self, page=1):
        return self.service.account_assets(dict(self.options, page=page))

    def selection(self, view, ids=None, excluded=()):
        return dict(self.options, momentRevision=view['revision'], ids=ids, exclude_ids=list(excluded),
                    selectedCount=view['count']-len(excluded) if ids is None else len(ids))

    def run_export(self, options):
        task = self.service.export_account(dict(options, archiveZip=False))
        self.service.pool.submit(lambda: None).result(timeout=15)
        return next(t for t in self.service.config['tasks'] if t['id'] == task['job'])

    def check_output(self, options, texts):
        job = self.run_export(options)
        self.assertEqual((job['status'], job['count']), ('completed', len(texts)), job['detail'])
        entry = self.service.task_file(job['id'])
        data = json.loads((entry.parent/'data.json').read_text(encoding='utf8'))
        self.assertCountEqual([p['text'] for p in data['items']], texts)
        self.assertCountEqual(re.findall(r'synthetic-\d{2}', entry.read_text(encoding='utf8')), texts)

    def test_pages_reuse_index_and_cross_page_picks_do_not_expand_duplicate_ids(self):
        first = self.preview()
        with patch('core.account_assets.moment_from_row', wraps=moment_from_row) as parse:
            second, last = self.preview(2), self.preview(3)
            self.assertLessEqual(parse.call_count, 12+3)
        views = first, second, last
        self.assertEqual([(v['count'],v['page'],v['pages'],len(v['posts'])) for v in views],
                         [(27,1,3,12), (27,2,3,12), (27,3,3,3)])
        self.assertEqual(len({v['revision'] for v in views}), 1)
        posts = [p for v in views for p in v['posts']]
        self.assertEqual(len({p['key'] for p in posts}), 27)
        self.assertTrue(all(isinstance(p['key'], str) and p['key'] for p in posts))
        self.assertCountEqual([p['text'] for p in posts], [f'synthetic-{i:02d}' for i in range(27)])
        picks = [posts[11], posts[-1]]
        self.check_output(self.selection(first, [p['key'] for p in picks]), [p['text'] for p in picks])

    def test_turns_skip_media_io_and_cached_pages_do_not_reopen_archives(self):
        digest = 'a'*32
        folder = Path(self.service.library['account_dir'])/'cache/2026-12/Sns/Img'/digest[:2]
        folder.mkdir(parents=True)
        (folder/(digest[2:]+'.dat')).write_bytes(PNG)
        (folder/('b'*32)).write_bytes(PNG)
        media = (f'<ContentObject><mediaList><media><type>2</type><url md5="{digest}"/>'
                 '</media></mediaList></ContentObject></TimelineObject>')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE SnsTimeLine SET content=replace(content,'</TimelineObject>',?) "
                       "WHERE content LIKE '%synthetic-26%'", (media,))
        self.options['deferThumbnails'] = True
        with patch.object(MomentResources, '_local_index', side_effect=AssertionError('blocking scan')):
            first = self.preview()
            self.assertTrue(first['pendingThumbnails'])
            self.assertEqual(first['posts'][0]['image_count'], 1)
            self.assertNotIn('_media', json.dumps(first))
            with patch.object(self.service, 'archive', side_effect=AssertionError('reopened archive')):
                second = self.preview(2)
                self.assertNotIn('pendingThumbnails', second)
        request = dict(self.options, deferThumbnails=False, momentRevision=first['revision'])
        with patch.object(MomentResources, '_local_index', autospec=True,
                          side_effect=MomentResources._local_index) as scan:
            full = self.service.account_assets(request)
            self.assertEqual(set(scan.call_args.args[0].index), {digest})
            self.assertTrue(full['posts'][0]['thumbnails'])
            with patch.object(self.service, 'archive', side_effect=AssertionError('reopened archive')):
                self.assertEqual(self.preview(2), second)
                self.assertEqual(self.preview(), first)
            self.assertEqual(scan.call_count, 1)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('DELETE FROM SnsTimeLine WHERE rowid=1')
        with self.assertRaisesRegex(ValueError, '快照'):
            self.service.account_assets(request)
        self.assertEqual(self.preview()['count'], 26)

    def test_cross_page_picks_keep_unique_keys_without_a_native_rowid(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('ALTER TABLE SnsTimeLine RENAME TO original')
        for suffix in (') WITHOUT\nROWID', ', rowid TEXT)'):
            with self.subTest(schema=suffix):
                with closing(sqlite3.connect(self.database)) as db, db:
                    db.execute('DROP TABLE IF EXISTS SnsTimeLine')
                    db.execute('CREATE TABLE SnsTimeLine(tid INTEGER,user_name TEXT,content TEXT,pk INTEGER PRIMARY KEY'+suffix)
                    db.execute('INSERT INTO SnsTimeLine(tid,user_name,content,pk) SELECT tid,user_name,content,rowid FROM original')
                first = self.preview()
                posts = first['posts'] + self.preview(2)['posts']
                self.assertEqual(len({p['key'] for p in posts}), 24)
                picks = [posts[11], posts[13]]
                self.check_output(self.selection(first, [p['key'] for p in picks]), [p['text'] for p in picks])

    def test_full_image_uses_selection_key_when_tid_is_missing_or_untyped(self):
        folder = Path(self.service.library['account_dir'])/'cache/2026-12/Sns/Img'
        folder.mkdir(parents=True)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('ALTER TABLE SnsTimeLine RENAME TO original')
            db.execute('CREATE TABLE SnsTimeLine(tid,user_name TEXT,content TEXT)')
            for n, tid in enumerate((None, '', 123, '456'), 1):
                digest = f'{n:032x}'
                (folder/digest).write_bytes(PNG)
                media = f'<ContentObject><mediaList><media><type>2</type><url md5="{digest}"/></media></mediaList></ContentObject>'
                db.execute("INSERT INTO SnsTimeLine SELECT ?,user_name,replace(content,'</TimelineObject>',?) FROM original WHERE rowid=?",
                           (tid, media+'</TimelineObject>', n))
        posts = self.preview()['posts']
        self.assertEqual(len(posts), 4)
        for post in posts:
            payload = dict(kind='moment_image', **post['thumbnail_refs'][0])
            self.assertIn('url', self.service.preview_media(payload))
            self.assertEqual(payload['locator'], post['key'])
            self.assertNotIn('url', self.service.preview_media(dict(payload, key='0'*64)))
            if payload['row'] == '456':
                with self.assertRaises(ValueError):
                    self.service.preview_media(dict(payload, locator='-0'))
                self.assertNotIn('url', self.service.preview_media(dict(payload, locator='999')))
                del payload['locator']
                self.assertIn('url', self.service.preview_media(payload))

    def test_exclusions_across_pages_honor_author_and_date_filters(self):
        self.options.update(scope='self', start='2026-12-01', end='2026-12-01')
        first = self.preview()
        posts = first['posts'] + self.preview(2)['posts']
        expected = {f'synthetic-{i:02d}' for i in range(1,26) if i % 3 != 1}
        self.assertCountEqual([p['text'] for p in posts], expected)
        skip = [posts[0], posts[-1]]
        self.check_output(self.selection(first, excluded=[p['key'] for p in skip]), expected-{p['text'] for p in skip})

    def test_desktop_bridge_keeps_large_selection_lists_and_bounds_other_fields(self):
        from edge_app import Api
        api = Api(self.service)
        keys = [str(1000000+i) for i in range(10000)]
        with patch.object(self.service, 'call', return_value='queued') as submit:
            for selection in (dict(ids=keys,exclude_ids=[]),dict(ids=None,exclude_ids=keys)):
                payload = dict(self.options, **selection)
                self.assertGreater(len(json.dumps(payload)),100000)
                self.assertEqual(api.invoke('export_account',payload),{'result':'queued'})
                submit.assert_called_with('export_account',payload)
            self.assertIn('error',api.invoke('export_account',dict(self.options,ids=keys,query='x'*100001)))
            self.assertIn('error',api.invoke('account_assets',dict(self.options,ids=keys)))
            self.assertEqual(submit.call_count,2)

    def test_reading_refreshed_wal_snapshot_does_not_invalidate_first_preview(self):
        # Opening a WAL-mode resource snapshot can create an empty sidecar on the first read.
        root = self.database.parents[2]/'assets'
        target = root/'sns/sns.db'
        target.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.database)) as source, closing(sqlite3.connect(target)) as db:
            source.backup(db)
            db.execute('PRAGMA journal_mode=WAL')
        self.service.library['assets_root'] = str(root)
        first = self.preview()
        self.assertEqual(first['revision'], self.preview(2)['revision'])
        with closing(sqlite3.connect(target)) as db:
            db.execute('DELETE FROM SnsTimeLine WHERE rowid=1')
            db.commit()
            with self.assertRaises(ValueError):
                self.service.export_account(self.selection(first))
            self.assertEqual(self.preview()['count'], 26)

    def test_empty_or_stale_selection_never_queues_a_full_export(self):
        view = self.preview()
        with self.assertRaises(ValueError):
            self.service.export_account(self.selection(view, []))
        self.service.library = dict(self.service.library, assets_revision='new-snapshot')
        with self.assertRaises(ValueError):
            self.service.export_account(self.selection(view, [view['posts'][0]['key']]))
        self.assertFalse(self.service.config['tasks'])
        self.assertFalse(list(self.exports.glob('*')))

    def test_foreign_keys_never_silently_expand_or_partially_export(self):
        other = self.preview()['posts'][0]['key']
        self.options.update(scope='account', authorId='同事', start='2026-12-01', end='2026-12-01')
        view = self.preview()
        self.assertEqual(view['count'], 9)
        try:
            job = self.run_export(self.selection(view, [other, view['posts'][0]['key']]))
        except ValueError:
            pass
        else:
            self.assertEqual(job['status'], 'failed', job['detail'])
        self.assertFalse(list(self.exports.glob('*')))
