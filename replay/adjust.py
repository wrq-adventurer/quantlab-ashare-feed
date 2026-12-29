"""Institutional proportional split/dividend adjustment for A-share daily series.

Raw unadjusted OHLCV remains immutable in `market/ashares/ashares.qlpack`.
Corporate-action events (cash dividends, bonus/transfer shares, rights issues)
are stored separately in a compact ~250 KB gzip archive
`market/ashares/adjustments.json.gz` synced from HiThink's full-market dump,
and applied on the fly in NumPy (< 0.3 ms per stock).

Why proportional (multiplicative) adjustment instead of additive:
  - Preserves exact daily percentage & log returns across 10+ year histories.
  - Never produces negative historical prices on high-dividend blue chips.
  - Makes ex-date price ratio open[t] / prev_close_adj[t-1] equal to
    open_raw[t] / P_xr, matching SSE/SZSE/BSE official price-limit baselines.
  - Supports QFQ (forward, point-in-time anchored to end date), HFQ (backward,
    strictly causal with zero future rescaling), and None (raw exchange prices).
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from functools import lru_cache
import gzip
from hashlib import sha256
import json
from pathlib import Path
import zlib

import numpy as np

from . import bulk, corporate_actions
from .market_commit import snapshot, writer
from .series import CST
from .stocks import is_stock

ADJ_URL = "https://fuyao.aicubes.cn/api/dump/market-dumps/adjustment-factors/download-url"
ADJ_FILE = Path("market/ashares/adjustments.json.gz")
ADJ_FORMAT = "assayer-cn-adj-v1"
MAX_ADJ_BYTES = 20_000_000

MODES = ("qfq", "hfq", "none")
DEFAULT_MODE = "qfq"
LABELS = {
    "qfq": "前复权",
    "hfq": "后复权",
    "none": "不复权",
}
DESCRIPTIONS = {
    "qfq": "等比前复权（现价对齐最新收盘，平滑除权断崖）",
    "hfq": "等比后复权（严格因果，历史价格永不因未来分红重算）",
    "none": "不复权（交易所原始成交价，含除权除息缺口）",
}


def normalize_mode(mode: str | None) -> str:
    return mode if mode in MODES else DEFAULT_MODE


def label(mode: str | None, *, available: bool = True) -> str:
    m = normalize_mode(mode)
    if m != "none" and not available:
        return "不复权（未装因子）"
    return LABELS[m]


def _decode_archive(blob: bytes):
    """Read, validate and normalize the same bytes for installation and evaluation."""
    if not blob or len(blob) > MAX_ADJ_BYTES:
        raise ValueError("复权因子文件大小异常")
    try:
        payload = json.loads(gzip.decompress(blob).decode("utf-8"))
    except (OSError, ValueError, EOFError, zlib.error) as exc:
        raise ValueError("复权因子文件已损坏") from exc
    if not isinstance(payload, dict) or payload.get("format") != ADJ_FORMAT:
        raise ValueError("复权因子文件格式不受支持")
    raw_events = payload.get("events")
    if not isinstance(raw_events, dict):
        raise ValueError("复权因子事件表损坏")
    events = {}
    for code, rows in raw_events.items():
        if not is_stock(code) or not isinstance(rows, list):
            raise ValueError("复权因子股票代码或事件列表无效")
        try:
            events[code] = tuple(corporate_actions.parse_event(row) for row in rows)
        except (ValueError, OverflowError) as exc:
            raise ValueError("复权因子文件含无效公司行动") from exc
    counts = dict(stock_count=len(events), event_count=sum(map(len, events.values())))
    if any(key in payload and payload[key] != count for key, count in counts.items()):
        raise ValueError("复权因子文件声明数量与实际记录不符")
    return events, dict(updated_at=payload.get("updated_at", ""), **counts)


@lru_cache(maxsize=4)
def _cached_load(raw_gz: bytes):
    events, meta = _decode_archive(raw_gz)
    digest = sha256(raw_gz).hexdigest()
    meta.update(format=ADJ_FORMAT, sha256=digest, size=len(raw_gz))
    return events, meta, digest[:12]


def load(root: Path) -> tuple[dict[str, tuple[tuple[int, float, float, float, float], ...]], dict, str]:
    path = Path(root) / ADJ_FILE
    with snapshot(path.parent):
        try:
            return _cached_load(path.read_bytes())
        except FileNotFoundError:
            return {}, {}, ""
        except OSError as exc:
            raise ValueError("无法读取复权因子文件") from exc


def clear_cache() -> None:
    _cached_load.cache_clear()


def installed(root: Path) -> dict:
    _, meta, _ = load(root)
    return meta


def has_adjustments(root: Path) -> bool:
    return bool(installed(root))


def stock_events(root: Path, code: str) -> tuple[tuple[int, float, float, float, float], ...]:
    events, _, _ = load(root)
    return events.get(code, ())


def dataset_tag(root: Path, base_sha: str, mode: str | None, code: str | None = None) -> str:
    """Cash settlement uses corporate actions even for unadjusted signals."""
    if not base_sha:
        return ""
    events, meta, _ = load(root)
    if code:
        digest = sha256(json.dumps(events.get(code, ()), separators=(",", ":")).encode()).hexdigest()
    else:
        digest = meta.get("sha256", "")
    return f"{base_sha}:{normalize_mode(mode)}:{digest}"


def compute_factors(
    days: np.ndarray,
    raw_closes_yuan: np.ndarray,
    events: tuple[tuple[int, float, float, float, float], ...] | list,
    mode: str = DEFAULT_MODE,
    *,
    anchor_day: int | None = None,
    volumes: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute per-bar (price_factor, volume_factor) arrays for raw daily bars.

    `days`: ascending YYYYMMDD int64 array.
    `raw_closes_yuan`: raw unadjusted closes in CNY (float64).
    `events`: ascending tuples of (ex_day_int, dividend, bonus, allot_ratio, allot_price).
    `mode`: 'qfq' (proportional forward), 'hfq' (proportional backward), or 'none'.
    `anchor_day`: for QFQ, ignore events strictly after anchor_day (point-in-time QFQ).
    """
    n = len(days)
    price_factor = np.ones(n, dtype=np.float64)
    vol_factor = np.ones(n, dtype=np.float64)
    m = normalize_mode(mode)
    if m == "none" or n < 2 or not events:
        return price_factor, vol_factor

    # A suspended placeholder is neither a closing anchor nor a reopening.
    traded = np.flatnonzero(volumes > 0) if volumes is not None else np.arange(n)
    if m == "qfq" and anchor_day is not None:
        events = [e for e in events if e[0] <= anchor_day]
    for i, terms in corporate_actions.schedule(days[traded], events).items():
        if not i:
            continue
        idx = traded[i]
        f_p, f_v = corporate_actions.factors(float(raw_closes_yuan[traded[i - 1]]), terms)
        if m == "qfq":
            price_factor[:idx] *= f_p
            vol_factor[:idx] *= f_v
        elif m == "hfq":
            price_factor[idx:] /= f_p
            vol_factor[idx:] /= f_v

    return price_factor, vol_factor


def apply_rows(
    rows: np.ndarray,
    events: tuple[tuple[int, float, float, float, float], ...] | list,
    mode: str = DEFAULT_MODE,
    *,
    anchor_day: int | None = None,
) -> np.ndarray:
    """Apply proportional adjustment to an (N, 6) array [ymd, o, h, l, c, v] in cents.

    Returns an int64 array of shape (N, 6) preserving strict OHLC invariants.
    """
    arr = np.asarray(rows, dtype=np.int64)
    if arr.ndim != 2 or arr.shape[1] != 6 or len(arr) == 0:
        return arr
    m = normalize_mode(mode)
    if m == "none" or not events:
        return arr

    days = arr[:, 0]
    closes_yuan = arr[:, 4].astype(np.float64) / 100.0
    pf, vf = compute_factors(days, closes_yuan, events, m, anchor_day=anchor_day, volumes=arr[:, 5])
    if np.all(pf == 1.0) and np.all(vf == 1.0):
        return arr

    out = arr.copy()
    o = np.maximum(1, np.rint(arr[:, 1].astype(np.float64) * pf).astype(np.int64))
    h = np.maximum(1, np.rint(arr[:, 2].astype(np.float64) * pf).astype(np.int64))
    l = np.maximum(1, np.rint(arr[:, 3].astype(np.float64) * pf).astype(np.int64))
    c = np.maximum(1, np.rint(arr[:, 4].astype(np.float64) * pf).astype(np.int64))
    # Preserve exact OHLC ordering after integer-cent rounding.
    h = np.maximum(h, np.maximum(o, c))
    l = np.minimum(l, np.minimum(o, c))
    v = np.maximum(0, np.rint(arr[:, 5].astype(np.float64) * vf).astype(np.int64))
    out[:, 1] = o
    out[:, 2] = h
    out[:, 3] = l
    out[:, 4] = c
    out[:, 5] = v
    return out


def build_from_parquet(parquet_path: Path, out_path: Path) -> dict:
    """Convert HiThink adjustment-factors Parquet dump into compact gzip JSON."""
    import duckdb
    from .hithink import from_thscode

    parquet_path = Path(parquet_path)
    out_path = Path(out_path)
    with duckdb.connect(config={"threads": "2", "memory_limit": "512MB"}) as db:
        db.execute("SET enable_progress_bar_print = false")
        rows = db.execute("""
            SELECT thscode,
                   strftime(make_timestamp_ms(CAST(ex_date_ms AS BIGINT) + 28800000), '%Y%m%d')::INTEGER AS ex_day,
                   COALESCE(dividend_per_share, 0.0),
                   COALESCE(per_share_bonus, 0.0),
                   COALESCE(allotment_ratio, 0.0),
                   COALESCE(allotment_price, 0.0)
            FROM read_parquet(?)
            WHERE ex_date_ms IS NOT NULL
            ORDER BY thscode, ex_date_ms
        """, [str(parquet_path)]).fetchall()

    events: dict[str, list[list[float | int]]] = {}
    event_count = 0
    for tc, ex_day, div, bonus, ar, ap in rows:
        code = from_thscode(tc)
        if not code:
            continue
        d, b, r, p = float(div), float(bonus), float(ar), float(ap)
        if d == 0.0 and b == 0.0 and r == 0.0:
            continue
        events.setdefault(code, []).append([
            int(ex_day),
            round(d, 6),
            round(b, 6),
            round(r, 6),
            round(p, 6),
        ])
        event_count += 1

    if not events:
        raise ValueError("复权因子 Parquet 中未解析出有效除权除息记录")

    payload = {
        "format": ADJ_FORMAT,
        "source": ADJ_URL,
        "updated_at": datetime.now(CST).isoformat(timespec="seconds"),
        "stock_count": len(events),
        "event_count": event_count,
        "events": events,
    }
    raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    blob = gzip.compress(raw_bytes, compresslevel=6, mtime=0)
    _store_archive(out_path, blob)
    return {
        "format": ADJ_FORMAT,
        "file": out_path.name,
        "updated_at": payload["updated_at"],
        "stock_count": len(events),
        "event_count": event_count,
        "size": len(blob),
        "sha256": sha256(blob).hexdigest(),
    }


def validate_archive(blob: bytes, *, previous=None, latest=None) -> dict:
    """Validate a factor archive and any history it would replace."""
    events, info = _decode_archive(blob)
    if previous is not None:
        check_history(_decode_archive(previous)[0], events, latest)
    return info


def check_history(previous, incoming, latest):
    """Allow corrected amounts, but never silently lose an existing ex-date."""
    lower = int(bulk.daily_window_start(latest).replace("-", ""))
    upper = int(latest.replace("-", ""))
    for code, events in previous.items():
        expected = Counter(e[0] for e in events if lower <= e[0] <= upper)
        missing = expected - Counter(e[0] for e in incoming.get(code, ()))
        if missing:
            raise ValueError(f"复权因子缺少 {code} 在 {bulk.day_string(min(missing))} 的公司行动，请核对来源。")


def merge_archives(previous_blob: bytes, incoming_blob: bytes, latest: str) -> bytes:
    """Carry forward verified historical events if an upstream dump drops a small shard."""
    prev_events, _ = _decode_archive(previous_blob)
    inc_events, inc_info = _decode_archive(incoming_blob)
    if prev_events and len(inc_events) < len(prev_events) * 0.95:
        raise ValueError(f"新复权因子覆盖股数骤降（{len(inc_events)} / {len(prev_events)}），已停止合并。")
    merged: dict[str, list[list[float | int]]] = {}
    event_count = 0
    for code in sorted(prev_events.keys() | inc_events.keys()):
        inc_list = list(inc_events.get(code, ()))
        inc_counts = Counter(e[0] for e in inc_list)
        prev_list = list(prev_events.get(code, ()))
        combined = [list(e) for e in inc_list]
        carried = Counter()
        for ev in prev_list:
            day = ev[0]
            if carried[day] + inc_counts[day] < sum(1 for x in prev_list if x[0] == day):
                combined.append(list(ev))
                carried[day] += 1
        combined.sort(key=lambda row: row[0])
        merged[code] = combined
        event_count += len(combined)
    payload = {
        "format": ADJ_FORMAT,
        "source": ADJ_URL,
        "updated_at": inc_info["updated_at"],
        "stock_count": len(merged),
        "event_count": event_count,
        "events": merged,
    }
    raw_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    blob = gzip.compress(raw_bytes, compresslevel=6, mtime=0)
    validate_archive(blob, previous=previous_blob, latest=latest)
    return blob


def _store_archive(path, blob):
    # Only installation and the publisher write files. Frozen workers read them.
    from .file_io import write_bytes

    info = validate_archive(blob)
    write_bytes(path, blob)
    clear_cache()
    return info


@writer("ashares")
def install_archive(root: Path, blob: bytes) -> dict:
    """Verify and atomically install the adjustment archive into the workspace."""
    return _store_archive(Path(root) / ADJ_FILE, blob)


@writer("ashares")
def sync_from_hithink(root: Path, key: str, *, progress=bulk.silent, stop=None,
                      retries: int = 3, retry_network: bool = True) -> dict:
    """Download HiThink full-market adjustment-factors dump and install locally."""
    from tempfile import TemporaryDirectory
    from . import hithink

    with TemporaryDirectory(prefix="assayer-adj-") as td:
        parquet = Path(td) / "adjustment_factors.parquet"
        hithink.download_adjustments(parquet, key, progress, stop,
                                     retries=retries, retry_network=retry_network)
        progress("整理全市场复权因子", 0, 0)
        return build_from_parquet(parquet, Path(root) / ADJ_FILE)
