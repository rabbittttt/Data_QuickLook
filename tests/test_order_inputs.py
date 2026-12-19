"""Order source integration using fake SQLite snapshots and isolated workspaces."""
from contextlib import ExitStack, closing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from openpyxl import Workbook

import excel_parser
import server
from order_source import ORDER_FILES, database_path
from shared_sync import SharedFileMonitor
from warehouse import Warehouse


class OrderInputTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        base = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.root = base / '工作台数据'
        self.orders = self.root / 'shared' / '订单汇总'
        self.state = self.root / 'database' / 'quicklook'
        self.orders.mkdir(parents=True)
        self.store = Warehouse(self.state / 'warehouse.db')
        self.logical = self.orders / ORDER_FILES[0]
        self.other = self.orders / ORDER_FILES[1]
        self.archive = self.logical.with_name(self.logical.stem + '_2021-2025.xlsx')
        stack.enter_context(patch.dict(os.environ, {
            'ORDER_SOURCE_MODE': 'auto', 'ORDER_PREPROCESS_DB': '',
            'SHARED_DATA_ROOT': '', 'PLANHUB_DATA_ROOT': str(self.root),
        }))
        stack.enter_context(patch.multiple(
            server, ROOT=base / '数据速查', STORE=self.store, DATA_DIR=self.state,
            SHARED_FILES=frozenset(), ORDER_PATHS={}, SHARED_PENDING={}, STATUS={'busy': False, 'errors': []},
        ))
        stack.enter_context(patch.object(excel_parser, 'OVERRIDES', self.state / 'recognition.json'))
        self.clock = 0
        self.monitor = SharedFileMonitor(server.shared_sources, self.store.file_versions,
                                         lambda: self.clock, order_cache=self.state / '.order-source')
        self.db = database_path(self.orders)
        self.db.parent.mkdir(parents=True)
        self.source = stack.enter_context(closing(sqlite3.connect(self.db)))
        self.source.executescript("""
            CREATE TABLE run_file(file_name, run_id, file_id, saved_at, sheets, rows, cells);
            CREATE TABLE sheet(run_id, parent_key, sheet_key, name, ordinal, rows, cols, freeze, state);
            CREATE TABLE cell(run_id, parent_key, sheet_key, row, col, number, number_format, data_type, text);
            CREATE TABLE "merge"(run_id, parent_key, sheet_key, min_row, min_col, max_row, max_col);
        """)

    def add(self, path, sales, *, run='run1', saved='2026-12-03 13:01:00.000'):
        key = run, 'id-' + path.name
        with self.source as con:
            con.execute('INSERT INTO run_file VALUES (?,?,?,?,2,3,4)', (path.name, *key, saved))
            con.execute('INSERT INTO sheet VALUES (?,?,?, ?,1,1,2,NULL,"hidden")', (*key, 'extra', '附表'))
            con.execute('INSERT INTO sheet VALUES (?,?,?, ?,0,3,3,NULL,"visible")', (*key, 'main', '主表'))
            con.execute('INSERT INTO "merge" VALUES (?,?,"extra",1,1,1,2)', key)
            con.execute('INSERT INTO cell VALUES (?,?,"extra",1,1,NULL,"General","f","=1+2")', key)
            con.executemany('INSERT INTO cell VALUES (?,?,"main",?,?,?,?,?,?)', [
                (*key, 1, i, None, 'General', 's', value)
                for i, value in enumerate(('日期', '销量', '占比'), 1)
            ])
            for idx, pct in enumerate((28.2, 0.456), 2):
                con.executemany('INSERT INTO cell VALUES (?,?,"main",?,?,?,?,?,?)', [
                    (*key, idx, 1, None, 'YYYY-MM-DD', 's', f'26/12/0{idx}'),
                    (*key, idx, 2, sales, 'General', 'n', None),
                    (*key, idx, 3, pct, '0%', 'n', None),
                ])

    def excel(self, path, sales):
        path.parent.mkdir(parents=True, exist_ok=True)
        book = Workbook()
        book.active.title = '主表'
        book.active.append(['日期', '销量', '占比'])
        for day in (2, 3):
            book.active.append([f'26/12/0{day}', sales, 28.2])
            book.active.cell(day, 3).number_format = '0%'
        book.save(path)
        book.close()

    def check(self, now):
        self.clock = now
        stop = Mock()
        stop.is_set.side_effect = [False, True]

        def sync(ready):
            if server.claim_sync(ready):
                server.sync_worker()

        with patch.object(server, 'SharedFileMonitor', return_value=self.monitor), \
             patch.object(server, 'request_sync', side_effect=sync):
            server.watch_shared(stop)
        return server.STATUS['shared_errors'] + server.STATUS['errors']

    def table(self, path):
        return next(row for row in server.catalog() if row['file_path'] == str(path) and row['sheet_name'] == '主表')

    def assert_sales(self, path, sales):
        table = self.table(path)
        self.assertFalse(table['archived'])
        frame = self.store.load(table['id'])
        self.assertEqual(frame.iloc[0]['销量'], sales)
        self.assertEqual(server.original_sheet(str(path))['rows'][1][1], sales)

    def test_auto_latest_per_name_and_same_sheet_across_files(self):
        self.excel(self.logical, 99)
        self.excel(self.other, 5)
        self.excel(self.archive, 3)
        self.add(self.logical, 101)
        self.add(self.logical, 12, run='run9', saved='2026-12-01 11:59:00.000')
        self.add(self.orders / ORDER_FILES[2], 41)
        self.add(self.orders / ORDER_FILES[3], 32, run='run2')
        self.assertFalse(self.check(0))
        self.assertEqual(server.workbook_list(), [])
        self.assertFalse(self.check(60))
        for path, sales in [(self.logical, 101), (self.other, 5), (self.archive, 3),
                            (self.orders / ORDER_FILES[2], 41), (self.orders / ORDER_FILES[3], 32)]:
            self.assert_sales(path, sales)
        self.assertEqual(server.workbook_info(self.logical)['sheets'], ['主表', '附表'])
        self.assertEqual(server.original_sheet(self.logical)['rows'][1:], [
            ['26/12/02', 101, '28.2%'], ['26/12/03', 101, '45.6%']])
        extra = server.original_sheet(self.logical, '附表')
        self.assertEqual(extra['rows'], [['=1+2', None]])
        self.assertEqual(extra['merges'], [[1, 1, 2, 1]])
        self.assertNotIn('.order-source', str(server.workbook_list()))
        server.save_recognition(self.table(self.logical), 'A1:C3', '手动规则')
        self.assertEqual(self.table(self.logical)['table_name'], '手动规则')
        self.assertNotIn('.order-source', excel_parser.OVERRIDES.read_text('utf-8'))

    def test_source_transition_and_overwrite_keep_identity_after_stable_window(self):
        self.excel(self.logical, 23)
        self.check(0)
        self.assertFalse(self.check(60))
        table = self.table(self.logical)
        self.assertAlmostEqual(self.store.load(table['id']).iloc[0]['占比'], .282)
        self.add(self.logical, 88)
        self.check(300)
        with self.source as con:
            con.execute("UPDATE run_file SET saved_at='2026-12-03 13:02:00.000'")
            con.execute("UPDATE cell SET number=89 WHERE col=2 AND data_type='n'")
        self.assertFalse(self.check(360))
        self.assert_sales(self.logical, 23)
        self.assertFalse(self.check(420))
        self.assert_sales(self.logical, 89)
        self.assertEqual(self.table(self.logical)['id'], table['id'])
        self.assertEqual(len(server.workbook_list()), 1)
        self.assertEqual(server.workbook_list()[0]['id'], server.workbook_id(self.logical))

    def test_broken_source_does_not_revert_to_stale_excel(self):
        self.excel(self.logical, 23)
        self.add(self.logical, 412)
        self.check(0)
        self.assertFalse(self.check(60))
        self.source.execute('BEGIN EXCLUSIVE')
        self.assertTrue(self.check(300))
        self.source.rollback()
        self.assert_sales(self.logical, 412)
        with self.source as con:
            con.execute("UPDATE run_file SET sheets=4, saved_at='2026-12-04 11:00:00.000'")
        self.assertTrue(self.check(600))
        self.assert_sales(self.logical, 412)
        with self.source as con:
            con.execute("UPDATE run_file SET sheets=2")
            con.execute("UPDATE cell SET number=413 WHERE col=2 AND data_type='n'")
        self.assertFalse(self.check(900))
        self.assertFalse(self.check(960))
        self.assert_sales(self.logical, 413)

    def test_sqlite_reports_missing_and_preserves_unrelated_excel_and_uploads(self):
        os.environ['ORDER_SOURCE_MODE'] = 'sqlite'
        self.add(self.archive, 7)
        self.excel(self.logical, 999)
        other = self.orders / '其他.xlsx'
        upload = self.state / 'uploads' / self.logical.name
        self.excel(other, 14)
        self.excel(upload, 20)
        self.store.register_upload(upload)
        self.assertIn(self.logical.name, ''.join(self.check(0)))
        self.assertIn('缺数据', ''.join(self.check(60)))
        self.assert_sales(self.archive, 7)
        self.assert_sales(upload, 20)
        self.assert_sales(other, 14)
        self.assertNotIn(server.workbook_id(self.logical), server.workbook_files())

    def test_db_only_installation_without_shared_folders(self):
        self.orders.rmdir()
        self.orders.parent.rmdir()
        self.add(self.logical, 54)
        self.assertFalse(self.check(0))
        self.assertFalse(self.check(60))
        self.assert_sales(self.logical, 54)
        self.assertFalse(self.orders.parent.exists())

    def test_excel_mode_does_not_probe_database(self):
        os.environ['ORDER_SOURCE_MODE'] = 'excel'
        self.add(self.logical, 222)
        self.excel(self.logical, 11)
        with patch('order_source.database_path', side_effect=AssertionError('unexpected DB access')):
            self.assertFalse(self.check(0))
            self.assertFalse(self.check(60))
        self.assert_sales(self.logical, 11)
