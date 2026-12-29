"""Build and verify A-share reference tables: calendar, benchmarks, universe, and suspensions."""
from __future__ import annotations

import csv
from datetime import date, timedelta
import gzip
from hashlib import sha256
from http.client import HTTPException
from io import StringIO
import json
from math import isfinite
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import zipfile
import zlib

from .. import HTTP_USER_AGENT
from ..core.file_io import write_bytes
from . import bulk, hithink, hithink_funds
from .commit import writer
from .history import History
from .series import daily_window_start
from .stocks import is_stock
from .trading_days import calendar_flags, iso_day, suspensions as load_suspensions

BENCH_FILE = Path("market/ashares/benchmarks.csv")
BENCH_FORMAT = "assayer-cn-benchmarks-v1"
MAX_BENCH_BYTES = 5_000_000
DEFAULT_BENCHMARKS: tuple[tuple[str, str], ...] = (
    ("000300.SH", "1.000300"),  # 沪深300（Assayer 默认市场基准）
    ("000001.SH", "1.000001"),  # 上证指数
    ("399001.SZ", "0.399001"),  # 深证成指
    ("000905.SH", "1.000905"),  # 中证500
    ("399006.SZ", "0.399006"),  # 创业板指
)
_EASTMONEY_KLINE = (
    "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    "?secid={secid}&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56"
    "&klt=101&fqt=0&beg={beg}&end={end}"
)


def _xshg_sessions(start: str, end: str) -> tuple[str, set[str]]:
    try:
        import exchange_calendars
    except ImportError as exc:
        raise ValueError("缺少 exchange-calendars 依赖，无法生成 A 股交易日历。") from exc
    cal = exchange_calendars.get_calendar("XSHG")
    max_day = cal.last_session.date().isoformat()
    effective_end = min(end, max_day)
    return effective_end, {s.date().isoformat() for s in cal.sessions_in_range(start, effective_end)}


def _pack_observed_days(root: Path, pack: dict) -> set[str]:
    feeds = pack["feeds"]
    top = sorted(feeds, key=lambda c: -feeds[c]["count"])[:20]
    days: set[str] = set()
    with zipfile.ZipFile(root / bulk.PACK) as zf:
        for code in top:
            for stamp in bulk.packed_rows(zf, code, feeds[code])[:, 0].tolist():
                s = str(int(stamp))
                days.add(f"{s[:4]}-{s[4:6]}-{s[6:8]}")
    return days


def _fetch_eastmoney_index(secid: str, start: str, end: str, *, retries: int = 4) -> dict[str, tuple[float, float]]:
    url = _EASTMONEY_KLINE.format(secid=secid, beg=start.replace("-", ""), end=end.replace("-", ""))
    headers = {
        "User-Agent": HTTP_USER_AGENT,
        "Referer": "https://quote.eastmoney.com/",
        "Connection": "close",
    }
    doc = None
    last_exc: Exception | None = None
    for attempt in range(retries):
        if attempt:
            time.sleep(1.5 * attempt)
        try:
            with urlopen(Request(url, headers=headers), timeout=25) as resp:
                doc = json.loads(resp.read(8_000_000))
            break
        except (HTTPError, URLError, HTTPException, OSError, ValueError) as exc:
            last_exc = exc
    if doc is None:
        raise ValueError(f"无法获取指数历史行情（{secid}）：{last_exc}") from None
    klines = (doc.get("data") or {}).get("klines") or []
    out: dict[str, tuple[float, float]] = {}
    for row in klines:
        parts = row.split(",")
        if len(parts) < 3:
            continue
        day = parts[0]
        o, c = float(parts[1]), float(parts[2])
        if isfinite(o) and isfinite(c) and o > 0 and c > 0:
            out[day] = (o, c)
    return out


def _tencent_code(secid: str) -> str:
    market, _, code = secid.partition(".")
    return ("sh" if market == "1" else "sz") + code


def _fetch_tencent_index(secid: str, start: str, end: str) -> dict[str, tuple[float, float]]:
    """Tencent ifzq daily bars, paged in 2-year chunks (640-bar cap per call)."""
    code = _tencent_code(secid)
    out: dict[str, tuple[float, float]] = {}
    cur = date.fromisoformat(start)
    stop = date.fromisoformat(end)
    while cur <= stop:
        chunk_end = min(stop, cur + timedelta(days=729))
        url = (
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
            f"?param={code},day,{cur.isoformat()},{chunk_end.isoformat()},640,qfq"
        )
        last_exc: Exception | None = None
        rows = None
        for attempt in range(3):
            if attempt:
                time.sleep(1.5 * attempt)
            try:
                with urlopen(Request(url, headers={"User-Agent": HTTP_USER_AGENT}), timeout=25) as resp:
                    doc = json.loads(resp.read(8_000_000))
                node = (doc.get("data") or {}).get(code) or {}
                rows = node.get("qfqday") or node.get("day") or []
                break
            except (HTTPError, URLError, HTTPException, OSError, ValueError) as exc:
                last_exc = exc
        if rows is None:
            raise ValueError(f"无法获取指数历史行情（{secid}，腾讯源）：{last_exc}") from None
        for row in rows:
            if len(row) < 3:
                continue
            day = str(row[0])
            o, c = float(row[1]), float(row[2])
            if isfinite(o) and isfinite(c) and o > 0 and c > 0 and start <= day <= end:
                out[day] = (o, c)
        cur = chunk_end + timedelta(days=1)
    if not out:
        raise ValueError(f"无法获取指数历史行情（{secid}，腾讯源返回为空）")
    return out


def _fetch_sina_index(secid: str, start: str, end: str) -> dict[str, tuple[float, float]]:
    code = _tencent_code(secid)
    url = (
        "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
        f"CN_MarketData.getKLineData?symbol={code}&scale=240&ma=no&datalen=3000"
    )
    last_exc: Exception | None = None
    rows = None
    for attempt in range(3):
        if attempt:
            time.sleep(1.5 * attempt)
        try:
            with urlopen(Request(url, headers={"User-Agent": HTTP_USER_AGENT}), timeout=25) as resp:
                rows = json.loads(resp.read(8_000_000))
            break
        except (HTTPError, URLError, HTTPException, OSError, ValueError) as exc:
            last_exc = exc
    if not rows:
        raise ValueError(f"无法获取指数历史行情（{secid}，新浪源）：{last_exc}") from None
    out: dict[str, tuple[float, float]] = {}
    for row in rows:
        day = str(row.get("day") or "")
        o, c = float(row["open"]), float(row["close"])
        if isfinite(o) and isfinite(c) and o > 0 and c > 0 and start <= day <= end:
            out[day] = (o, c)
    if not out:
        raise ValueError(f"无法获取指数历史行情（{secid}，新浪源返回为空）")
    return out


def _fetch_public_index(secid: str, start: str, end: str) -> dict[str, tuple[float, float]]:
    """Eastmoney first; Tencent/Sina fallback (Eastmoney drops some runner IPs)."""
    errors = []
    for fetch in (
        lambda a, b, c: _fetch_eastmoney_index(a, b, c, retries=2),
        _fetch_tencent_index,
        _fetch_sina_index,
    ):
        try:
            return fetch(secid, start, end)
        except ValueError as exc:
            errors.append(str(exc))
    raise ValueError("；".join(errors))


def _fetch_hithink_index(key: str, code: str, latest: str) -> dict[str, tuple[float, float]]:
    end_d = date.fromisoformat(latest)
    try:
        start_d = end_d.replace(year=end_d.year - 5) + timedelta(days=2)
    except ValueError:
        start_d = date(end_d.year - 5, 3, 2)
    res = hithink_funds.index_history(key, code, start=start_d.isoformat(), end=latest)
    out: dict[str, tuple[float, float]] = {}
    for bar in res["bars"]:
        o, c = bar.get("open"), bar.get("close")
        if o is not None and c is not None and isfinite(o) and isfinite(c) and o > 0 and c > 0:
            out[bar["date"]] = (float(o), float(c))
    return out


def _fetch_hithink_list_dates(key: str) -> dict[str, str]:
    out: dict[str, str] = {}
    offset = 0
    while True:
        batch = hithink.list_tickers(key, asset_type="a-share", limit=500, offset=offset)
        if not batch:
            break
        for row in batch:
            tc = row.get("thscode") or ""
            ld = row.get("list_date") or ""
            if "." not in tc or len(ld) != 10:
                continue
            num, ex = tc.split(".", 1)
            code = ex.lower() + num
            if is_stock(code):
                out[code] = ld
        if len(batch) < 500:
            break
        offset += 500
    return out


def _csv_bytes(header: list[str], rows) -> bytes:
    buf = StringIO()
    out = csv.writer(buf, lineterminator="\n")
    out.writerow(header)
    for row in rows:
        out.writerow(row)
    return buf.getvalue().encode("utf-8")


def parse_benchmarks_csv(raw_csv: bytes) -> tuple[dict[str, dict[str, tuple[float, float]]], dict]:
    """Parse and strictly validate canonical benchmarks.csv bytes."""
    if not raw_csv or len(raw_csv) > MAX_BENCH_BYTES * 4:
        raise ValueError("指数基准表大小异常。")
    try:
        text = raw_csv.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("指数基准表编码无效。") from exc
    reader = csv.reader(StringIO(text))
    header = next(reader, None)
    if header != ["date", "code", "open", "close"]:
        raise ValueError("指数基准表表头无效。")
    by_code: dict[str, dict[str, tuple[float, float]]] = {}
    rows = 0
    first = ""
    last = ""
    for line in reader:
        if not line:
            continue
        if len(line) != 4:
            raise ValueError("指数基准表字段数无效。")
        day, code, op_s, cl_s = line
        day = iso_day(day)
        if not code or len(code) > 60 or not code.isprintable():
            raise ValueError("指数基准表代码无效。")
        try:
            op, cl = float(op_s), float(cl_s)
        except ValueError as exc:
            raise ValueError("指数基准表点位数值无效。") from exc
        if not (isfinite(op) and isfinite(cl) and op > 0 and cl > 0):
            raise ValueError("指数基准表包含非正或无效点位。")
        bucket = by_code.setdefault(code, {})
        if day in bucket:
            raise ValueError(f"指数基准表存在重复日期 {code} {day}。")
        bucket[day] = (op, cl)
        rows += 1
        first = day if not first else min(first, day)
        last = max(last, day)
    if not rows or "000300.SH" not in by_code:
        raise ValueError("指数基准表为空或缺少沪深300（000300.SH）。")
    return by_code, {
        "format": BENCH_FORMAT,
        "indices": sorted(by_code),
        "rows": rows,
        "start": first,
        "end": last,
        "csv_sha256": sha256(raw_csv).hexdigest(),
    }


def decode_benchmarks_archive(blob: bytes) -> tuple[bytes, dict]:
    """Decompress and validate a published ashare-benchmarks-*.csv.gz archive."""
    if not blob or len(blob) > MAX_BENCH_BYTES:
        raise ValueError("指数基准归档大小异常。")
    try:
        raw_csv = gzip.decompress(blob)
    except (OSError, EOFError, zlib.error) as exc:
        raise ValueError("指数基准归档已损坏。") from exc
    _, meta = parse_benchmarks_csv(raw_csv)
    return raw_csv, dict(meta, size=len(blob), sha256=sha256(blob).hexdigest())


def build_benchmarks_archive(
    latest: str,
    dest: Path,
    *,
    key: str = "",
    start: str = "",
    previous: Path | None = None,
    progress=bulk.silent,
) -> dict:
    """Build deterministic gzipped 10-year 5-index benchmarks archive for daily feed publishing.

    Merges previous archive (if provided) + Eastmoney 10y (when needed/reachable) + HiThink 5y
    authoritative bars, cross-verifying overlaps and guaranteeing 100% XSHG session coverage.
    """
    latest = iso_day(latest)
    window_start = iso_day(start) if start else daily_window_start(latest)
    _, open_days = _xshg_sessions(window_start, latest)
    expected_days = sorted(d for d in open_days if window_start <= d <= latest)
    if not expected_days:
        raise ValueError("指数基准日期区间内无有效 A 股开市日。")
    expected_set = set(expected_days)

    prev_map: dict[str, dict[str, tuple[float, float]]] = {}
    if previous is not None and Path(previous).is_file():
        raw_prev = Path(previous).read_bytes()
        csv_prev = gzip.decompress(raw_prev) if Path(previous).suffix == ".gz" else raw_prev
        prev_map, _ = parse_benchmarks_csv(csv_prev)

    bench_rows: list[tuple[str, str, str, str]] = []
    for i, (idx_code, secid) in enumerate(DEFAULT_BENCHMARKS, 1):
        progress(f"同步并核验基准指数 ({idx_code})", i, len(DEFAULT_BENCHMARKS))
        base = {d: v for d, v in prev_map.get(idx_code, {}).items() if d in expected_set}
        ths: dict[str, tuple[float, float]] = {}
        if key:
            try:
                ths = _fetch_hithink_index(key, idx_code, latest)
            except hithink.ServiceError:
                ths = {}
        merged = {**base, **{d: v for d, v in ths.items() if d in expected_set}}
        # Query Eastmoney when 10-year history has uncovered days (e.g., initial publish) or no key.
        need_em = bool(expected_set - set(merged)) or not ths
        em: dict[str, tuple[float, float]] = {}
        if need_em:
            if i > 1:
                time.sleep(0.8)
            try:
                em = _fetch_public_index(secid, window_start, latest)
            except ValueError:
                if expected_set - set(merged):
                    raise
        if em and ths:
            overlap = sorted(set(em) & set(ths) & expected_set)
            if overlap:
                max_diff = max(
                    max(abs(em[d][0] - ths[d][0]), abs(em[d][1] - ths[d][1])) for d in overlap
                )
                if max_diff > 0.05:
                    raise ValueError(f"{idx_code} 历史交叉核验超差（max_diff={max_diff:.4f}）")
        merged = {**base, **{d: v for d, v in em.items() if d in expected_set}, **{d: v for d, v in ths.items() if d in expected_set}}
        missing = sorted(expected_set - set(merged))
        if missing:
            raise ValueError(f"{idx_code} 缺少 {len(missing)} 个交易日点位（首缺 {missing[0]}）")
        for day in expected_days:
            o, c = merged[day]
            bench_rows.append((day, idx_code, f"{o:.4f}", f"{c:.4f}"))

    bench_rows.sort(key=lambda r: (r[0], r[1]))
    raw_csv = _csv_bytes(["date", "code", "open", "close"], bench_rows)
    blob = gzip.compress(raw_csv, compresslevel=6, mtime=0)
    _, meta = decode_benchmarks_archive(blob)
    write_bytes(Path(dest), blob)
    return dict(meta, price_date=latest)


@writer("ashares")
def sync_references(root: Path, *, include_benchmarks: bool = True, include_universe: bool = True,
                    end_year: int | None = None, progress=bulk.silent) -> dict:
    """Build and verify calendar.csv, benchmarks.csv, universe.csv, and suspensions.csv."""
    root = Path(root)
    stocks, pack = bulk.installed(root)
    if not pack:
        raise ValueError("本地尚未安装 A 股全市场日线包，请先同步全市场日线。")
    folder = root / "market" / "ashares"
    first, latest = pack["first"], pack["latest"]
    cal_end = date(end_year or (date.fromisoformat(latest).year + 1), 12, 31).isoformat()

    # 1. calendar.csv (authoritative XSHG calendar cross-checked against ashares.qlpack)
    progress("核对并生成 A 股交易日历 (calendar.csv)", 0, 4)
    cal_end, open_days = _xshg_sessions(first, cal_end)
    observed = _pack_observed_days(root, pack)
    pack_open = {d for d in open_days if first <= d <= latest}
    if observed != pack_open:
        diff = sorted(observed ^ pack_open)[:5]
        raise ValueError(f"XSHG 交易日历与本地日线包存在差异：{diff}")
    cal_rows = []
    cur = date.fromisoformat(first)
    stop_d = date.fromisoformat(cal_end)
    while cur <= stop_d:
        iso = cur.isoformat()
        cal_rows.append((iso, "1" if iso in open_days else "0"))
        cur += timedelta(days=1)
    write_bytes(folder / "calendar.csv", _csv_bytes(["date", "is_open"], cal_rows))
    summary = {
        "calendar": {"start": first, "end": cal_end, "days": len(cal_rows), "open_days": len(open_days)},
    }

    key, _, _ = hithink.credentials()

    # 2. benchmarks.csv (HiThink 5y authoritative + Eastmoney 10y cross-verified on overlap)
    if include_benchmarks:
        progress("同步并交叉核验市场基准指数 (benchmarks.csv)", 1, 4)
        bench_rows = []
        counts = {}
        for idx_code, secid in DEFAULT_BENCHMARKS:
            em = _fetch_public_index(secid, first, latest)
            ths = {}
            if key:
                try:
                    ths = _fetch_hithink_index(key, idx_code, latest)
                except hithink.ServiceError:
                    ths = {}
            overlap = sorted(set(em) & set(ths))
            if overlap:
                max_diff = max(
                    max(abs(em[d][0] - ths[d][0]), abs(em[d][1] - ths[d][1])) for d in overlap
                )
                if max_diff > 0.05:
                    raise ValueError(f"{idx_code} 历史交叉核验超差（max_diff={max_diff:.4f}）")
            merged = {**em, **ths}
            missing_days = sorted(pack_open - set(merged))
            if missing_days:
                raise ValueError(f"{idx_code} 缺少 {len(missing_days)} 个交易日点位，首日 {missing_days[0]}")
            for day in sorted(pack_open):
                o, c = merged[day]
                bench_rows.append((day, idx_code, f"{o:.4f}", f"{c:.4f}"))
            counts[idx_code] = len(pack_open)
        bench_rows.sort(key=lambda r: (r[0], r[1]))
        write_bytes(folder / "benchmarks.csv", _csv_bytes(["date", "code", "open", "close"], bench_rows))
        summary["benchmarks"] = {"indices": counts, "rows": len(bench_rows), "start": first, "end": latest}

    # 3 & 4. universe.csv (real HiThink list_date) + suspensions.csv (verified post-IPO non-trading days)
    if include_universe:
        if not key:
            raise ValueError("生成 universe.csv 需要同花顺 API Key（用于拉取真实上市日期 list_date）。")
        progress("拉取同花顺 A 股上市日期 (universe.csv)", 2, 4)
        list_dates = _fetch_hithink_list_dates(key)
        feeds = pack["feeds"]
        missing_meta = sorted(c for c in feeds if c not in list_dates)
        if missing_meta:
            raise ValueError(f"同花顺基础名录缺少 {len(missing_meta)} 只在库股票上市日期（如 {missing_meta[0]}）")

        universe_rows = []
        for code in sorted(feeds):
            ld = list_dates[code]
            universe_rows.append((code, ld, ld, "list", ""))
        write_bytes(
            folder / "universe.csv",
            _csv_bytes(["symbol", "effective", "known_at", "event", "value"], universe_rows),
        )

        progress("扫描并生成全市场停牌日表 (suspensions.csv)", 3, 4)
        pack_stamps = sorted(int(d.replace("-", "")) for d in pack_open)
        susp_rows = []
        with zipfile.ZipFile(root / bulk.PACK) as zf:
            for code in sorted(feeds):
                meta = feeds[code]
                rows = bulk.packed_rows(zf, code, meta)
                obs = set(rows[:, 0].tolist())
                ld_int = int(list_dates[code].replace("-", ""))
                if int(rows[0, 0]) < ld_int:
                    raise ValueError(f"{code} 日线早于上市日期 {list_dates[code]}")
                eff_start = max(pack_stamps[0], ld_int)
                for st in pack_stamps:
                    if st >= eff_start and st not in obs:
                        s = str(st)
                        susp_rows.append((code, f"{s[:4]}-{s[4:6]}-{s[6:8]}"))
        write_bytes(folder / "suspensions.csv", _csv_bytes(["symbol", "date"], susp_rows))
        summary["universe"] = {"stocks": len(universe_rows), "note": "active_listings_only"}
        summary["suspensions"] = {"stock_days": len(susp_rows), "start": first, "end": latest}

    # Final strict self-verification using Assayer's own readers!
    progress("核验四张参考表完整性", 4, 4)
    flags = calendar_flags(root)
    assert flags is not None and len(flags) == len(cal_rows)
    hist = History(root, prices=True)
    if include_benchmarks:
        assert (latest, "000300.SH") in hist.quotes
    if include_universe:
        assert len(hist.events) == len(feeds)
        _ = load_suspensions(root, first, latest, set(feeds))
    return summary
