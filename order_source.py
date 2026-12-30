"""Select read-only contract 2.0 reports or explicitly requested Excel inputs."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3

from order_reports import catalog, open_source

ORDER_FILES = tuple(f"鸿蒙智行{name}.xlsx" for name in (
    "小订选配比例分析", "大定选配比例分析", "锁单选配比例分析", "小订退订分析",
    "选配金统计", "首销期订单节奏", "SKU收敛度报告", "订单7级转化报表",
))
SALES_SUMMARY_NAME = "鸿蒙智行销量数据汇总.xlsx"
_NAMES = {name.casefold(): name for name in ORDER_FILES}
_NAMES["鸿蒙智行首销订单节奏.xlsx"] = ORDER_FILES[5]
_NAMES.update({key.removeprefix("鸿蒙智行"): value for key, value in _NAMES.items()})


def open_summary_source(db: Path):
    """Open forecast sales-summary.sqlite3 strictly read-only."""
    uri = Path(db).resolve(strict=True).as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=2)
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        return conn
    except Exception:
        conn.close()
        raise


def read_summary_edition(conn):
    version_row = conn.execute("PRAGMA user_version").fetchone()
    if not version_row or version_row[0] != 2:
        raise ValueError("不支持的销量汇总数据库版本")
    editions = conn.execute("SELECT signature, contents_sha256 FROM _forecast_edition").fetchall()
    if len(editions) != 1:
        raise ValueError("销量汇总数据库版本记录无效")
    signature, contents_sha256 = editions[0]
    if (not isinstance(signature, str) or not signature
            or not isinstance(contents_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", contents_sha256)):
        raise ValueError("销量汇总数据库校验信息无效")
    sheet_count = conn.execute("SELECT COUNT(*) FROM _forecast_sheets").fetchone()[0]
    if not sheet_count or sheet_count <= 0:
        raise ValueError("销量汇总数据库缺少工作表")
    return signature, contents_sha256


@dataclass(frozen=True)
class ForecastSummaryReport:
    """A logical reference to forecast's published sales-summary.sqlite3."""
    database: Path
    name: str
    revision: str

    def check_current(self):
        try:
            with closing(open_summary_source(self.database)) as conn:
                _, contents_sha256 = read_summary_edition(conn)
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
            raise SourceError(f"{self.name} 读取失败，请稍后重试（{type(exc).__name__}）") from exc
        if contents_sha256 != self.revision:
            raise SourceError(f"{self.name} 发布版本已变化，等待下一次检查")


@dataclass(frozen=True)
class OrderReport:
    """A logical workbook reference, never a filename to open with openpyxl."""
    database: Path
    name: str
    revision: str

    def current(self, conn):
        record = (catalog(conn)).get(self.name)
        if not record or record["revision"] != self.revision:
            raise SourceError(f"{self.name} 发布版本已变化，等待下一次检查")
        return record

    def check_current(self):
        with open_source(self.database) as conn:
            self.current(conn)


class SourceError(RuntimeError):
    """No usable snapshot. The caller must not replace published data."""


def mode():
    value = os.getenv("ORDER_SOURCE_MODE", "").strip().lower() or "auto"
    if value == "sqlite":  # Existing installations use this spelling for strict mode.
        return "database"
    if value not in ("database", "auto", "excel"):
        raise SourceError("ORDER_SOURCE_MODE 必须是 database、excel 或 auto（sqlite 等同 database）")
    return value


def database_path(directory):
    base = Path(directory).resolve().parent.parent
    configured = os.getenv("ORDER_PREPROCESS_DB", "").strip()
    if configured:
        return (base / Path(configured).expanduser()).resolve()
    return base / "database" / "order-preprocess" / "order-preprocess.sqlite3"


def forecast_summary_database_path(directory):
    base = Path(directory).resolve().parent.parent
    configured = os.getenv("FORECAST_SUMMARY_DB", "").strip()
    if configured:
        return (base / Path(configured).expanduser()).resolve()
    return base / "database" / "forecast" / "sales-summary.sqlite3"


def is_sales_summary_file(name):
    return Path(name).name.casefold() == SALES_SUMMARY_NAME.casefold()


def is_database_report(obj):
    return isinstance(obj, (OrderReport, ForecastSummaryReport))


def forecast_summary_report(directory):
    if mode() == "excel":
        return None
    db = forecast_summary_database_path(directory)
    try:
        db.stat()
    except FileNotFoundError:
        return None
    try:
        with closing(open_summary_source(db)) as conn:
            _, contents_sha256 = read_summary_edition(conn)
        return ForecastSummaryReport(db, SALES_SUMMARY_NAME, contents_sha256)
    except SourceError:
        raise
    except ValueError as exc:
        raise SourceError(f"销量汇总数据库读取失败：{exc}") from exc
    except (OSError, sqlite3.Error, KeyError, TypeError, OverflowError) as exc:
        raise SourceError(f"销量汇总数据库读取失败，请稍后重试（{type(exc).__name__}）") from exc


def family(name):
    return _NAMES.get(re.sub(r"_[0-9]{4}(?:-[0-9]{4})?(?=\.xlsx$)", "", name.casefold()))


def is_order_file(name):
    return family(name) is not None


def missing_names(paths, required=ORDER_FILES):
    """Archives never satisfy a request for a current workbook."""
    names = (p.name if is_database_report(p) else Path(p).name for p in paths)
    found = {_NAMES.get(name.casefold()) for name in names}
    return [key for key in required if key not in found]


def resolve_files(directory, *, required=(), only=None):
    """Pin current reports. Default auto mode fills absent families from Excel."""
    directory = Path(directory)
    selected = mode()
    families = set(ORDER_FILES if only is None else only)
    files = {}
    try:
        # Auxiliary workbooks are independent of the order report source.
        if selected != "database" or only is None:
            try:
                paths = list(directory.iterdir())
            except FileNotFoundError:
                paths = []
            files = {p.name.casefold(): p for p in paths
                     if not p.name.startswith("~$") and p.suffix.lower() == ".xlsx"
                     and (selected != "database" or (not is_order_file(p.name) and not is_sales_summary_file(p.name)))
                     and p.is_file()}
        if selected != "excel":
            db = database_path(directory)
            try:
                db.stat()
            except FileNotFoundError:
                if selected == "database":
                    raise SourceError("缺数据：未找到订单预处理库 order-preprocess.sqlite3") from None
            else:
                with open_source(db) as conn:
                    current = catalog(conn)
                if selected == "database" and (missing := missing_names(current, required)):
                    raise SourceError("缺数据：" + "、".join(missing))
                # A published report owns its history, including aliases and archived years.
                covered = families.intersection(current)
                files = {k: p for k, p in files.items() if family(k) not in covered}
                for name in covered:
                    row = current[name]
                    files[name.casefold()] = OrderReport(db, name, row["revision"])
            if only is None or SALES_SUMMARY_NAME in families:
                summary = forecast_summary_report(directory)
                if summary is not None:
                    files[SALES_SUMMARY_NAME.casefold()] = summary
        return sorted(files.values(), key=lambda p: p.name)
    except SourceError:
        raise
    except ValueError as exc:
        raise SourceError(f"订单预处理数据读取失败：{exc}") from exc
    except (OSError, sqlite3.Error, KeyError, TypeError, OverflowError) as exc:
        raise SourceError(f"订单预处理数据读取失败，请稍后重试（{type(exc).__name__}）") from exc
