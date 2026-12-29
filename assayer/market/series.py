"""Market-local dates and OHLCV aggregation for offline experiments."""
import csv
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from io import StringIO
from itertools import groupby
from pathlib import Path

from .. import ROOT
from .stocks import SEEDS, is_global_stock, is_hk, is_stock

CN = SEEDS  # Seed symbols for local minute/daily examples.
CST = timezone(timedelta(hours=8))
MINUTES = {"1m": 1, "3m": 3, "5m": 5, "10m": 10, "15m": 15, "20m": 20,
           "30m": 30, "45m": 45, "1h": 60, "2h": 120, "3h": 180, "4h": 240,
           "6h": 360, "8h": 480, "12h": 720}
CNPERIODS = ("1m", "3m", "5m", "10m", "15m", "20m", "30m", "1h", "2h",
             "1d", "1w", "1mo", "1q", "1y")


def daily_window_start(latest):
    """Inclusive calendar boundary shared by all stocks in a daily snapshot."""
    end = date.fromisoformat(latest)
    year = end.year - 10
    if end.month == 2 and end.day == 29:
        return date(year, 2, 28).isoformat()
    return end.replace(year=year).isoformat()


def cn_folder(root, market):
    base = Path(root) / "market" / "cn"
    if not is_stock(market):
        raise ValueError("无效的 A 股代码")
    return base if market in CN and (base / "manifest.json").exists() else base / "imports" / market


def cn_metadata(root, market):
    from .bulk import daily
    path = cn_folder(root, market) / "manifest.json"
    data = json.loads(path.read_text("utf8")) if path.is_file() else {}
    feeds = {p: data[f"{market}-{p}.csv"] for p in ("1d", "5m", "1m")
             if f"{market}-{p}.csv" in data}
    packed = daily(root, market)
    if packed:
        feeds["1d"] = packed
    return feeds


def periods(market, root=ROOT):
    if is_global_stock(market):
        from .global_market import GLOBAL_ALL_PERIODS, GLOBAL_PERIODS, global_metadata, global_native_period
        available = global_metadata(root, market)
        if not available:
            return GLOBAL_PERIODS
        return tuple(p for p in GLOBAL_ALL_PERIODS if global_native_period(p, available) in available)
    if not is_stock(market):
        raise ValueError("未知市场")
    available = cn_metadata(root, market)
    return tuple(p for p in CNPERIODS if native(p) in available) or ("1d",)


def native(period):
    if period not in MINUTES:
        return "1d"
    return "1m" if MINUTES[period] < 5 else "5m"


def limits(market, period, root=ROOT):
    if is_global_stock(market):
        from .global_market import global_metadata, global_native_period
        available = global_metadata(root, market)
        info = available.get(global_native_period(period, available))
        if info:
            return info["start"], info["end"]
        raise ValueError("该港美股暂无所选周期的本地行情")
    if is_stock(market):
        info = cn_metadata(root, market).get(native(period))
        if info:
            return info["start"], info["end"]
        if market not in CN:
            raise ValueError("该股票暂无所选周期的行情")
    return original_limits(market, period)


def original_limits(market, period):
    if market in CN:
        return {"1m": ("2026-12-07", "2026-12-15"), "5m": ("2026-10-21", "2026-12-15"),
                "1d": ("2018-11-02", "2026-12-15")}[native(period)]
    raise ValueError("该股票暂无所选周期的行情")


@dataclass(frozen=True)
class Span:
    period: str = "1d"
    start: str = ""
    end: str = ""

    @classmethod
    def default(cls, market=None):
        return cls("1d")

    def dates(self, market, root=ROOT):
        lo, hi = limits(market, self.period, root)
        return self.start or lo, self.end or hi

    def validate(self, market, root=ROOT):
        if self.period not in periods(market, root):
            raise ValueError("该市场不支持此周期")
        lo, hi = limits(market, self.period, root)
        a, b = self.dates(market, root)
        for s in (a, b):
            if date.fromisoformat(s).isoformat() != s:
                raise ValueError("请输入有效的日期")
        if not lo <= a <= b <= hi:
            raise ValueError(f"日期必须在 {lo} 至 {hi} 之间，起始日不能晚于结束日")
        return self

    def label(self, market, root=ROOT):
        a, b = self.dates(market, root)
        return f"{self.period}  {a} → {b}"


@dataclass(frozen=True, slots=True)
class Candle:
    time: datetime
    end: datetime
    open: int
    high: int
    low: int
    close: int
    volume: int | None = None


def _cn_csv(root, market, base, meta):
    raw = (cn_folder(root, market) / f"{market}-{base}.csv").read_bytes()
    if sha256(raw).hexdigest() != meta["sha256"]:
        raise ValueError("A 股数据校验失败")
    return raw


def verified_cn_digest(root, market, base, meta):
    """Verify the selected member or CSV before using any memoized window."""
    from .bulk import daily, verified_daily_bytes

    if base == "1d" and daily(root, market):
        verified_daily_bytes(root, market, meta)
    else:
        _cn_csv(root, market, base, meta)
    return meta["sha256"]


def cn_candles(root, market, period, tail=None, adjust="qfq", anchor_day=None):
    from .adjust import apply_rows, normalize_mode, stock_events
    from .bulk import daily, market_snapshot, read_rows
    folder = cn_folder(root, market)
    base = native(period)
    mode = normalize_mode(adjust)
    with market_snapshot(root):
        meta = daily(root, market) if base == "1d" else None
        events = stock_events(root, market) if mode != "none" else ()
        if meta:
            packed = read_rows(root, market, meta)
    if meta:
        if events:
            import numpy as np
            raw_rows = list(packed)
            arr = apply_rows(np.asarray(raw_rows, dtype=np.int64), events, mode, anchor_day=anchor_day)
            start = max(0, len(arr) - tail) if tail else 0
            for row in arr[start:].tolist():
                ymd, o, h, l, c, v = row
                stamp = datetime(ymd // 10000, ymd // 100 % 100, ymd % 100, 9, 30, tzinfo=CST)
                yield Candle(stamp, stamp.replace(hour=15, minute=0), o, h, l, c, v)
            return
        start = max(0, meta["count"] - tail) if tail else 0
        for i, (ymd, o, h, l, c, v) in enumerate(packed):
            if i < start:
                continue
            stamp = datetime(ymd // 10000, ymd // 100 % 100, ymd % 100, 9, 30, tzinfo=CST)
            yield Candle(stamp, stamp.replace(hour=15, minute=0), o, h, l, c, v)
        return
    path = folder / f"{market}-{base}.csv"
    info = json.loads((folder / "manifest.json").read_text("utf8"))[path.name]
    raw = _cn_csv(root, market, base, info)
    rows = csv.reader(StringIO(raw.decode("ascii")))
    next(rows)
    bars = (Candle(datetime.fromisoformat(start), datetime.fromisoformat(end), *map(int, prices))
            for start, end, *prices in rows)
    if not events:
        yield from bars
        return
    # Local CSV and intraday bars have the same raw-cent price convention as the pack.
    import numpy as np
    bars = list(bars)
    values = np.asarray([(int(b.time.strftime("%Y%m%d")), b.open, b.high, b.low, b.close, b.volume)
                         for b in bars], dtype=np.int64)
    adjusted = apply_rows(values, events, mode, anchor_day=anchor_day)
    for bar, (_, *prices) in zip(bars, adjusted.tolist(), strict=True):
        yield Candle(bar.time, bar.end, *prices)


def aggregate(rows, period, stock=True, split_lunch=True):
    def bucket(bar):
        t = bar.time
        if period == "1y":
            return t.year
        if period == "1q":
            return t.year, (t.month - 1) // 3
        if period == "1mo":
            return t.year, t.month
        if period == "1w":
            return t.isocalendar()[:2]
        if period == "1d":
            return t.date()
        minute = t.hour * 60 + t.minute
        anchor = ((570 if minute < 720 else 780) if split_lunch else 570) if stock else 0
        return t.date(), anchor, (minute - anchor) // MINUTES[period]

    for _, group in groupby(rows, key=bucket):
        chunk = list(group)
        first, last = chunk[0], chunk[-1]
        if len(chunk) == 1:
            yield first
            continue
        yield Candle(first.time, last.end, first.open, max(b.high for b in chunk),
                     min(b.low for b in chunk), last.close,
                     sum(b.volume for b in chunk) if first.volume is not None else None)


def candles(root, market, span, adjust="qfq"):
    start, end = map(date.fromisoformat, span.validate(market, root).dates(market, root))
    if is_global_stock(market):
        from .global_market import global_candles
        source = global_candles(root, market, span.period, window=(start, end))
    elif is_stock(market):
        anchor_day = int(end.strftime("%Y%m%d"))
        source = cn_candles(root, market, span.period, adjust=adjust, anchor_day=anchor_day)
    else:
        raise ValueError("未知市场")
    rows = (b for b in source if start <= b.time.date() <= end)
    split_lunch = is_stock(market) or is_hk(market)
    return list(aggregate(rows, span.period, True, split_lunch=split_lunch))
