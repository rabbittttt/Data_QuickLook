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
            'ORDER_SOURCE_MODE': 'auto', 'ORDER_PREPROCESS_DB': '', 'FORECAST_SUMMARY_DB': '',
            'SHARED_DATA_ROOT': '', 'PLANHUB_DATA_ROOT': str(self.root),
        }))
        stack.enter_context(patch.multiple(
            server, ROOT=base / '数据速查', STORE=self.store, DATA_DIR=self.state,
            SHARED_FILES=frozenset(), ORDER_PATHS={}, SHARED_PENDING={}, STATUS={'busy': False, 'errors': []},
        ))
        stack.enter_context(patch.object(excel_parser, 'OVERRIDES', self.state / 'recognition.json'))
        self.clock = 0
        self.monitor = SharedFileMonitor(server.shared_sources, self.store.file_versions,
                                         lambda: self.clock, include_orders=True)
        self.db = database_path(self.orders)
        self.db.parent.mkdir(parents=True)
        self.source = stack.enter_context(closing(sqlite3.connect(self.db)))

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

    def test_default_rejects_legacy_and_never_imports_shadow_excel(self):
        self.excel(self.logical, 999)
        os.environ.pop('ORDER_SOURCE_MODE')
        import order_source
        self.assertEqual(order_source.mode(), 'auto')
        self.source.execute('CREATE TABLE run_file(file_name TEXT)')
        self.assertIn('op2_contract', ''.join(self.check(0)))
        self.assertNotIn(server.workbook_id(self.logical), server.workbook_files())

    def test_default_auto_fills_unpublished_and_preserves_other_files(self):
        os.environ.pop('ORDER_SOURCE_MODE')
        self.business_report()
        self.excel(self.other, 999)
        other = self.orders / '其他.xlsx'
        upload = self.state / 'uploads' / self.logical.name
        self.excel(other, 14)
        self.excel(upload, 20)
        self.store.register_upload(upload)
        self.assertNotIn('缺数据', ''.join(self.check(0)))
        errors = ''.join(self.check(60))
        self.assertNotIn('缺数据', errors)
        self.assert_sales(upload, 20)
        self.assert_sales(other, 14)
        self.assert_sales(self.other, 999)

    def test_strict_database_preserves_other_files_and_reports_missing(self):
        os.environ['ORDER_SOURCE_MODE'] = 'database'
        self.business_report()
        self.excel(self.other, 999)
        other = self.orders / '其他.xlsx'
        upload = self.state / 'uploads' / self.logical.name
        self.excel(other, 14)
        self.excel(upload, 20)
        self.store.register_upload(upload)
        self.assertIn(self.other.name, ''.join(self.check(0)))
        self.assertIn('缺数据', ''.join(self.check(60)))
        self.assert_sales(upload, 20)
        self.assert_sales(other, 14)
        self.assertNotIn(server.workbook_id(self.other), server.workbook_files())

    def test_db_only_installation_without_shared_folders(self):
        self.orders.rmdir()
        self.orders.parent.rmdir()
        self.business_report()
        self.assertFalse(self.check(0))
        self.assertFalse(self.check(60))
        self.assertFalse(self.report_table()['archived'])
        self.assertFalse(self.orders.parent.exists())

    def test_excel_mode_does_not_probe_database(self):
        os.environ['ORDER_SOURCE_MODE'] = 'excel'
        self.business_report()
        self.excel(self.logical, 11)
        with patch('order_source.database_path', side_effect=AssertionError('unexpected DB access')):
            self.assertFalse(self.check(0))
            self.assertFalse(self.check(60))
        self.assert_sales(self.logical, 11)

    def business_report(self):
        self.source.executescript("""
            CREATE VIEW op2_contract AS SELECT 2 AS major, 0 AS minor;
            CREATE TABLE op2_head (file_name, report_id);
            CREATE TABLE op2_report (file_name, report_id, kind, revision, saved_at,
                                     data_as_of, series_count, period_count, fact_count);
            CREATE VIEW op2_current AS SELECT r.* FROM op2_report r JOIN op2_head USING (report_id,file_name);
            CREATE TABLE op2_series (report_id, series_id, subject_key, scope, name, phase, grain, sort_no);
            CREATE TABLE op2_member (series_id, member_key, name);
            CREATE TABLE op2_period (series_id, period_no, period_key, start_at, end_at, status);
            CREATE TABLE op2_mix_item (series_id, item_no, role, dimension, label, basis);
            CREATE TABLE op2_mix (series_id, period_no, item_no, quantity, share, stores, base_count);
            INSERT INTO op2_series VALUES (1, 22, 'gen:测试 2026款', 'generation', '测试 2026款', 0, 'day', 0);
            INSERT INTO op2_period VALUES (22, 1, '2026-12-01', '2026-12-01 00:00:00', '2026-12-02 00:00:00', 'observed');
            INSERT INTO op2_period VALUES (22, 2, 'total', '2026-01-01 00:00:00', '2026-12-02 00:00:00', 'observed');
            INSERT INTO op2_period VALUES (22, 3, 'last28', '2026-11-04 00:00:00', '2026-12-02 00:00:00', 'observed');
            INSERT INTO op2_mix_item VALUES (22, 1, 'option', '版本', '新款', '有效订单');
            INSERT INTO op2_mix VALUES (22,1,1,0,.282,NULL,10), (22,2,1,19,.95,2,20), (22,3,1,9,.9,2,10);
        """)
        with self.source as db:
            db.execute('INSERT INTO op2_head VALUES (?,1)', (self.logical.name,))
            db.execute("INSERT INTO op2_report VALUES (?,1,'small_mix',?,'2026-12-02 10:00:00.000',"
                       "'2026-12-02 00:00:00',1,3,3)", (self.logical.name, 'a' * 32))

    def report_table(self):
        return next(t for t in server.catalog() if t['sheet_name'].endswith(' · 选配明细'))

    def test_native_business_report_without_intermediate_excel(self):
        self.business_report()
        self.excel(self.logical, 88)
        self.excel(self.archive, 6)
        self.excel(self.other, 17)
        before = self.db.read_bytes()
        self.assertFalse(self.check(0))
        self.assertFalse(self.check(60))
        self.assertEqual(before, self.db.read_bytes())
        self.assertFalse((self.state / '.order-source').exists())
        self.assertNotIn(server.workbook_id(self.archive), server.workbook_files())
        self.assert_sales(self.other, 17)
        table = self.report_table()
        self.assertFalse(table['archived'])
        self.assertEqual(table['row_count'], 1)
        row = server.data(table['id'])['rows'][0]
        self.assertEqual((row['数量'], row['占比'], row['贡献门店数']), (0, .282, None))
        self.assertEqual((row['项目'], row['类型']), ('新款', '选项'))
        self.assertTrue(server.search_catalog('测试 选配明细')['hits'])
        with patch('server.load_workbook', side_effect=AssertionError('unexpected Excel access')):
            sheets = server.workbook_info(self.logical)['sheets']
            self.assertIn(table['sheet_name'] + ' · 近28天', sheets)
            self.assertIn(table['sheet_name'] + ' · 总计', sheets)
            page = server.original_sheet(self.logical, table['sheet_name'], start=2, column=2, page_columns=1)
            self.assertEqual(page['rows'], [['2026-12-01']])
            with self.assertRaisesRegex(ValueError, 'Excel'):
                server.save_recognition(table, 'A1:B2', '测试')
        with patch('order_projection.iter_series', side_effect=AssertionError('unexpected reread')):
            self.assertFalse(self.check(300))

    def test_native_failure_and_revision_change_keep_last_complete_report(self):
        self.business_report()
        self.excel(self.logical, 88)
        self.check(0)
        self.assertFalse(self.check(60))
        old = self.report_table()
        with self.source as db:
            db.execute('UPDATE op2_report SET revision=?,fact_count=4', ('b' * 32,))
            db.execute('UPDATE op2_mix SET quantity=12 WHERE period_no=1')
        self.check(300)
        self.assertIn('不完整', ''.join(self.check(360)))
        self.assertEqual(old, self.report_table())
        self.assertEqual(server.data(old['id'])['rows'][0]['数量'], 0)
        with self.source as db:
            db.execute('UPDATE op2_report SET revision=?,fact_count=3', ('c' * 32,))
        self.check(600)
        with self.source as db:
            db.execute('UPDATE op2_report SET revision=?', ('d' * 32,))
            db.execute("UPDATE op2_series SET name='更名'")
        self.check(660)
        self.assertEqual(old, self.report_table())
        self.assertFalse(self.check(720))
        self.assertEqual(self.report_table()['id'], old['id'])
        self.assertEqual(server.data(old['id'])['rows'][0]['数量'], 12)
        with self.source as db:
            db.execute('UPDATE op2_report SET revision=?', ('e' * 32,))
            db.execute('UPDATE op2_mix SET quantity=333 WHERE period_no=1')
        self.check(900)
        def change_head(*args, **kwargs):
            with self.source as db:
                db.execute('UPDATE op2_report SET revision=?', ('f' * 32,))
            return self.store.__class__._replace_file(self.store, *args, **kwargs)
        with patch.object(self.store, '_replace_file', side_effect=change_head):
            self.assertIn('版本已变化', ''.join(self.check(960)))
        self.assertEqual(server.data(old['id'])['rows'][0]['数量'], 12)

    def test_native_strict_mode_and_excel_layouts_remain_separate(self):
        os.environ['ORDER_SOURCE_MODE'] = 'excel'
        self.excel(self.logical, 19)
        self.check(0)
        self.check(60)
        old = self.table(self.logical)
        server.save_recognition(old, 'A1:C3', '已有识别规则')
        rules = excel_parser.OVERRIDES.read_bytes()
        self.business_report()
        os.environ['ORDER_SOURCE_MODE'] = 'sqlite'
        self.assertIn(self.other.name, ''.join(self.check(300)))
        self.check(360)
        self.assertTrue(self.table(self.logical)['archived'])
        self.assertEqual(server.data(old['id'])['rows'][0]['销量'], 19)
        self.assertFalse(self.report_table()['archived'])
        os.environ['ORDER_SOURCE_MODE'] = 'excel'
        with patch('order_source.open_source', side_effect=AssertionError('unexpected DB access')):
            self.assertFalse(self.check(600))
            self.assertFalse(self.check(660))
        self.assertEqual(self.table(self.logical)['id'], old['id'])
        self.assertEqual(self.table(self.logical)['table_name'], '已有识别规则')
        self.assertTrue(self.report_table()['archived'])
        self.assertEqual(excel_parser.OVERRIDES.read_bytes(), rules)

    def _write_sales_summary_db(self, path, sales_value, *, corrupt=False):
        import hashlib, json, sqlite3
        from contextlib import closing
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        digest = hashlib.sha256()

        def hash_row(row):
            digest.update(json.dumps(row, ensure_ascii=False, allow_nan=False).encode('utf-8'))
            digest.update(b'\n')

        with closing(sqlite3.connect(path)) as db, db:
            db.execute('PRAGMA user_version=2')
            db.execute('CREATE TABLE _forecast_sheets (name TEXT PRIMARY KEY, headers TEXT, types TEXT, rows INTEGER)')
            title = '小订首销平销by天'
            headers = ['日期', '代际名', '交车锁单']
            entry = (title, json.dumps(headers, ensure_ascii=False), None, 2)
            hash_row(entry)
            db.execute(f'CREATE TABLE "{title}" (_excel_row INTEGER PRIMARY KEY, _excel_types TEXT, "日期" TEXT, "代际名" TEXT, "交车锁单" REAL)')
            rec = (2, json.dumps({'0': 'datetime'}), '2026-12-16', '测试车型A', float(sales_value))
            hash_row(rec)
            db.execute(f'INSERT INTO "{title}" VALUES (?, ?, ?, ?, ?)', rec)
            db.execute('INSERT INTO _forecast_sheets VALUES (?, ?, ?, ?)', entry)
            db.execute('CREATE TABLE _forecast_edition (source_sha256 TEXT, signature TEXT, metadata TEXT, metadata_sha256 TEXT, contents_sha256 TEXT)')
            sha = '0' * 64 if corrupt else digest.hexdigest()
            db.execute('INSERT INTO _forecast_edition VALUES (NULL, ?, ?, ?, ?)', ('sig-1', '{}', '', sha))
        return sha

    def test_auto_mode_reads_sales_summary_sqlite_and_tracks_updates(self):
        summary_path = self.orders / '鸿蒙智行销量数据汇总.xlsx'
        summary_db = self.root / 'database' / 'forecast' / 'sales-summary.sqlite3'
        self.business_report()
        self.excel(summary_path, 111)  # stale Excel must be ignored when DB exists
        self._write_sales_summary_db(summary_db, 520)
        os.environ['ORDER_SOURCE_MODE'] = 'auto'
        errors = ''.join(self.check(0))
        self.assertEqual(errors, '')
        errors = ''.join(self.check(60))
        self.assertEqual(errors, '')
        rows = [r for r in server.catalog() if r['file_path'] == str(summary_path)]
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]['archived'])
        self.assertEqual(server.data(rows[0]['id'])['rows'][0]['交车锁单'], 520)
        page = server.original_sheet(str(summary_path))
        self.assertEqual(page['sheets'], ['小订首销平销by天'])
        self.assertEqual(page['rows'][1][2], 520)
        hits = server.search_catalog('测试车型a')
        self.assertTrue(any(h['table']['file_path'] == str(summary_path) for h in hits['hits']))

        # Updating contents_sha256 triggers clean re-import
        self._write_sales_summary_db(summary_db, 680)
        self.check(300)
        self.assertFalse(self.check(360))
        rows = [r for r in server.catalog() if r['file_path'] == str(summary_path)]
        self.assertEqual(server.data(rows[0]['id'])['rows'][0]['交车锁单'], 680)

    def test_corrupt_sales_summary_db_does_not_fallback_to_excel(self):
        summary_path = self.orders / '鸿蒙智行销量数据汇总.xlsx'
        summary_db = self.root / 'database' / 'forecast' / 'sales-summary.sqlite3'
        self.business_report()
        self.excel(summary_path, 111)
        self._write_sales_summary_db(summary_db, 520, corrupt=True)
        os.environ['ORDER_SOURCE_MODE'] = 'auto'
        self.check(0)
        errors = ''.join(self.check(60))
        self.assertIn('校验值不一致', errors)
        self.assertFalse(any(r['file_path'] == str(summary_path) for r in server.catalog()))

    def test_excel_mode_ignores_sales_summary_db(self):
        summary_path = self.orders / '鸿蒙智行销量数据汇总.xlsx'
        summary_db = self.root / 'database' / 'forecast' / 'sales-summary.sqlite3'
        self.excel(summary_path, 111)
        self._write_sales_summary_db(summary_db, 520, corrupt=True)
        os.environ['ORDER_SOURCE_MODE'] = 'excel'
        with patch('order_source.open_summary_source', side_effect=AssertionError('unexpected DB access')):
            self.assertFalse(self.check(0))
            self.assertFalse(self.check(60))
        rows = [r for r in server.catalog() if r['file_path'] == str(summary_path)]
        self.assertEqual(len(rows), 1)
        self.assertEqual(server.data(rows[0]['id'])['rows'][0]['销量'], 111)
