"""Project one published order report into the existing SQL-backed table catalog."""
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path

import pandas as pd
from openpyxl.utils import get_column_letter

from excel_parser import ParsedTable
from order_reports import iter_series, open_source
from order_source import ForecastSummaryReport, open_summary_source, read_summary_edition

# A parser deployment can change the projection even when the report did not change.
PROJECTION_VERSION = sha256(b'\0'.join(
    path.read_bytes().replace(b'\r\n', b'\n')
    for path in (Path(__file__), Path(__file__).with_name('order_reports.py'))
)).hexdigest()

_GRAINS = {'hour': '时', 'day': '日', 'week': '周', 'month': '月', 'all': '全期'}
_TABLES = {
    'mix': '选配明细', 'cancel_day': '日度退订', 'cancel_hour': '分时退订',
    'cancel_version': '版本退订', 'cancel_option': '选配退订',
    'launch': '首销节奏', 'funnel': '订单七级转化', 'sku': 'SKU 收敛度', 'top': '组合排行',
    'fee_volume': '分档订单量', 'fee_rate': '选配比例', 'fee_amount': '版本金额',
    'fee_rank': '选配排名', 'fee_rights': '权益', 'mix_item': '选配项目',
    'sku_item': 'SKU 目录', 'fee_item': '选配金项目', 'fee_band': '金额档位',
    'member': '合并成员', 'period': '周期目录',
}
_COLUMNS = {
    'role': '类型', 'dimension': '维度', 'label': '项目', 'basis': '统计口径',
    'quantity': '数量', 'share': '占比', 'stores': '贡献门店数', 'base_count': '分母数量',
    'cancelled': '总退订数', 'cancelled_cum': '累计退订数', 'small_cancel': '当日小订后退订',
    'small_cancel_cum': '累计小订后退订', 'order_cancel': '当日大定后退订',
    'order_cancel_cum': '累计大定后退订', 'small_share': '小订订单比例',
    'conversion_rate': '小订转大定比例', 'small_cancel_rate': '小订后退订比例',
    'order_cancel_rate': '大定后退订比例', 'cancel_rate': '总退订率', 'small_orders': '小订数',
    'converted': '小订转大定', 'direct': '直接大定', 'orders': '大定',
    'retained': '留存大定', 'locked': '交车锁单', 'delivered': '已交付',
    'small_conversion_rate': '累计小转大率', 'order_conversion_rate': '累计大定转化率',
    'direct_progress': '累计直接大定进度', 'sales_locked': '销售锁单',
    'delivery_locked': '交车锁单', 'shipped': '已发运', 'arrived': '已到店',
    'order_to_lock_days': '大定到交车锁单天数', 'lock_to_delivery_days': '锁单到交付天数',
    'code': 'SKU 编码', 'version': '版本', 'exterior': '外饰', 'interior': '内饰',
    'wheel': '轮毂', 'sales_rank': '销量排名', 'grouping': '组合类型', 'top_n': '前 N 名',
    'cumulative_share': '累计锁单占比', 'credit_fen': '权益金额（分）', 'terms': '权益说明',
    'band_kind': '档位类型', 'category': '选配组', 'rate': '比例', 'position': '排名',
    'mean_option_yuan': '平均选配金额（元）', 'mean_actual_yuan': '平均实际金额（元）',
    'prices_fen_json': '报价（分）', 'name': '成员名称', 'member_key': '成员编码',
}
for _key in ('converted', 'direct', 'orders', 'retained', 'locked', 'delivered'):
    _COLUMNS[_key + '_cum'] = '累计' + _COLUMNS[_key]

_PERIODS = {'total': '总计', 'last28': '近28天'}
_STATUS = {'observed': '已观测', 'unknown': '缺测', 'inactive': '未启用'}
_ITEM_FOR = {'mix': 'mix_item', 'sku': 'sku_item', 'fee_rate': 'fee_item'}
_LABELS = {
    'fee_volume': {'orders': '订单量'},
    'cancel_day': {'cancelled': '当日退订数'},
    'fee_band': {'label': '金额档位'},
}
_ENUMS = {
    'role': {'kpi': '指标', 'option': '选项', 'subtotal': '小计'},
    'band_kind': {'free': '免费', 'range': '金额区间', 'total': '汇总'},
    'basis': {'penetration': '选配渗透率', 'paid': '付费选配占比'},
    'grouping': {'sku': 'SKU', 'exterior_interior_wheel': '外饰 × 内饰 × 轮毂',
                 'exterior_interior': '外饰 × 内饰', 'exterior_wheel': '外饰 × 轮毂',
                 'interior_wheel': '内饰 × 轮毂'},
}


@dataclass
class ReportTable(ParsedTable):
    business_key: str


def _period(row):
    key = row['period_key']
    return {'周期': _PERIODS.get(key, key), '开始时间': row['start_at'],
            '结束时间': row['end_at'], '状态': _STATUS[row['status']]}


def _fields(table, row):
    labels = _LABELS.get(table, {})
    return {labels.get(k, _COLUMNS[k]): (_ENUMS[k].get(value, value) if k in _ENUMS else value)
            for k, value in row.items() if k in _COLUMNS}


def _frames(series):
    periods = {p['period_no']: _period(p) for p in series['period']}
    summaries = {p['period_no']: p['period_key'] for p in series['period'] if p['period_key'] in _PERIODS}
    items = {k: {item['item_no']: _fields(k, item) for item in series.get(k, ())}
             for k in _ITEM_FOR.values()}
    bands = {b['band_no']: _fields('fee_band', b) for b in series.get('fee_band', ())}
    for table in _TABLES:
        rows = series.get(table)
        if not rows:
            continue
        if table == 'period':
            # A missing observation must not turn into a zero-valued fact.
            if any(p['status'] != 'observed' for p in rows):
                yield table, '', pd.DataFrame(list(periods.values()))
            continue
        # Summary facts are separate datasets so a chart cannot sum them with regular periods.
        groups = {}
        for row in rows:
            result = periods[row['period_no']].copy() if 'period_no' in row else {}
            if table in _ITEM_FOR:
                result.update(items[_ITEM_FOR[table]][row['item_no']])
            if 'band_no' in row and table != 'fee_band':
                result.update(bands[row['band_no']])
            result.update(_fields(table, row))
            summary = summaries.get(row.get('period_no'), '')
            groups.setdefault(summary, []).append(result)
        for summary, data in groups.items():
            yield table, summary, pd.DataFrame.from_records(data)


def _quote_sql(name):
    return '"' + str(name).replace('"', '""') + '"'


def _unpack_summary_row(values, tags):
    if not tags:
        return list(values)
    out = list(values)
    mapping = json.loads(tags) if isinstance(tags, str) else tags
    for index, tag in mapping.items():
        i = int(index)
        value = out[i]
        if value is None:
            continue
        if tag in ('datetime', 'date'):
            out[i] = value[:-9] if isinstance(value, str) and value.endswith('T00:00:00') else (
                value.replace('T', ' ') if isinstance(value, str) else str(value)
            )
        elif tag == 'bool':
            out[i] = 'TRUE' if value else 'FALSE'
        elif tag == 'time':
            out[i] = str(value)
        elif tag == 'timedelta':
            out[i] = str(timedelta(seconds=value))
        else:
            raise ValueError(f'销量汇总数据库字段类型无效：{tag}')
    return [None if isinstance(v, float) and not math.isfinite(v) else v for v in out]


def _summary_headers(values):
    used = set()
    result = []
    for idx, value in enumerate(values, 1):
        base = str(value).strip() if value is not None and str(value).strip() else f'字段{idx}'
        name = base
        suffix = 2
        while name.casefold() in used:
            name = f'{base}_{suffix}'
            suffix += 1
        used.add(name.casefold())
        result.append(name)
    return result


def project_forecast_summary(path, source):
    """Project one verified v2 sales-summary.sqlite3 edition into the warehouse."""
    tables = []
    with closing(open_summary_source(source.database)) as conn:
        _, contents_sha256 = read_summary_edition(conn)
        if contents_sha256 != source.revision:
            raise ValueError('销量数据汇总已变更，等待下次刷新')
        existing = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()}
        entries = conn.execute(
            'SELECT name, headers, types, rows FROM _forecast_sheets ORDER BY rowid'
        ).fetchall()
        digest = sha256()

        def include(record):
            digest.update(json.dumps(record, ensure_ascii=False, allow_nan=False).encode('utf-8'))
            digest.update(b'\n')

        staged = []
        for entry in entries:
            name, headers_json, header_types, _ = entry
            if name not in existing:
                raise ValueError(f'销量汇总工作表缺失：{name}')
            include(entry)
            raw_headers = json.loads(headers_json)
            headers = _summary_headers(_unpack_summary_row(raw_headers, header_types))
            rows = []
            for row in conn.execute(f'SELECT * FROM {_quote_sql(name)} ORDER BY _excel_row'):
                include(row)
                rows.append(_unpack_summary_row(row[2:], row[1]))
            staged.append((name, headers, rows))
        if digest.hexdigest() != contents_sha256:
            raise ValueError('销量汇总数据库内容与校验值不一致')

    for name, headers, rows in staged:
        if not rows:
            continue
        width = len(headers)
        normalized = [r[:width] + [None] * max(0, width - len(r)) for r in rows]
        frame = pd.DataFrame(normalized, columns=headers)
        end = get_column_letter(width)
        key = json.dumps(['fs2', str(path), name], ensure_ascii=False)
        tables.append(ReportTable(path, name, name, f'A1:{end}{len(frame) + 1}', frame, 1, key))
    return tables


def project(path, source):
    """Read one revision, release its transaction, then publish the complete projection."""
    if isinstance(source, ForecastSummaryReport):
        return project_forecast_summary(path, source)
    tables = []
    names = set()
    with open_source(source.database) as conn:
        record = source.current(conn)
        for series in iter_series(conn, record):
            phase = series['phase']
            suffix = f" · 第{phase}期" if phase else ''
            grain = series['grain']
            identity = series['subject_key']
            for table, summary, frame in _frames(series):
                key = json.dumps([str(path), identity, phase, grain, table, summary], ensure_ascii=False)
                label = f"{series['name']}{suffix} · {_GRAINS[grain]} · {_TABLES[table]}"
                if summary:
                    label += f' · {_PERIODS[summary]}'
                if label in names:
                    label += f" · {identity}"
                if label in names:
                    raise ValueError('报表主体名称及编码重复')
                names.add(label)
                frame.insert(0, '主体', series['name'])
                end = get_column_letter(len(frame.columns))
                tables.append(ReportTable(path, label, label, f'A1:{end}{len(frame) + 1}', frame, 1, key))
    return tables
