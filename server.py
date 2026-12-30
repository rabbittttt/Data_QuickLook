"""Local data workspace. Run: python server.py (http://127.0.0.1:9473)."""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlparse, urlsplit, parse_qs, parse_qsl, urlencode, unquote
from xml.parsers.expat import ParserCreate
from dataclasses import asdict
from html import escape, unescape
from io import BytesIO
import json
import mimetypes
import os
import hashlib
import re
import argparse
import socket
import sqlite3
import sys
from stat import S_ISREG
import threading
import time
import tempfile
import webbrowser
import pandas as pd
from openpyxl import load_workbook
from openpyxl.utils.cell import coordinate_to_tuple, range_boundaries
from openpyxl.xml.constants import SHEET_MAIN_NS
from warehouse import DatasetNotFound, Warehouse, file_signature, scan_source_files
from source_paths import source_directories, shared_data_root
from runtime_paths import data_dir, planhub_data_root
from order_source import OrderReport, SourceError, database_path, is_database_report, mode
from shared_sync import SharedFileMonitor, is_managed_order_file, is_retired_campaign_workbook, is_shared_order, select_orders


def public_prefix(value):
    parts = value.strip().strip('/').split('/')
    if parts == ['']:
        return '/'
    if any(not re.fullmatch(r'[A-Za-z0-9_-]+', part) for part in parts):
        raise ValueError('DATA_QUICKLOOK_PUBLIC_PREFIX 需要由字母、数字、下划线或连字符组成的路径')
    return '/' + '/'.join(parts) + '/'


def public_origin(value):
    if not value:
        return None
    url = urlsplit(value)
    if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
            or url.path not in ('', '/') or url.query or url.fragment
            or any(char.isspace() for char in value)):
        raise ValueError('DATA_QUICKLOOK_PUBLIC_ORIGIN 需要完整的 HTTP(S) 来源，不包含路径')
    url.port  # Validate an explicitly configured port.
    return f'{url.scheme}://{url.netloc}'

ROOT = Path(__file__).resolve().parent
PUBLIC_PREFIX = public_prefix(os.environ.get('DATA_QUICKLOOK_PUBLIC_PREFIX', '/'))
PUBLIC_ORIGIN = public_origin(os.environ.get('DATA_QUICKLOOK_PUBLIC_ORIGIN', ''))
DATA_DIR = data_dir(ROOT)
STORE = Warehouse(DATA_DIR / 'warehouse.db')
LOCK = threading.RLock()
SYNC_LOCK = threading.Lock()
SHARED_WAKE = threading.Event()
SHARED_INCLUDE_REQUESTED = False
SHARED_PENDING = {}
SHARED_FILES = frozenset()
ORDER_PATHS = {}
STATUS = {'busy': False, 'errors': [], 'last_sync': None}
MAX_IMPORT_BYTES = 256 * 1024 * 1024
SEARCH_SLOTS = threading.BoundedSemaphore(2)
SEARCH_QUERY_LIMIT = 256
SEARCH_RESULT_LIMIT = 60
SEARCH_ROW_LIMIT = 20_000
SEARCH_TABLE_ROW_LIMIT = 2_000
SEARCH_CELL_LIMIT = 250_000
SEARCH_SECONDS = 3
IMPORT_SLOTS = threading.BoundedSemaphore(2)


def config():
    uploads = (DATA_DIR / 'uploads').resolve()
    return {
        'folder': str(uploads),
        'folders': [str(path) for path in dict.fromkeys([uploads, *shared_sources()])],
        'auto': False,
    }


def claim_sync(shared_versions=None, *, include_shared=False):
    global SHARED_INCLUDE_REQUESTED
    with SYNC_LOCK:
        SHARED_PENDING.update(shared_versions or {})
        if include_shared:
            SHARED_INCLUDE_REQUESTED = True
        if STATUS['busy']:
            STATUS['pending'] = True
            return False
        STATUS['busy'] = True
        return True


def scan_shared_now():
    global SHARED_FILES, ORDER_PATHS
    roots = shared_sources()
    if not roots:
        return {}
    candidates, errors = {}, []
    try:
        candidates, errors = select_orders(roots)
    except SourceError as exc:
        with LOCK:
            STATUS['shared_errors'] = [str(exc)]
        return {}
    scan_roots = [root for root in roots if root.exists() or not candidates]
    paths, scan_errors = scan_source_files(scan_roots)
    errors.extend(scan_errors)
    paths = [p for p in paths
             if not is_managed_order_file(p, roots) and not is_retired_campaign_workbook(p, roots)] + list(candidates)
    versions = STORE.file_versions()
    ready = {}
    stable = {}
    for path in paths:
        try:
            signature = file_signature(path, candidates.get(path))
            stable[path] = signature
            if versions.get(str(path)) != signature:
                ready[path] = signature
        except OSError as exc:
            errors.append(f'{path.name}: {exc}')
    with LOCK:
        SHARED_FILES = frozenset(stable)
        ORDER_PATHS = dict(candidates)
        STATUS['shared_errors'] = list(errors)
    return ready


def sync_worker():
    global SHARED_INCLUDE_REQUESTED
    while True:
        try:
            with SYNC_LOCK:
                shared_versions = dict(SHARED_PENDING)
                SHARED_PENDING.clear()
                include_shared = SHARED_INCLUDE_REQUESTED
                SHARED_INCLUDE_REQUESTED = False
            if include_shared:
                shared_versions.update(scan_shared_now())
            files = list(dict.fromkeys([*STORE.uploaded_files(), *shared_versions]))
            result = STORE.sync_files(files, expected_signatures=shared_versions, publish_lock=LOCK,
                                      read_path=workbook_path)
            STATUS.update(asdict(result), last_sync=time.strftime('%Y-%m-%d %H:%M:%S'))
        except Exception as exc:
            STATUS['errors'] = [str(exc)]
        with SYNC_LOCK:
            # A request made during a scan must include files added after it began.
            if STATUS.pop('pending', False):
                continue
            STATUS['busy'] = False
            return


def sync():
    if claim_sync():
        sync_worker()


def request_sync(shared_versions=None, *, include_shared=False):
    if claim_sync(shared_versions, include_shared=include_shared):
        threading.Thread(target=sync_worker, daemon=True).start()


def shared_sources():
    root = shared_data_root(ROOT)
    if root is None and mode() != 'excel':
        # A DB-only installation need not create empty shared Excel folders.
        base = planhub_data_root(ROOT) / 'shared'
        if mode() == 'database' or database_path(base / '订单汇总').exists():
            root = base
    return [root] if root is not None else []


def workbook_path(path):
    """Resolve only the stable selection. Never fall through to a stale Excel during startup."""
    path = Path(path)
    if path.parent.name == '订单汇总' and is_managed_order_file(path, shared_sources()) and mode() != 'excel':
        selected = ORDER_PATHS.get(path)
        if selected is None:
            raise FileNotFoundError(f'{path.name} 尚无稳定版本')
        return selected
    return path


def _wait_shared(stop, delay):
    if not isinstance(stop, threading.Event):
        stop.wait(delay)
        return
    deadline = time.monotonic() + delay
    while not stop.is_set() and not SHARED_WAKE.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        SHARED_WAKE.wait(min(remaining, 0.5))


def watch_shared(stop):
    global SHARED_FILES, ORDER_PATHS
    monitor = SharedFileMonitor(shared_sources, STORE.file_versions, include_orders=True)
    while not stop.is_set():
        try:
            if SHARED_WAKE.is_set():
                SHARED_WAKE.clear()
                monitor.next_scan = 0
            ready, delay = monitor.check()
            with LOCK:
                SHARED_FILES = frozenset(monitor.stable_files)
                ORDER_PATHS = dict(monitor.order_paths)
            STATUS['shared_errors'] = list(monitor.errors)
            if ready:
                request_sync(ready)
        except Exception as exc:
            STATUS['shared_errors'] = [str(exc)]
            delay = 60
        _wait_shared(stop, delay)


class ImportConflict(ValueError):
    def __init__(self, path, changed=False):
        # Bind the confirmation to the current file, not every future file with
        # this name. A concurrent import/edit requires another confirmation.
        stat = path.stat()
        signature = f'{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}'
        self.payload = {
            'error': '同名文件已发生变化，请再次确认覆盖' if changed else '已存在同名文件，请确认是否覆盖',
            'overwrite_required': True, 'name': path.name, 'size': stat.st_size,
            'version': hashlib.sha256(signature.encode()).hexdigest(),
        }
        super().__init__(self.payload['error'])


def import_workbook(stream, name, size, expected_folder='', replace_version=''):
    """Store the original bytes; incomplete uploads never become scanned workbooks."""
    if (not name or len(name) > 240 or name.endswith((' ', '.'))
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or name.startswith(('~$', '.'))
            or re.fullmatch(r'CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]', name.split('.')[0], re.I)):
        raise ValueError('文件名无效，请去掉路径、特殊字符或 Excel 临时文件前缀')
    if Path(name).suffix.lower() not in {'.xlsx', '.xlsm'}:
        raise ValueError('仅支持 .xlsx 和 .xlsm；旧版 .xls 请先另存为 .xlsx')
    if size <= 0:
        raise ValueError('文件为空或缺少文件长度')
    folder = (DATA_DIR / 'uploads').resolve()
    if expected_folder and Path(expected_folder).resolve() != folder:
        raise ValueError('文件统一由系统保存，请刷新页面后重新导入')
    folder.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix='.import-', suffix='.part', delete=False) as output:
            temporary = Path(output.name)
            remaining = size
            while remaining:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError('上传中断，文件未保存，请重新选择后导入')
                output.write(chunk)
                remaining -= len(chunk)
        try:
            with temporary.open('rb') as source:
                book = load_workbook(source, read_only=True, data_only=True)
                try:
                    # Read-only loading is lazy: broken cell XML can otherwise
                    # survive validation and replace a good original workbook.
                    for sheet in book.worksheets:
                        sheet.reset_dimensions()
                        for _ in sheet.iter_rows(values_only=True):
                            pass
                finally:
                    book.close()
        except Exception as exc:
            raise ValueError('无法读取此 Excel，文件可能损坏或已加密，请用 Excel 打开后另存再导入') from exc
        with LOCK:
            destination = folder / name
            if destination.is_symlink() or destination.exists() and not destination.is_file():
                raise ValueError('同名目标不是普通文件，请先在数据源文件夹中检查')
            overwritten = destination.exists()
            if overwritten:
                conflict = ImportConflict(destination, changed=bool(replace_version))
                if replace_version != conflict.payload['version']:
                    raise conflict
                try:
                    # Publish only a complete, validated workbook. Failed replace
                    # leaves the existing file intact (e.g. it is open in Excel).
                    os.replace(temporary, destination)
                except PermissionError as exc:
                    raise ValueError('无法覆盖，文件可能正在被 Excel 使用或目录无写入权限。请关闭文件后重试；原文件已保留') from exc
            else:
                try:
                    # Exclusive publication prevents an unconfirmed overwrite if
                    # a file with this name appeared after the existence check.
                    if os.name == 'nt':
                        temporary.rename(destination)
                    else:
                        os.link(temporary, destination)
                except FileExistsError:
                    raise ImportConflict(destination)
            STORE.register_upload(destination)
        request_sync()
        return {'saved': True, 'name': destination.name, 'overwritten': overwritten}
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def catalog(records=None, *, sources=None, files=None):
    if records is None:
        records = STORE.catalog().to_dict('records')
    if sources is None:
        sources = source_directories(config())
    if files is None:
        files = workbook_stats((row['file_path'] for row in records), sources)
    for row in records:
        row['fields'] = json.loads(row.pop('columns_json'))
        path = Path(row['file_path'])
        source = containing_source(path, sources)
        row['relative_path'] = source_file_label(path, source, sources) if source else str(path)
        row['source_folder'] = str(source) if source else None
        # The two layouts share the logical filename, never their dataset IDs.
        report = bool(row.pop('is_report', False))
        row['archived'] = source is None or path not in files or report != isinstance(files.get(path), str)
        row['issues'] = []
        if any(f['name'].startswith('字段') for f in row['fields']):
            row['issues'].append('存在未命名字段，建议核对表头')
        if any(f['non_null'] < row['row_count']*.5 for f in row['fields']):
            row['issues'].append('部分字段缺失超过一半')
        if row['row_count'] <= 4:
            row['issues'].append('小型数据区域，可能是图表辅助区')
    return records


def data(dataset_id):
    frame = STORE.load(dataset_id)
    # JSON serializer preserves nulls and ISO dates; no NaN reaches the browser.
    return {'columns': list(frame.columns), 'rows': json.loads(frame.to_json(orient='records', date_format='iso', force_ascii=False))}


def search_catalog(text):
    terms = tuple(dict.fromkeys(text.casefold().split()))
    sources = source_directories(config())
    roots = shared_sources()
    status_cache = {}
    versions = None

    def is_active(file_path, is_report):
        nonlocal versions
        key = (file_path, is_report)
        if key in status_cache:
            return status_cache[key]
        path = Path(file_path)
        source = containing_source(path, sources)
        if source is None or is_retired_campaign_workbook(path, roots):
            status_cache[key] = False
            return False
        try:
            physical = workbook_path(path)
            if is_database_report(physical):
                if versions is None:
                    versions = STORE.file_versions()
                active = bool(is_report) and versions.get(str(path), '').startswith(('op2:', 'fs2:'))
            else:
                active = not is_report and S_ISREG(physical.stat().st_mode)
        except OSError:
            active = False
        status_cache[key] = active
        return active

    result = STORE.search(terms, result_limit=SEARCH_RESULT_LIMIT, row_limit=SEARCH_ROW_LIMIT,
                          table_row_limit=SEARCH_TABLE_ROW_LIMIT, cell_limit=SEARCH_CELL_LIMIT,
                          seconds=SEARCH_SECONDS, is_active=is_active)
    if result['hits']:
        records = [hit['table'] for hit in result['hits']]
        files = workbook_stats((row['file_path'] for row in records), sources, include_unindexed=False)
        catalog(records, sources=sources, files=files)
    return result


def containing_source(path, sources):
    return next((source for source in sorted(sources, key=lambda p: len(p.parts), reverse=True)
                 if path.is_relative_to(source)), None)


def source_file_label(path, source, sources):
    relative = str(path.relative_to(source))
    if len(sources) == 1:
        return relative
    label = source.name if sum(p.name.casefold() == source.name.casefold() for p in sources) == 1 else str(source)
    return str(Path(label) / relative)


def workbook_stats(indexed_paths, sources, *, include_unindexed=True):
    # One filesystem check per workbook, even when many tables share it.
    paths = {Path(path) for path in indexed_paths}
    if include_unindexed:
        paths.update(STORE.uploaded_files(), SHARED_FILES)
    roots = shared_sources()
    files = {}
    versions = None
    for path in paths:
        if containing_source(path, sources) is None or is_retired_campaign_workbook(path, roots):
            continue
        try:
            physical = workbook_path(path)
            if is_database_report(physical):
                # Until a complete revision commits, expose only the last successful one.
                if versions is None:
                    versions = STORE.file_versions()
                version = versions.get(str(path), '')
                if version.startswith(('op2:', 'fs2:')):
                    files[path] = version
                continue
            info = physical.stat()
        except OSError:
            continue
        if S_ISREG(info.st_mode):
            files[path] = info
    return files


def workbook_id(path):
    return hashlib.sha256(str(path).encode()).hexdigest()[:24]


def workbook_files():
    sources = source_directories(config())
    return {workbook_id(path): path for path in workbook_stats(STORE.catalog().file_path, sources)}


def workbook_list(*, sources=None, stats=None):
    if sources is None:
        sources = source_directories(config())
    if stats is None:
        stats = workbook_stats(STORE.catalog().file_path, sources)
    files = []
    for path, stat in sorted(stats.items(), key=lambda item: str(item[0])):
        source = containing_source(path, sources)
        files.append(dict(id=workbook_id(path), name=source_file_label(path, source, sources) if source else str(path), path=str(path), source_folder=str(source) if source else None,
                          signature=stat if isinstance(stat, str) else f'{stat.st_mtime_ns}:{stat.st_size}'))
    return files


def workbook_info(path):
    physical = workbook_path(path)
    if is_database_report(physical):
        return STORE.report_sheet(path, names_only=True)
    book = load_workbook(physical, read_only=True, data_only=True)
    try:
        return {'sheets': [sheet.title for sheet in book.worksheets]}
    finally:
        book.close()


def save_recognition(table, range_ref, name):
    from excel_parser import discover_tables, OVERRIDES, recognition_rules_snapshot

    if table['archived']:
        raise ValueError('原文件不可用，无法修正识别区域')
    if name is not None and not isinstance(name, str):
        raise ValueError('表名必须是文本')
    if not isinstance(range_ref, str):
        raise ValueError('区域必须是单元格范围，例如 A2:F80')
    left, top, right, bottom = range_boundaries(range_ref)
    if not all([left, top, right, bottom]) or bottom <= top or right < left:
        raise ValueError('区域需包含一行表头及至少一行数据，例如 A2:F80')

    source = Path(table['file_path'])
    physical = workbook_path(source)
    if is_database_report(physical):
        raise ValueError('订单业务表没有可修正的 Excel 区域')
    signature = file_signature(source, physical)
    snapshot = recognition_rules_snapshot()
    rules = json.loads(snapshot) if snapshot is not None else {}
    key = table['file_path'] + '|' + table['sheet_name'] + '|' + table['range_ref'].split(':')[0]
    rules[key] = {'file': table['file_path'], 'sheet': table['sheet_name'], 'range': range_ref,
                  'name': (name or '').strip() or table['table_name'], 'original': table['range_ref']}
    parsed = discover_tables(source, rules=rules, read_from=physical)
    if not any(area.sheet_name == table['sheet_name'] and area.range_ref == range_ref for area in parsed):
        raise ValueError('原工作表或区域已变更，请同步后重新选择')

    # Stage both versions on the same volume so publishing and recovery use
    # atomic replacements, including when the database commit fails.
    with tempfile.TemporaryDirectory(dir=OVERRIDES.parent, prefix='.recognition-') as temp:
        staged = Path(temp) / 'next.json'
        staged.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding='utf-8')
        previous = Path(temp) / 'previous.json'
        if snapshot is not None:
            previous.write_bytes(snapshot)
        published = False

        def publish():
            nonlocal published
            os.replace(staged, OVERRIDES)
            published = True

        with LOCK:
            if signature != file_signature(source, workbook_path(source)):
                raise ValueError('工作簿在解析期间已变化，请同步后重新选择')
            if snapshot != recognition_rules_snapshot():
                raise ValueError('识别规则在解析期间已变化，请重新提交')
            try:
                STORE._replace_file(source, parsed, signature, before_commit=publish)
            except Exception:
                if published:
                    if snapshot is None:
                        OVERRIDES.unlink()
                    else:
                        os.replace(previous, OVERRIDES)
                raise


def sheet_layout(sheet):
    """Stream only the selected sheet's cell coordinates and merge ranges."""
    row_tag, cell_tag, merge_tag = (f'{SHEET_MAIN_NS} {name}' for name in ('row', 'c', 'mergeCell'))
    max_row = max_col = 1
    row = column = 0
    merges = []

    def start_element(tag, attributes):
        nonlocal row, column, max_row, max_col
        if tag == row_tag:
            row = int(attributes.get('r', row + 1))
            column = 0
        elif tag == cell_tag:
            coordinate = attributes.get('r')
            cell_row, column = coordinate_to_tuple(coordinate) if coordinate else (row, column + 1)
            max_row, max_col = max(max_row, cell_row), max(max_col, column)
        elif tag == merge_tag:
            bounds = range_boundaries(attributes['ref'])
            merges.append(list(bounds))
            max_row, max_col = max(max_row, bounds[3]), max(max_col, bounds[2])

    def reject_doctype(*_):
        raise ValueError('工作表 XML 不支持文档类型声明')

    # The dimension element can be wrong or absent. SAX keeps the layout scan
    # bounded in memory even when the selected sheet has many populated rows.
    parser = ParserCreate(namespace_separator=' ')
    parser.StartElementHandler = start_element
    parser.StartDoctypeDeclHandler = reject_doctype
    with sheet._get_source() as source:
        parser.ParseFile(source)
    return max_row, max_col, merges


def sheet_position(query, key):
    try:
        return max(1, int(query.get(key, ['1'])[0]))
    except ValueError:
        raise ValueError('行号和列号必须为正整数') from None


def original_sheet(path, sheet_name=None, start=1, column=1, *, page_columns=30):
    """Read source cells independently of inferred tables. Never save the workbook."""
    path = Path(path)
    physical = workbook_path(path)
    if is_database_report(physical):
        return STORE.report_sheet(path, sheet_name, start, column, page_columns=page_columns)
    book = load_workbook(physical, read_only=True, data_only=True, keep_links=False)
    try:
        sheets = [sheet.title for sheet in book.worksheets]
        missing_sheet = sheet_name if sheet_name and sheet_name not in sheets else None
        if not sheets:
            raise ValueError('此文件没有可读取的单元格工作表')
        sheet = book[sheet_name] if sheet_name and not missing_sheet else book.worksheets[0]
        if missing_sheet:
            start = column = 1
        max_row, max_col, ranges = sheet_layout(sheet)
        start = min(max(1, start), max_row)
        column = min(max(1, column), max_col)
        bottom, right = min(start+79, max_row), min(column+page_columns-1, max_col)
        order = is_shared_order(path, shared_sources())

        def display(cell):
            value = cell.value
            if order and isinstance(value, (int, float)) and '%' in (cell.number_format or ''):
                # Database copies already store ratios, including values above 150%.
                percent = value * 100 if physical != path or abs(value) <= 1.5 else value
                return f"{percent:.12g}%"
            return value

        rows = [[display(cell) for cell in row] for row in sheet.iter_rows(
            min_row=start, max_row=bottom, min_col=column, max_col=right)]
        while len(rows) < bottom - start + 1:
            rows.append([None] * (right - column + 1))
        merges = [bounds for bounds in ranges if bounds[1] <= bottom and bounds[3] >= start
                  and bounds[0] <= right and bounds[2] >= column]
        return dict(sheets=sheets, sheet=sheet.title, rows=rows, merges=merges,
                    start=start, column=column, max_row=max_row, max_col=max_col,
                    missing_sheet=missing_sheet,
                    warning=f'原工作表“{missing_sheet}”已不存在，已显示“{sheet.title}”。请重新选择当前工作表；旧图表未改动。' if missing_sheet else '')
    finally:
        book.close()


def find_dataset(dataset_id):
    if not isinstance(dataset_id, str) or not dataset_id:
        raise ValueError('数据表编号无效')
    table = next((table for table in catalog() if table['id'] == dataset_id), None)
    if table is None:
        raise DatasetNotFound('数据表已变更，请重新选择')
    return table


def is_local_host(host):
    match = re.fullmatch(r'(?:localhost|127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?', host, re.IGNORECASE)
    return bool(match and (match[1] is None or 1 <= int(match[1]) <= 65535))


# Diagnostics are logged to a shared location. Never trust arbitrary URLs or
# request bodies, including reports from older clients with a session in "page".
DIAGNOSTIC_STYLES = {'style.css', 'studio.css', 'ux.css', 'motion.css', 'import.css'}
DIAGNOSTIC_IMAGES = {'favicon.svg'}
DIAGNOSTIC_ASSETS = DIAGNOSTIC_STYLES | DIAGNOSTIC_IMAGES | {
    'index.html', 'app.js', 'feedback.js', 'sidebar.js', 'import.js', 'chart-logic.js',
    'chart-state.js', 'chart-inputs.js', 'studio.js', 'vendor/echarts.min.js', 'vendor/NOTICE.md',
}
DIAGNOSTIC_ROUTES = {'/', '/healthz', '/vendor/', '/vendor'} | {'/' + name for name in DIAGNOSTIC_ASSETS} | {
    '/api/catalog', '/api/table', '/api/workbooks', '/api/workbook', '/api/sheet', '/api/search',
    '/api/raw', '/api/import', '/api/client-diagnostics', '/api/sync', '/api/recognition',
}


def diagnostic_route(target):
    path = re.split(r'[?#]', target, maxsplit=1)[0]
    if PUBLIC_PREFIX != '/':
        if path == PUBLIC_PREFIX.rstrip('/'):
            return '/'
        if path.startswith(PUBLIC_PREFIX):
            path = '/' + path[len(PUBLIC_PREFIX):]
    return path if path in DIAGNOSTIC_ROUTES else '/[other]'


def diagnostic_host(value):
    # Keep host/port mismatch diagnostics without logging URLs, userinfo or parameters.
    return value if re.fullmatch(r'(?:https?://)?[a-zA-Z0-9._:\[\]-]{1,255}', value or '') else '[invalid]'


def client_diagnostics(payload):
    result = {}
    for field, allowed in (('stylesheets', DIAGNOSTIC_STYLES), ('images', DIAGNOSTIC_IMAGES)):
        names = []
        values = payload.get(field)
        if isinstance(values, list):
            for value in values:
                if not isinstance(value, str):
                    continue
                name = re.split(r'[?#]', value, maxsplit=1)[0].rsplit('/', 1)[-1]
                names.append(name if name in allowed else 'other')
        result[field] = list(dict.fromkeys(names))
    if isinstance(payload.get('embedded'), bool):
        result['embedded'] = payload['embedded']
    return result


class Handler(SimpleHTTPRequestHandler):
    # Windows registry associations feed mimetypes and may mislabel CSS or SVG,
    # which browsers then refuse to apply. Page assets use fixed types.
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        '.html': 'text/html', '.css': 'text/css', '.js': 'text/javascript', '.mjs': 'text/javascript',
        '.svg': 'image/svg+xml', '.png': 'image/png', '.ico': 'image/x-icon', '.jpg': 'image/jpeg',
        '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.gif': 'image/gif',
        '.woff': 'font/woff', '.woff2': 'font/woff2', '.md': 'text/markdown; charset=utf-8',
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / 'web'), **kwargs)

    def log_request(self, code='-', size='-'):
        # The standard handler logs the full request line, including search terms.
        method = self.command if self.command in ('GET', 'POST', 'HEAD') else 'other'
        self.log_message('"%s %s" %s %s', method, diagnostic_route(getattr(self, 'path', '')), code, size)

    def diagnose(self, message, *args):
        # Searchable "[diag]" lines in stderr.log explain static and access failures.
        self.log_message('[diag] ' + message, *args)

    def redirect_path(self, path, query):
        self.send_response(307)
        self.send_header('Location', path + ('?' + query if query else ''))
        self.send_header('Content-Length', '0')
        self.end_headers()

    def parse_request(self):
        if not super().parse_request():
            return False
        hosts = self.headers.get_all('Host', [])
        public_host = urlsplit(PUBLIC_ORIGIN).netloc.casefold() if PUBLIC_ORIGIN else None
        if len(hosts) != 1 or not (is_local_host(hosts[0]) or hosts[0].casefold() == public_host):
            self.diagnose('rejected host %r for %s; allowed loopback or %r',
                          [diagnostic_host(h) for h in hosts[:2]], diagnostic_route(self.path), public_host)
            self.close_connection = True
            self.send_json({'error': '访问地址不匹配'}, 403)
            return False
        # The same handler serves both a prefix-preserving proxy and a proxy
        # which has already removed the public mount point.
        if PUBLIC_PREFIX != '/':
            url = urlsplit(self.path)
            mount = PUBLIC_PREFIX.rstrip('/')
            if url.path == mount:
                # Relative targets keep any outer gateway path, e.g. HIMA's /hima-apps/<key>/.
                self.redirect_path(mount.rsplit('/', 1)[-1] + '/', url.query)
                return False
            if url.path.startswith(PUBLIC_PREFIX):
                self.path = url.path[len(mount):] + ('?' + url.query if url.query else '')
        return True

    def versioned_html(self, path, body):
        root = (ROOT / 'web').resolve()
        versions = {}

        def version_asset(match):
            url = urlparse(unescape(match['url']))
            if url.scheme or url.netloc or not url.path:
                return match[0]
            base = root if url.path.startswith('/') else path.parent
            resource_path = url.path
            if PUBLIC_PREFIX != '/' and resource_path.startswith(PUBLIC_PREFIX):
                resource_path = '/' + resource_path.removeprefix(PUBLIC_PREFIX)
            asset = (base / unquote(resource_path).lstrip('/')).resolve()
            if not asset.is_relative_to(root) or not asset.is_file():
                return match[0]
            if asset not in versions:
                versions[asset] = hashlib.sha256(asset.read_bytes()).hexdigest()[:16]
            query = [(key, value) for key, value in parse_qsl(url.query) if key != 'v']
            query.append(('v', versions[asset]))
            versioned = url._replace(path=resource_path, query=urlencode(query)).geturl()
            return match['prefix'] + escape(versioned, quote=True) + match['quote']

        # Asset and API URLs stay relative to the page. A gateway may mount the
        # public prefix below its own path, so a root-absolute prefix would bypass it.
        html = re.sub(r'(?P<prefix>\b(?:src|href)=(?P<quote>[\"\x27]))(?P<url>[^\"\x27]+)(?P=quote)',
                      version_asset, body.decode('utf-8'))
        return html.encode('utf-8')

    def end_headers(self):
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        super().end_headers()

    def send_head(self):
        path = Path(self.translate_path(self.path))
        if path.is_dir():
            url = urlsplit(self.path)
            if not url.path.endswith('/'):
                self.redirect_path(url.path.rstrip('/').rsplit('/', 1)[-1] + '/', url.query)
                return None
            path = path / 'index.html'
        if not path.is_file():
            self.diagnose('static missing %s', diagnostic_route(self.path))
            return super().send_head()
        try:
            body = path.read_bytes()
            if path.suffix.lower() == '.html':
                body = self.versioned_html(path, body)
        except OSError as exc:
            self.diagnose('static unreadable %s: %s', diagnostic_route(self.path), type(exc).__name__)
            self.send_error(404, 'File not found')
            return None
        # Content validators stay correct after Git pulls even when timestamps match.
        # Deliberately ignore If-Modified-Since; it cannot validate changed bytes.
        etag = '"' + hashlib.sha256(body).hexdigest() + '"'
        candidates = [value.strip().removeprefix('W/')
                      for value in self.headers.get('If-None-Match', '').split(',')]
        unchanged = etag in candidates or '*' in candidates
        content_type = self.guess_type(str(path))
        if content_type == 'text/html':
            content_type += '; charset=utf-8'
        dest = self.headers.get('Sec-Fetch-Dest')
        if dest not in ('document', 'iframe', 'script', 'style', 'image', 'font', 'empty'):
            dest = '-'
        asset = path.relative_to(ROOT / 'web').as_posix()
        self.diagnose('static %s -> %s %d %s %d bytes host=%s dest=%s', diagnostic_route(self.path),
                      asset if asset in DIAGNOSTIC_ASSETS else '[other]',
                      304 if unchanged else 200, content_type, len(body),
                      diagnostic_host(self.headers.get('Host')), dest)
        self.send_response(304 if unchanged else 200)
        self.send_header('Cache-Control', 'no-cache')
        self.send_header('ETag', etag)
        if content_type.startswith('text/html'):
            # Keep portal embedding and the chart library's dynamic styles working.
            self.send_header('Content-Security-Policy', "script-src 'self'; object-src 'none'; base-uri 'self'")
        if not unchanged:
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        return None if unchanged else BytesIO(body)

    def send_json(self, payload, code=200):
        body = json.dumps(payload, ensure_ascii=False, default=str).encode('utf-8')
        try:
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            if getattr(self, 'command', None) != 'HEAD':
                self.wfile.write(body)
            if code >= 400 and getattr(self, 'command', None) == 'POST' and self.close_connection:
                # Finish the response before closing with unread upload bytes. Windows
                # can otherwise reset the socket before the client receives the error.
                self.wfile.flush()
                try:
                    self.connection.shutdown(socket.SHUT_WR)
                    deadline = time.monotonic() + 0.2
                    remaining = 64 * 1024
                    while remaining and (wait := deadline - time.monotonic()) > 0:
                        self.connection.settimeout(wait)
                        chunk = self.rfile.read1(min(remaining, 8192))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                except OSError:
                    pass  # Response sent; the peer closed or the drain deadline elapsed.
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            # The client is gone; do not send another response on this socket.
            self.close_connection = True

    def send_api_error(self, path, exc):
        if isinstance(exc, DatasetNotFound):
            return self.send_json({'error': str(exc)}, 404)
        if isinstance(exc, KeyError) and exc.args in (('id',), ('range',)):
            return self.send_json({'error': f'缺少必要参数：{exc.args[0]}'}, 400)
        if isinstance(exc, ValueError) and not isinstance(exc, (json.JSONDecodeError, UnicodeError)):
            return self.send_json({'error': str(exc)}, 400)
        self.log_error('%s failed (%s)', diagnostic_route(path), type(exc).__name__)
        return self.send_json({'error': '数据服务处理失败，请稍后重试'}, 500)

    def do_GET(self):
        parts = urlparse(self.path)
        query = parse_qs(parts.query)
        started = time.monotonic()
        try:
            if parts.path == '/healthz':
                return self.send_json({'ok': True, 'app': 'quicklook'})
            if parts.path == '/api/catalog':
                status = {**STATUS, 'errors': STATUS['errors'] + STATUS.get('shared_errors', [])}
                settings = config()
                sources = source_directories(settings)
                records = STORE.catalog().to_dict('records')
                stats = workbook_stats((row['file_path'] for row in records), sources)
                return self.send_json({'tables': catalog(records, sources=sources, files=stats),
                                       'files': workbook_list(sources=sources, stats=stats),
                                       'status': status, 'config': settings})
            if parts.path == '/api/table':
                return self.send_json(data(query['id'][0]))
            if parts.path == '/api/workbooks':
                return self.send_json({'files': workbook_list()})
            if parts.path == '/api/workbook':
                path = workbook_files().get(query['id'][0])
                if path is None:
                    raise ValueError('文件已移走，请重新选择数据文件')
                return self.send_json(workbook_info(path))
            if parts.path == '/api/sheet':
                path = workbook_files().get(query['id'][0])
                if path is None:
                    raise ValueError('文件已移走，请重新选择数据文件')
                return self.send_json(original_sheet(path, query.get('sheet', [None])[0],
                                      sheet_position(query, 'start'), sheet_position(query, 'column')))
            if parts.path == '/api/search':
                text = query.get('q', [''])[0].strip()
                if len(text) > SEARCH_QUERY_LIMIT:
                    return self.send_json({'error': f'搜索词最多 {SEARCH_QUERY_LIMIT} 个字符'}, 400)
                if not SEARCH_SLOTS.acquire(blocking=False):
                    return self.send_json({'error': '同时搜索的请求较多，请稍候重试'}, 429)
                try:
                    return self.send_json(search_catalog(text))
                finally:
                    SEARCH_SLOTS.release()
            if parts.path == '/api/raw':
                table = find_dataset(query['id'][0])
                if table['archived']:
                    raise ValueError('原文件不可用，仍可查看已入库数据')
                start = sheet_position(query, 'start')
                page = original_sheet(table['file_path'], table['sheet_name'], start, page_columns=60)
                if page['missing_sheet']:
                    raise ValueError('原工作表已变更，请同步后重新选择')
                return self.send_json({'rows': page['rows'] if start <= page['max_row'] else [],
                                       'start': start, 'max_row': page['max_row'], 'max_col': page['max_col']})
            if parts.path.startswith('/api/'):
                return self.send_json({'error': '接口不存在'}, 404)
            return super().do_GET()
        except Exception as exc:
            self.send_api_error(parts.path, exc)
        finally:
            elapsed = time.monotonic() - started
            if elapsed >= 2:
                self.log_message('%s finished in %.2fs', diagnostic_route(parts.path), elapsed)

    def do_POST(self):
        # Do not derive an allowed origin from an arbitrary proxy Host.
        origin = self.headers.get('Origin')
        host = self.headers.get('Host', '')
        local_origin = 'http://' + host if is_local_host(host) else None
        if origin and origin not in (local_origin, PUBLIC_ORIGIN):
            self.diagnose('rejected origin %r host %r for %s; allowed %r', diagnostic_host(origin),
                          diagnostic_host(host), diagnostic_route(self.path), PUBLIC_ORIGIN)
            return self.send_json({'error': '来源不匹配'}, 403)
        if urlparse(self.path).path == '/api/import':
            slots = IMPORT_SLOTS
            if not slots.acquire(blocking=False):
                self.close_connection = True
                return self.send_json({'error': '导入任务较多，请稍后重试'}, 429)
            try:
                if self.headers.get('Content-Type', '').split(';')[0] != 'application/octet-stream':
                    raise ValueError('需要文件二进制请求')
                if self.headers.get('Transfer-Encoding'):
                    raise ValueError('需要明确的文件长度')
                size = int(self.headers.get('Content-Length', 0))
                if size > MAX_IMPORT_BYTES:
                    return self.send_json({'error': '单个文件不能超过 256 MB'}, 413)
                query = parse_qs(urlparse(self.path).query)
                self.connection.settimeout(120)
                return self.send_json(import_workbook(self.rfile, query.get('filename', [''])[0], size,
                                                      query.get('folder', [''])[0],
                                                      query.get('replace_version', [''])[0]), 201)
            except ImportConflict as exc:
                return self.send_json(exc.payload, 409)
            except (TimeoutError, ConnectionError):
                return self.send_json({'error': '上传中断或超时，请检查连接后重新导入'}, 400)
            except Exception as exc:
                return self.send_api_error('/api/import', exc)
            finally:
                slots.release()
        if 'application/json' not in self.headers.get('Content-Type', ''):
            return self.send_json({'error': '需要 JSON 请求'}, 400)
        try:
            size = int(self.headers.get('Content-Length', 0))
            if size < 0:
                raise ValueError('请求长度无效')
            if size > 65536:
                return self.send_json({'error': '请求内容不能超过 64 KiB'}, 413)
            try:
                payload = json.loads(self.rfile.read(size) or b'{}')
            except (json.JSONDecodeError, UnicodeDecodeError):
                return self.send_json({'error': '请求内容不是有效的 JSON'}, 400)
            if not isinstance(payload, dict):
                raise ValueError('请求内容必须是 JSON 对象')
            if self.path == '/api/client-diagnostics':
                self.diagnose('client %s', json.dumps(client_diagnostics(payload)))
                return self.send_json({'logged': True})
            if self.path == '/api/sync':
                request_sync(include_shared=True)
                SHARED_WAKE.set()
                return self.send_json({'started': True})
            if self.path == '/api/recognition':
                table = find_dataset(payload['id'])
                save_recognition(table, payload['range'], payload.get('name'))
                return self.send_json({'saved': True})
            self.send_json({'error': '接口不存在'}, 404)
        except Exception as exc:
            self.send_api_error(self.path, exc)


def startup_diagnostics():
    """Describe settings that differ between machines, for stderr.log."""
    web = ROOT / 'web'
    lines = [f'[diag] python {sys.version.split()[0]} venv={sys.prefix != sys.base_prefix}',
             f'[diag] web={web.is_dir()} data={DATA_DIR.is_dir()} '
             f'prefixed={PUBLIC_PREFIX != "/"} origin={PUBLIC_ORIGIN or "-"}']
    missing = [name for name in ('index.html', 'style.css', 'app.js', 'favicon.svg', 'vendor/echarts.min.js')
               if not (web / name).is_file()]
    if missing:
        lines.append('[diag] missing web files: ' + ', '.join(missing))
    # SimpleHTTPRequestHandler would otherwise use these system associations.
    for extension in ('.html', '.css', '.js', '.svg'):
        system = mimetypes.guess_type('asset' + extension)[0]
        if system != Handler.extensions_map[extension]:
            lines.append(f'[diag] system file type for {extension} is {system!r}; serving {Handler.extensions_map[extension]}')
    return lines


DEFAULT_PORT = 9473
APP_TITLE = '数据速查'


class WorkbenchHTTPServer(ThreadingHTTPServer):
    request_queue_size = 32

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            # Windows must not let a second launcher share the same listening port.
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def open_workbench(url):
    try:
        if webbrowser.open(url, new=2):
            return
    except webbrowser.Error:
        pass
    print(f'未能自动打开浏览器，请手动访问 {url}', flush=True)


def workbench_running(port=DEFAULT_PORT):
    connection = HTTPConnection('127.0.0.1', port, timeout=2)
    try:
        connection.request('GET', PUBLIC_PREFIX)
        response = connection.getresponse()
        page = response.read(16384)
        titles = (APP_TITLE, '数据速查 · Data QuickLook', 'Excel 数据查询与图表分析', '数见 · 经营数据工作台')
        return response.status == 200 and any(f'<title>{title}</title>'.encode('utf-8') in page for title in titles)
    except (OSError, HTTPException):
        return False
    finally:
        connection.close()


def run_server(open_browser=False, port=DEFAULT_PORT):
    url = f'http://127.0.0.1:{port}{PUBLIC_PREFIX}'
    try:
        httpd = WorkbenchHTTPServer(('127.0.0.1', port), Handler)
    except OSError:
        if open_browser and workbench_running(port):
            print('数据速查已经运行，正在打开现有页面。', flush=True)
            open_workbench(url)
            return
        raise
    with httpd:
        try:
            STORE.enable_concurrent_reads()
        except sqlite3.Error as exc:
            print(f'数据库并发读取模式未启用：{exc}', file=sys.stderr)
        try:
            STORE.purge_hidden_temp_files()
        except sqlite3.Error as exc:
            print(f'清理历史临时索引失败：{exc}', file=sys.stderr)
        stop = threading.Event()
        SHARED_WAKE.clear()
        threading.Thread(target=watch_shared, args=(stop,), daemon=True).start()
        request_sync()  # Recheck persisted uploads with this parser version on every startup.
        print('\n'.join(startup_diagnostics()), file=sys.stderr, flush=True)
        print(f'{APP_TITLE}: {url}', flush=True)
        if open_browser:
            # The listening socket is ready before the browser can request the page.
            threading.Thread(target=open_workbench, args=(url,), daemon=True).start()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            SHARED_WAKE.set()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=APP_TITLE)
    parser.add_argument('--open-browser', action='store_true', help='服务启动后自动打开浏览器')
    parser.add_argument('--port', type=int, default=DEFAULT_PORT, help='本地监听端口，默认 %(default)s')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('--port 必须在 1–65535 之间')
    run_server(open_browser=args.open_browser, port=args.port)
