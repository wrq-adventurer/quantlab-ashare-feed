"""Symbols, normalized quotes and the on-disk HK/US price store."""
from collections import Counter
from collections.abc import Mapping
import csv
from dataclasses import dataclass
from datetime import date, datetime, timezone, timedelta
from functools import lru_cache
from hashlib import sha256
from io import StringIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from ..core.file_io import read_json, write_json
from .commit import publish, snapshot, writer
from .global_universe import HSI_CONSTITUENTS, NDX_CONSTITUENTS
from .stocks import is_global_stock, is_hk, is_us

HK_TZ = ZoneInfo("Asia/Hong_Kong")
US_TZ = ZoneInfo("America/New_York")

# Provider lookback in days. Bar duration comes from series.MINUTES.
INTRADAY_DAYS = {"1m": 7, "5m": 60, "15m": 60, "1h": 60}
GLOBAL_NATIVE_INTRADAY = tuple(INTRADAY_DAYS)
GLOBAL_ALL_PERIODS = ("1m", "5m", "15m", "30m", "1h", "1d", "1w", "1mo", "1q", "1y")
GLOBAL_PERIODS = ("1d", "1w", "1mo", "1q", "1y")


@dataclass(frozen=True, slots=True)
class GlobalStock:
    code: str          # canonical internal id: hk00700 / usAAPL
    yf_symbol: str     # yfinance ticker: 0700.HK / AAPL
    name: str          # display name
    region: str        # "HK" | "US" | "ETF"
    currency: str      # "HKD" | "USD"

    @property
    def board(self):
        if self.code in CURATED_MAP:
            return "恒指成分" if self.region == "HK" else "纳指100"
        return "港股" if self.region == "HK" else "美股"


_HSI_STOCKS = tuple(
    GlobalStock(f"hk{c}", f"{int(c):04d}.HK" if int(c) < 10000 else f"{int(c):05d}.HK", name, "HK", "HKD")
    for c, name in HSI_CONSTITUENTS
)
_NDX_STOCKS = tuple(
    GlobalStock(f"us{sym}", sym, name, "US", "USD")
    for sym, name in NDX_CONSTITUENTS
)

CURATED_GLOBAL = (*_HSI_STOCKS, *_NDX_STOCKS)
CURATED_MAP = {s.code: s for s in CURATED_GLOBAL}
_BY_NAME = {s.name.casefold(): s for s in CURATED_GLOBAL}


def exchange_zone(region):
    return HK_TZ if region == "HK" else US_TZ


@lru_cache(maxsize=2)
def _calendar(region):
    # Keep the publisher and the A-share evaluator independent of market calendars.
    try:
        import exchange_calendars
    except ImportError as exc:
        raise ValueError("缺少交易日历依赖 exchange-calendars，请安装项目依赖。") from exc
    return exchange_calendars.get_calendar("XHKG" if region == "HK" else "XNYS")


def _expected_cutoff(region, now_utc=None):
    """Last completed regular session, including holidays and special closes."""
    calendar = _calendar(region)
    now = now_utc or datetime.now(timezone.utc)
    day = calendar.date_to_session(now.astimezone(exchange_zone(region)).date(), direction="previous")
    if now < calendar.session_close(day):
        day = calendar.previous_session(day)
    return day.date().isoformat()


@lru_cache(maxsize=4096)
def _session_windows(region, day):
    calendar = _calendar(region)
    opening = calendar.session_open(day).to_pydatetime().astimezone(exchange_zone(region))
    closing = calendar.session_close(day).to_pydatetime().astimezone(exchange_zone(region))
    if not calendar.session_has_break(day):
        return ((opening, closing),)
    lunch = calendar.session_break_start(day).to_pydatetime().astimezone(exchange_zone(region))
    resume = calendar.session_break_end(day).to_pydatetime().astimezone(exchange_zone(region))
    return ((opening, lunch), (resume, closing))


@lru_cache(maxsize=4096)
def _daily_bounds(region, day):
    # Daily provider labels denote an exchange date, not an instant at UTC midnight.
    windows = _session_windows(region, day.isoformat())
    return windows[0][0], windows[-1][1]


def global_currency(code):
    return "HKD" if is_hk(code) else "USD"


def to_yf_symbol(code):
    """Convert internal code (hk00700 / usAAPL) to yfinance ticker (0700.HK / AAPL)."""
    if is_hk(code):
        num = int(code[2:])
        return f"{num:04d}.HK" if num < 10000 else f"{num:05d}.HK"
    if is_us(code):
        return code[2:]
    raise ValueError("无效的港美股代码")


def normalize_global(raw):
    """Only the exact internal spelling us<TICKER> carries a US prefix."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("请输入港股或美股代码（如 0700.HK、9988、NVDA、AAPL、MSFT）。")
    up = text.upper()
    hk = re.fullmatch(r"(?:HK([0-9]{1,5})|([0-9]{1,5})(?:\.HK)?)", up)
    if hk:
        code = "hk" + (hk[1] or hk[2]).zfill(5)
    elif is_us(text):
        code = text
    elif text.casefold() in _BY_NAME:
        return _BY_NAME[text.casefold()]
    else:
        symbol = up.removesuffix(".US").replace(".", "-")
        if not is_us("us" + symbol) or symbol.endswith("-") or "--" in symbol:
            raise ValueError("代码格式无效，示例：港股 0700.HK / 9988，美股 AAPL / NVDA / MSFT。")
        code = "us" + symbol
    if code in CURATED_MAP:
        return CURATED_MAP[code]
    ticker = to_yf_symbol(code)
    return GlobalStock(code, ticker, ticker, "HK" if is_hk(code) else "US", global_currency(code))


def check_yf_symbol(expected, *identities):
    """Provider codes are literal tickers. Never resolve a provider value as a company name."""
    for identity in identities:
        if isinstance(identity, Mapping):
            check_yf_symbol(expected, identity.get("symbol"), identity.get("ticker"))
            continue
        if identity is None:
            continue
        actual = str(identity).strip().upper()
        if re.fullmatch(r"[0-9]{1,5}\.HK", actual):
            actual = f"{int(actual[:-3]):04d}.HK"
        else:
            actual = actual.removesuffix(".US").replace(".", "-")
        if actual != expected:
            raise ValueError(f"行情来源返回的标的与 {expected} 不匹配，已拒绝该数据。")


def check_yf_frame(symbol, frame):
    check_yf_symbol(symbol, frame.attrs)
    for key in frame.columns:
        if isinstance(key, str) and key.casefold() in ("symbol", "ticker"):
            check_yf_symbol(symbol, *frame[key].unique())


def global_folder(root, code):
    if not is_global_stock(code):
        raise ValueError("无效的港美股代码")
    return Path(root) / "market" / "global" / code


def _matches_feed(meta, code, period):
    return (isinstance(meta, dict) and meta.get("code") == code
            and meta.get("yf_symbol") == to_yf_symbol(code) and meta.get("period") == period)


def _manifest(path):
    # Missing or damaged metadata cannot certify prices. Only fresh downloads
    # may re-register the corresponding files, one interval at a time.
    try:
        data = read_json(path)
    except (FileNotFoundError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def global_metadata(root, code):
    path = global_folder(root, code) / "manifest.json"
    with snapshot(path.parent):
        data = _manifest(path)
    return {p: entry for p in ("1d", *GLOBAL_NATIVE_INTRADAY)
            if _matches_feed(entry := data.get(f"{code}-{p}.csv"), code, p)}


def global_native_period(period, available=None):
    """Map requested global timeframe to its native stored CSV period."""
    if period in ("1d", "1w", "1mo", "1q", "1y"):
        return "1d"
    if period == "30m":
        if available and "15m" in available:
            return "15m"
        if available and "5m" in available:
            return "5m"
        return "15m"
    if period in GLOBAL_NATIVE_INTRADAY:
        return period
    return "1d"


def local_global_codes(root):
    """Keep damaged custom feeds in the sync universe without displaying their metadata."""
    base = Path(root) / "market" / "global"
    if base.is_dir():
        for folder in sorted(base.iterdir()):
            code = folder.name
            if not is_global_stock(code):
                continue
            if (folder / f"{code}-1d.csv").is_file() or (folder / ".assayer-pending").exists():
                yield code
            elif (folder / "manifest.json").is_file():
                try:
                    feeds = global_metadata(root, code)
                    if not feeds or "1d" in feeds:
                        yield code
                except (OSError, ValueError):
                    yield code


def list_installed_global(root):
    result = {}
    for code in local_global_codes(root):
        try:
            daily = global_metadata(root, code).get("1d")
            if not daily or not daily.get("count"):
                continue
            item = CURATED_MAP.get(code)
            if item is None:
                region = "HK" if is_hk(code) else "US"
                item = GlobalStock(code, to_yf_symbol(code),
                                   daily.get("name", to_yf_symbol(code)), region, global_currency(code))
            result[code] = (item, daily)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return result


def _checked_rows(root, code, period, meta):
    path = global_folder(root, code) / f"{code}-{period}.csv"
    if not meta or not path.is_file():
        if period != "1d":
            raise ValueError(f"尚未下载该标的的 {period} 盘中分钟线，请按 M 在「盘中与实时」标签下载。")
        raise ValueError("尚未下载该港美股行情，请按 G 在港美股中心下载。")
    raw = path.read_bytes()
    if not _matches_feed(meta, code, period) or sha256(raw).hexdigest() != meta.get("sha256"):
        raise ValueError("港美股本地行情校验失败，请重新下载。")
    rows = raw.splitlines()[1:]
    if (not rows or len(rows) != meta.get("count") or rows[0][:10].decode() != meta.get("start")
            or rows[-1][:10].decode() != meta.get("end")):
        raise ValueError("港美股本地行情与清单不一致，请重新下载。")
    observed = meta.get("observed_at")
    if observed:
        zone = exchange_zone("HK" if is_hk(code) else "US")
        if meta["end"] > datetime.fromisoformat(observed).astimezone(zone).date().isoformat():
            raise ValueError("本地行情末日晚于采集日期，请重新同步。")
    return rows


def verified_global_digest(root, code, period, meta):
    _checked_rows(root, code, period, meta)
    return meta["sha256"]


@lru_cache(maxsize=2048)
def _session_slots(region, day, period):
    """Valid starts and ends share the same grid in storage, sync and replay."""
    from .series import MINUTES
    windows = _session_windows(region, day)
    if region == "HK" and period == "1h":
        # Yahoo Finance anchors HK 1h bars to 09:30 (full day: 09:30..15:30; half day: 09:30, 10:30).
        opening, morning_close = windows[0]
        if len(windows) == 1:
            slots = {}
            cur = opening
            while cur + timedelta(hours=1) <= morning_close:
                slots[cur] = cur + timedelta(hours=1)
                cur += timedelta(hours=1)
            return slots
        closing = windows[-1][1]
        slots = {}
        cur = opening
        while cur < closing:
            if cur < morning_close < cur + timedelta(hours=1):
                slots[cur] = morning_close
            else:
                slots[cur] = min(cur + timedelta(hours=1), closing)
            cur += timedelta(hours=1)
        return slots
    if region == "US" and period == "1h":
        opening, closing = windows[0]
        if closing - opening < timedelta(hours=6):
            # Yahoo Finance omits the trailing half-hour 1h bar on NYSE/NASDAQ early-close days (13:00 ET).
            slots = {}
            cur = opening
            while cur + timedelta(hours=1) <= closing:
                slots[cur] = cur + timedelta(hours=1)
                cur += timedelta(hours=1)
            return slots
    step = timedelta(minutes=MINUTES[period])
    slots = {}
    for start, close in windows:
        while start < close:
            end = min(start + step, close)
            slots[start] = end
            start = end
    return slots


def _bar_end(region, start, period):
    end = _session_slots(region, start.date().isoformat(), period).get(start)
    if end is None:
        raise ValueError(f"{start.isoformat()} 不在交易所 {period} 交易时段内或未对齐。")
    return end


def _check_ohlcv(o, h, l, c, v):
    if (any(type(value) is not int for value in (o, h, l, c, v))
            or not (0 < l <= min(o, c) <= max(o, c) <= h) or not 0 <= v < 2**53):
        raise ValueError("OHLCV 价格区间或成交量无效。")


def _price_values(row):
    # Compare prices at the store's actual precision. Never expand the range to fit.
    try:
        prices = tuple(round(float(row[key]) * 100) for key in ("Open", "High", "Low", "Close"))
        volume = float(row["Volume"])
        if not volume.is_integer():
            raise ValueError
        values = (*prices, int(volume))
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("OHLCV 行情数据缺失或无效。") from exc
    _check_ohlcv(*values)
    return values


def _stored_rows(rows):
    """A matching file digest alone does not validate legacy OHLCV values."""
    previous = b""
    for row in rows:
        start, end, o, h, l, c, v = row.split(b",")
        if start <= previous:
            raise ValueError("本地行情时间重复或顺序无效。")
        previous = start
        values = tuple(map(int, (o, h, l, c, v)))
        _check_ohlcv(*values)
        yield start, end, values


def _read_bars(rows, code, period):
    from .series import Candle
    region = "HK" if is_hk(code) else "US"
    zone = exchange_zone(region)
    previous = None
    for start, end, values in _stored_rows(rows):
        opening = datetime.fromisoformat(start.decode("ascii"))
        if period == "1d":
            opening, closing = _daily_bounds(region, opening.date())
        else:
            # Older CSVs can encode summer instants with a fixed winter offset.
            opening = opening.astimezone(zone)
            closing = datetime.fromisoformat(end.decode("ascii")).astimezone(zone)
            expected = _bar_end(region, opening, period)
            if closing != expected and not (period == "1h" and closing == opening + timedelta(hours=1)):
                raise ValueError("本地分钟线结束时间无效。")
            closing = expected
        if previous is not None and opening <= previous:
            raise ValueError("交易所本地时间重复或顺序无效。")
        previous = opening
        yield Candle(opening, closing, *values)


def global_candles(root, code, period="1d", tail=None, *, window=None):
    with snapshot(global_folder(root, code)):
        feeds = global_metadata(root, code)
        base = global_native_period(period, feeds)
        rows = _checked_rows(root, code, base, feeds.get(base))
    bars = _read_bars(rows[-tail:] if tail else rows, code, base)
    if window:
        start, end = window
        bars = [b for b in bars if start <= b.time.date() <= end]
        suspended = confirmed_suspensions(root).get(code)
        gap = _coverage_gap(bars, code, base, feeds[base], start.isoformat(), end.isoformat(), suspended)
        if gap:
            raise ValueError(f"{code} {base} 在 {gap} 行情待确认，请先同步后再回测。")
    yield from bars


@lru_cache(maxsize=256)
def _trading_days(region, start, cutoff):
    return tuple(day.date().isoformat() for day in _calendar(region).sessions_in_range(start, cutoff))


def confirmed_suspensions(root):
    """Accept only explicitly recorded full-day suspensions, keyed by internal symbol."""
    path = Path(root) / "market" / "global" / "suspensions.csv"
    if not path.is_file():
        return {}
    from .trading_days import iso_day, records
    confirmed = {}
    for code, day in records(path, "symbol,date"):
        if not is_global_stock(code):
            raise ValueError("港美股停牌记录须使用内部代码，如 hk00700、usNVDA。")
        days = confirmed.setdefault(code, set())
        if iso_day(day) in days:
            raise ValueError("港美股停牌记录重复。")
        days.add(day)
    return confirmed


def first_uncovered_session(root, code, period, meta, cutoff, suspended):
    with snapshot(global_folder(root, code)):
        rows = _checked_rows(root, code, period, meta)
    return _coverage_gap(_read_bars(rows, code, period), code, period, meta, meta["start"], cutoff, suspended)


def _coverage_gap(bars, code, period, meta, start, cutoff, suspended):
    """Each decoded bar occupies one distinct, validated exchange slot."""
    region = "HK" if is_hk(code) else "US"
    days = Counter(b.time.date().isoformat() for b in bars)
    if start > cutoff:
        return cutoff
    last = None
    for day in _trading_days(region, start, cutoff):
        if suspended and day in suspended:
            if days[day]:
                return day
            continue
        expected = 1 if period == "1d" else len(_session_slots(region, day, period))
        if days[day] != expected:
            return day
        last = day
    if not last:
        return cutoff
    close = _session_windows(region, last)[-1][1]
    observed = meta.get("observed_at")
    received = meta.get("received_end")
    if not observed or datetime.fromisoformat(observed) < close:
        return last
    if not received and period != "1d":
        return last
    if received and datetime.fromisoformat(received) < close:
        return last
    return ""


def _df_to_bars(item, df, period="1d"):
    """Validate the entire response for one symbol and interval before publishing any row."""
    from .series import Candle

    if df is None or len(df) == 0:
        return []
    check_yf_frame(item.yf_symbol, df)
    zone = exchange_zone(item.region)
    bars = {}
    for ts, row in df.iterrows():
        try:
            stamp = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else datetime.fromisoformat(str(ts))
            if period == "1d":
                start, end = _daily_bounds(item.region, stamp.date())
            else:
                start = stamp.replace(tzinfo=zone) if stamp.tzinfo is None else stamp.astimezone(zone)
                if start.second or start.microsecond or getattr(ts, "nanosecond", 0):
                    raise ValueError("分钟线时间未对齐。")
                if item.region == "HK":
                    day_windows = _session_windows("HK", start.date().isoformat())
                    # Skip HKEX post-session boundary/CAS prints (12:00 lunch close, 16:00..16:15 CAS).
                    if any(w_close <= start < w_close + timedelta(minutes=15) for _, w_close in day_windows):
                        continue
                end = _bar_end(item.region, start, period)
            if start in bars:
                raise ValueError("行情时间重复。")
            bars[start] = Candle(start, end, *_price_values(row))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{item.yf_symbol} {ts} 行情无效：{exc}") from exc
    ordered = [bars[t] for t in sorted(bars)]
    if period == "1d":
        while (len(ordered) >= 2 and ordered[0].volume == 0
               and (ordered[1].time.date() - ordered[0].time.date()).days > 14):
            ordered.pop(0)
    return ordered


def _preserves_coverage(root, code, period, previous, bars):
    """Full downloads may roll forward, but cannot erase bars in the retained window."""
    path = global_folder(root, code) / f"{code}-{period}.csv"
    if not path.is_file():
        return True
    try:
        if _matches_feed(previous, code, period):
            rows = _checked_rows(root, code, period, previous)
        else:
            # A missing manifest must not let a shorter response erase readable history.
            # Use the old timestamps only, never import those prices into the new feed.
            rows = path.read_bytes().splitlines()[1:]
        old = [b.time for b in _read_bars(rows, code, period)]
    except (FileNotFoundError, ValueError):
        return True  # A corrupt cache can be rebuilt from a verified response.
    if not old:
        return True
    old_start = date.fromisoformat(rows[0][:10].decode("ascii"))
    old_end = date.fromisoformat(rows[-1][:10].decode("ascii"))
    start = bars[0].time.date()
    end = bars[-1].time.date()
    if end < old_end:
        return False
    if start > old_start:
        if end == old_end or (start - old_start).days > (end - old_end).days + 7:
            return False
    available = {b.time for b in bars}
    return all(t in available for t in old if t.date() >= start)


@writer("global")
def write_bars(root, item, bars, *, period="1d", display_name=None, observed_at=None, received_end=None):
    """Write one validated series without discarding other intervals or rolling the end date back."""

    observed_at = observed_at or datetime.now(timezone.utc)
    if bars and bars[-1].time > observed_at:
        raise ValueError("行情时间晚于本次采集时间。")
    if bars and bars[-1].end > observed_at:
        bars = bars[:-1]  # The live candle has not closed yet.
    if not bars or (period == "1d" and len(bars) < 5):
        return None
    folder = global_folder(root, item.code)
    if item.yf_symbol != to_yf_symbol(item.code):
        raise ValueError("行情写入标的与证券代码不匹配。")
    if period not in ("1d", *GLOBAL_NATIVE_INTRADAY):
        raise ValueError("不支持的行情周期")
    folder.parent.mkdir(parents=True, exist_ok=True)
    manifest_path = folder / "manifest.json"
    with snapshot(folder, writing=True):
        manifest = _manifest(manifest_path)
    existing_daily = manifest.get(f"{item.code}-1d.csv")
    previous = manifest.get(f"{item.code}-{period}.csv")
    if not _preserves_coverage(root, item.code, period, previous, bars):
        return None
    cached_name = existing_daily.get("name") if _matches_feed(existing_daily, item.code, "1d") else None
    name = display_name or cached_name or item.name

    dest = StringIO()
    writer = csv.writer(dest, lineterminator="\n")
    writer.writerow(["open_time", "end_time", "open_cents", "high_cents", "low_cents", "close_cents", "volume"])
    last = None
    for b in bars:
        _check_ohlcv(b.open, b.high, b.low, b.close, b.volume)
        if (last is not None and b.time <= last) or b.end <= b.time:
            raise ValueError("行情时间顺序无效。")
        if period != "1d" and b.end != _bar_end(item.region, b.time, period):
            raise ValueError("分钟线结束时间与交易时段不符。")
        writer.writerow([b.time.isoformat(), b.end.isoformat(), b.open, b.high, b.low, b.close, b.volume])
        last = b.time
    payload = dest.getvalue().encode("ascii")
    filename = f"{item.code}-{period}.csv"
    unique_days = sorted({b.time.date().isoformat() for b in bars})
    meta_entry = {
        "name": name,
        "code": item.code,
        "yf_symbol": item.yf_symbol,
        "currency": item.currency,
        "region": item.region,
        "period": period,
        "adjusted": "auto",
        "source": "yfinance",
        "sha256": sha256(payload).hexdigest(),
        "count": len(bars),
        "days": len(unique_days),
        "start": unique_days[0],
        "end": unique_days[-1],
        "last_close_cents": bars[-1].close,
        "observed_at": observed_at.isoformat(),
    }
    if period == "1d":
        meta_entry["prev_close_cents"] = bars[-2].close
    # A delayed historical repair must not inherit the old cache's close.
    meta_entry["received_end"] = (received_end or bars[-1].end).isoformat()
    manifest[filename] = meta_entry
    with TemporaryDirectory(dir=folder.parent, prefix=".stage-") as scratch:
        stage = Path(scratch)
        (stage / filename).write_bytes(payload)
        write_json(stage / manifest_path.name, manifest)
        publish(folder, {filename: stage / filename, manifest_path.name: stage / manifest_path.name})
    return GlobalStock(item.code, item.yf_symbol, name, item.region, item.currency), meta_entry


def _merge_intraday_bars(root, item, iv, df, *, observed_at=None):
    new_bars = _df_to_bars(item, df, iv)
    if not new_bars:
        return None
    try:
        by_ts = {b.time: b for b in global_candles(root, item.code, iv)}
    except ValueError:
        return None  # Corrupt/legacy CSV triggers full-window rebuild in caller.
    for bar in new_bars:
        old = by_ts.get(bar.time)
        if old and abs(old.close - bar.close) > 1:
            # This response must stand alone. Never splice incompatible adjustments.
            return write_bars(root, item, new_bars, period=iv, observed_at=observed_at)
        by_ts[bar.time] = bar
    merged = [by_ts[t] for t in sorted(by_ts)]
    days = sorted({b.time.date() for b in merged})
    if len(days) > INTRADAY_DAYS[iv]:
        keep_from = days[-INTRADAY_DAYS[iv]]
        merged = [b for b in merged if b.time.date() >= keep_from]
    return write_bars(root, item, merged, period=iv, observed_at=observed_at,
                      received_end=new_bars[-1].end)


def _merge_incremental_bars(root, item, df, *, observed_at=None):
    """Append newly arrived trading days to local cache.

    Returns (result_or_None, needs_full_refresh).
    If a recent ex-dividend/split shifted adjusted historical prices or there is a >1mo gap,
    returns (None, True) so the caller can re-fetch full history cleanly.
    """
    new_bars = _df_to_bars(item, df)
    if not new_bars:
        raise ValueError("增量日线没有有效行情")
    try:
        existing = list(global_candles(root, item.code))
    except Exception:
        return None, True
    if not existing:
        return None, True

    existing_by_day = {b.time.date(): b for b in existing}
    new_by_day = {b.time.date(): b for b in new_bars}
    last_local_day = max(existing_by_day)
    last_new_day = max(new_by_day)
    if last_new_day < last_local_day and not (new_by_day.keys() - existing_by_day.keys()):
        return None, False

    overlap = sorted(set(existing_by_day) & set(new_by_day))
    if not overlap:
        return None, True
    # Verify both sides of historical gaps before mixing adjusted prices.
    # Only the last local bar may be provisional.
    anchors = overlap[:-1] if last_local_day in overlap and len(overlap) > 1 else overlap
    if any(abs(existing_by_day[d].close - new_by_day[d].close) > 1 for d in anchors):
        return None, True

    # Backfill missing sessions anywhere in the overlap without rewriting older,
    # already confirmed prices. The latest local bar can still be provisional.
    merged_map = dict(existing_by_day)
    for d, bar in new_by_day.items():
        if d >= last_local_day or (d >= existing[0].time.date() and d not in merged_map):
            merged_map[d] = bar
    merged = [merged_map[d] for d in sorted(merged_map)]
    return write_bars(root, item, merged, observed_at=observed_at, received_end=new_bars[-1].end), False
