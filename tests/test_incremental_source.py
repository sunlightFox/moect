"""Incremental source validation against synthetic, two-shard message stores."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from core.data import Archive
from core.incremental_source import SourceCheck
from tests.test_core import SESSION, fixture
from wx4.reader import Wx4Data


class SourceCheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.library = fixture(self.root / 'db', count=4)
        self.table = Wx4Data.msg_table_for(SESSION)

    def change(self, sql, args=(), shard=1):
        with closing(sqlite3.connect(Path(self.library['root']) / 'message' / f'message_{shard}.db')) as db, db:
            db.execute(sql.format(table=self.table), args)

    def scan(self, check, **kwargs):
        with closing(Archive(self.library)) as archive:
            return list(archive.messages(SESSION, for_export=True, source_check=check, **kwargs))

    def test_same_second_and_resynced_rows_use_message_identity_not_text(self):
        initial = SourceCheck()
        self.assertEqual(len(self.scan(initial)), 4)
        insert = 'INSERT INTO {table} SELECT ?, ?, local_type, ?, real_sender_id, create_time, ' \
                 'message_content, compress_content, packed_info_data FROM {table} WHERE local_id=4'
        # An old row synced again, a new row appearing twice and two legitimate
        # local-only rows. All have the same sender, text and timestamp.
        for local, server in enumerate(['4', '9007199254740993', '9007199254740993', '0', None], 5):
            self.change(insert, (local, server, local))
        check = SourceCheck(initial.checkpoint())
        progress = []
        rows = self.scan(check, on_scan=progress.append)
        self.assertEqual([r['local_id'] for r in rows], [6, 8, 9])
        self.assertEqual(progress, [0, 1, 2, 3])
        self.assertEqual((check.scanned, check.checkpoint()['rows']), (3, 9))
        repeat = SourceCheck(check.checkpoint())
        with patch.object(Wx4Data, '_build_msg', side_effect=AssertionError('reparsed old row')):
            self.assertEqual(self.scan(repeat), [])
        self.assertEqual(repeat.checkpoint(), check.checkpoint())

    def test_conflicts_edits_reordering_and_shorter_history_fail_closed(self):
        initial = SourceCheck()
        self.scan(initial)
        for index, statement in enumerate((
            "INSERT INTO {table} VALUES (7,'4',1,7,1,1800000001,'changed',NULL,NULL)",
            "UPDATE {table} SET packed_info_data=x'11' WHERE local_id=2",
            "UPDATE {table} SET create_time=1 WHERE local_id=4",
            'DELETE FROM {table} WHERE local_id=4',
        )):
            with self.subTest(statement=statement):
                self.library = fixture(self.root / str(index), count=4)
                self.change(statement)
                check = SourceCheck(initial.checkpoint())
                with self.assertRaisesRegex(ValueError, '历史消息'):
                    self.scan(check)
                with self.assertRaises(ValueError):
                    check.checkpoint()

    def test_extend_both_boundaries_or_either_one_from_the_same_preview(self):
        self.library = fixture(self.root / 'range', count=12)
        ts = 1800000001
        original = SourceCheck()
        self.scan(original, options=dict(start=ts, end=ts))
        prior = original.checkpoint()
        # Copy one existing message outside each boundary. Both copies must be ignored.
        for local, stamp in ((13, ts - 1), (14, ts + 1)):
            self.change('INSERT INTO {table} SELECT ?, server_id, local_type, sort_seq, real_sender_id, ?, '
                        'message_content, compress_content, packed_info_data FROM {table} WHERE local_id=6',
                        (local, stamp))
        preview = SourceCheck(prior, start=ts, end=ts)
        with closing(Archive(self.library)) as archive:
            flags = [preview.is_before for _ in archive.messages(SESSION, source_check=preview, for_export=True)]
        self.assertEqual(flags, [True] * 4 + [False] * 4)
        for direction, options in [('before', dict(end=ts)), ('after', dict(start=ts)), ('both', {})]:
            with self.subTest(direction=direction):
                check = SourceCheck(prior, start=ts, end=ts, direction=direction)
                rows = self.scan(check, options=options)
                self.assertEqual(len(rows), 8 if direction == 'both' else 4)
                self.assertEqual(preview.checkpoint(direction), check.checkpoint())
                full = SourceCheck()
                self.scan(full, options=options)
                self.assertEqual(full.checkpoint(), check.checkpoint())
        # A one-sided update must not consume unseen newer rows if the old upper end is open.
        before = SourceCheck(prior, start=ts, direction='before')
        self.assertEqual(len(self.scan(before)), 4)
        self.assertEqual(before.checkpoint(), preview.checkpoint('before'))
        after = SourceCheck(before.checkpoint())
        self.assertEqual(len(self.scan(after)), 4)
        self.assertEqual(after.checkpoint(), preview.checkpoint())

        latest = SourceCheck(prior, start=ts, end=ts, direction='after')
        self.assertEqual(len(self.scan(latest, options=dict(start=ts))), 4)
        earlier = SourceCheck(latest.checkpoint(), start=ts, direction='before')
        self.assertEqual(len(self.scan(earlier)), 4)
        self.assertEqual(earlier.checkpoint(), preview.checkpoint())

        open_start = SourceCheck()
        self.scan(open_start, options=dict(end=ts))
        update = SourceCheck(open_start.checkpoint(), end=ts)
        self.assertEqual(len(self.scan(update)), 4)
        self.assertEqual(update.checkpoint('before'), open_start.checkpoint())
        self.assertEqual(update.checkpoint('after'), preview.checkpoint())

    def test_earlier_rows_cannot_mask_an_edited_or_conflicting_history(self):
        self.library = fixture(self.root / 'range', count=12)
        ts = 1800000001
        original = SourceCheck()
        self.scan(original, options=dict(start=ts, end=ts))
        prior = original.checkpoint()
        self.change("INSERT INTO {table} SELECT 14, server_id, local_type, 14, real_sender_id, ?, "
                    "message_content, compress_content, packed_info_data FROM {table} WHERE local_id=2",
                    (ts + 1,))
        with self.assertRaisesRegex(ValueError, '历史消息'):
            self.scan(SourceCheck(prior, start=ts, end=ts))
        self.change("UPDATE {table} SET message_content='edit' WHERE local_id=6")
        with self.assertRaisesRegex(ValueError, '历史消息'):
            self.scan(SourceCheck(prior, start=ts, end=ts, direction='before'), options=dict(end=ts))

    def test_equal_count_checks_history_without_a_temporary_index(self):
        initial = SourceCheck()
        self.scan(initial)
        with closing(Archive(self.library)) as archive, patch('core.incremental_source.sqlite3.connect',
                side_effect=AssertionError('unneeded ID index')):
            self.assertEqual(list(archive.messages(SESSION, source_check=SourceCheck(initial.checkpoint()))), [])
        self.change("UPDATE {table} SET message_content='modified' WHERE local_id=4")
        with self.assertRaisesRegex(ValueError, '历史消息'):
            self.scan(SourceCheck(initial.checkpoint()))

    def test_cancel_during_history_check_does_not_produce_a_checkpoint(self):
        self.library = fixture(self.root / 'larger', count=260)
        initial = SourceCheck()
        self.scan(initial)
        check = SourceCheck(initial.checkpoint())
        def cancel():
            raise InterruptedError()
        with self.assertRaises(InterruptedError):
            self.scan(check, cancel=cancel)
        with self.assertRaises(ValueError):
            check.checkpoint()
        self.assertEqual(self.scan(SourceCheck(initial.checkpoint())), [])
