"""Observe shared workbooks before publishing stable versions to the warehouse."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import time

from order_source import (
    ForecastSummaryReport, OrderReport, SourceError,
    is_database_report, is_order_file, is_sales_summary_file, missing_names, mode, resolve_files,
)
from warehouse import file_signature, scan_source_files


SCAN_INTERVAL = 5 * 60
STABLE_INTERVAL = 60
RETIRED_CAMPAIGN_WORKBOOK = '小订及首销数据整理.xlsx'


def is_shared_order(path, roots):
    return path.parent.name == '订单汇总' and path.parent.parent in roots and is_order_file(path.name)


def is_shared_summary(path, roots):
    return path.parent.name == '订单汇总' and path.parent.parent in roots and is_sales_summary_file(path.name)


def is_managed_order_file(path, roots):
    return is_shared_order(path, roots) or is_shared_summary(path, roots)


def _campaign_db_published(shared_root: Path) -> bool:
    configured = os.environ.get('VEHICLE_CONFIG_CAMPAIGN_DB', '').strip()
    candidates = [Path(configured)] if configured else [
        shared_root.parent / 'database' / 'vehicle-config' / 'campaigns' / 'campaigns.sqlite3'
    ]
    for db_path in candidates:
        try:
            if not db_path.is_file():
                continue
            with closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)) as con:
                row = con.execute('SELECT published_revision FROM draft WHERE id=1').fetchone()
                if row and int(row[0] or 0) > 0:
                    return True
        except (sqlite3.Error, OSError, ValueError, TypeError):
            continue
    return False


def is_retired_campaign_workbook(path, roots):
    path = Path(path)
    if path.name != RETIRED_CAMPAIGN_WORKBOOK or path.parent.name != '订单汇总':
        return False
    shared_root = path.parent.parent
    if shared_root not in roots:
        return False
    return _campaign_db_published(shared_root)


def select_orders(roots):
    """Map virtual shared filenames to versioned snapshots or their original Excel files."""
    orders, errors = {}, []
    for root in roots:
        directory = root / '订单汇总'
        if not directory.resolve().is_relative_to(root):
            raise SourceError('订单汇总目录超出共享根')
        selected = resolve_files(directory)
        if mode() == 'database':
            missing = missing_names(selected)
            if missing:
                errors.append('缺数据：' + '、'.join(missing))
        for path in selected:
            if not is_order_file(path.name) and not is_sales_summary_file(path.name):
                continue
            logical = directory / path.name
            if not is_database_report(path) and not (
                    path.resolve().is_relative_to(root)):
                raise SourceError(f'{path.name} 超出来源目录')
            orders[logical] = path
    return orders, errors


class SharedFileMonitor:
    def __init__(self, roots, versions, clock=time.monotonic, *, include_orders=False):
        self.roots = roots
        self.versions = versions
        self.clock = clock
        self.next_scan = 0
        self.pending = {}
        self.stable_files = {}
        self.errors = []
        self.include_orders = include_orders
        self.order_paths = {}
        self.candidates = {}

    def check(self):
        now = self.clock()
        full_scan = now >= self.next_scan
        roots = self.roots()
        # During the 60 s observation window the DB can be overwritten in
        # place. Recheck published revisions before importing.
        if self.include_orders and (full_scan or any(
                path in self.candidates and now - observed >= STABLE_INTERVAL
                for path, (_, observed) in self.pending.items())):
            try:
                self.candidates, errors = select_orders(roots)
            except SourceError as exc:
                self.errors = [str(exc)]
                self.pending.clear()
                self.next_scan = now + SCAN_INTERVAL
                return {}, SCAN_INTERVAL
            if full_scan:
                self.errors = errors
                self.order_paths = {p: f for p, f in self.order_paths.items() if p in self.candidates}
            else:
                self.pending = {p: v for p, v in self.pending.items()
                                if not is_managed_order_file(p, roots) or p in self.candidates}
        if full_scan:
            self.next_scan = now + SCAN_INTERVAL
            scan_roots = [root for root in roots if root.exists() or not self.candidates]
            paths, errors = scan_source_files(scan_roots)
            if self.include_orders:
                self.errors.extend(errors)
                paths = [p for p in paths
                         if not is_managed_order_file(p, roots) and not is_retired_campaign_workbook(p, roots)] + list(self.candidates)
            else:
                self.errors = errors
                paths = [p for p in paths if not is_retired_campaign_workbook(p, roots)]
            versions = self.versions()
            # An inaccessible or removed source must not be treated as stable.
            visible = set(paths)
            self.pending = {path: state for path, state in self.pending.items() if path in visible}
            self.stable_files = {path: signature for path, signature in self.stable_files.items() if path in visible}
            for path in paths:
                try:
                    signature = file_signature(path, self.candidates.get(path))
                    if self.stable_files.get(path) != signature:
                        self.stable_files.pop(path, None)
                    if versions.get(str(path)) == signature:
                        self.pending.pop(path, None)
                        if path in self.candidates:
                            self.order_paths[path] = self.candidates[path]
                    elif path not in self.pending or self.pending[path][0] != signature:
                        self.pending[path] = (signature, self.clock())
                except OSError as exc:
                    self.errors.append(f'{path.name}: {exc}')
                    self.pending.pop(path, None)
                    self.stable_files.pop(path, None)

        ready = {}
        for path, (signature, observed_at) in list(self.pending.items()):
            if self.clock() - observed_at < STABLE_INTERVAL:
                continue
            try:
                current = file_signature(path, self.candidates.get(path))
                if current == signature:
                    ready[path] = signature
                    if path in self.candidates:
                        self.order_paths[path] = self.candidates[path]
                    self.stable_files[path] = signature
                    del self.pending[path]
                else:
                    self.stable_files.pop(path, None)
                    self.pending[path] = (current, self.clock())
            except OSError as exc:
                self.errors.append(f'{path.name}: {exc}')
                del self.pending[path]
                self.stable_files.pop(path, None)
        deadline = min([self.next_scan, *[observed + STABLE_INTERVAL for _, observed in self.pending.values()]])
        return ready, max(0.05, deadline - self.clock())
