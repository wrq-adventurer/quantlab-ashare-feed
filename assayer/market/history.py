"""Dated local A-share membership events and price-index references. No live directory lookups."""
from datetime import date, timedelta
from math import isfinite
from pathlib import Path

from . import bulk
from .stocks import is_stock
from .trading_days import calendar_flags, iso_day as _date, records as _records, stamp, suspensions

MARKET = "000300.SH"


def _identifier(value):
    if not value or len(value) > 60 or not value.isprintable():
        raise ValueError("指数标识不能为空，且最多 60 个字符")
    return value


def archived_bars(root, symbol, start, end):
    """Raw OHLCV for a security no longer distributed in the current daily pack."""
    if not is_stock(symbol):
        raise ValueError("归档股票代码无效")
    path = Path(root) / "market" / "ashares" / "archive" / (symbol + ".csv")
    if not path.exists():
        return None
    rows = []
    for day, o, h, low, c, vol in _records(path, "date,open,high,low,close,volume"):
        if not start <= _date(day) <= end:
            continue
        stamp = int(day.replace("-", ""))
        prices = [float(x) * 100 for x in (o, h, low, c)]
        if (not all(isfinite(x) and x >= 1 and abs(x - round(x)) < 1e-6 for x in prices)
                or min(prices) != prices[2] or max(prices) != prices[1] or int(vol) < 0
                or rows and stamp <= rows[-1][0]):
            raise ValueError("历史归档行情的日序、价格或成交量无效")
        rows.append([stamp, *map(round, prices), int(vol)])
    return rows


def align_references(rows, dates, *, leading=()):
    """Only explicitly scored suspensions may precede the first stock bar."""
    dates = list(dates)
    if not dates:
        return {day: rows[day] for day in sorted(leading)}
    traded = set(dates)
    result, gap = {}, []
    for day in sorted(rows.keys() | traded):
        if day < dates[0]:
            continue
        row = rows.get(day, {})
        if day not in traded:
            gap.append(dict(row, date=day))
            continue
        result[day] = dict(row)
        if gap:
            result[day]["gap"] = gap
            gap = []
    if gap:
        result[dates[-1]]["tail"] = gap
    if leading:
        result[dates[0]]["leading"] = [dict(rows[day], date=day) for day in sorted(leading)]
    return result


def _open_days(root, start, end):
    """Fill gaps in local calendar coverage independently of the delivered prices."""
    flags = (calendar_flags(root) or {}) if root else {}
    count = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    known = {day: opened for day, opened in flags.items() if start <= day <= end}
    opened = {stamp(day) for day, flag in known.items() if flag}
    if len(known) < count:
        try:
            import exchange_calendars
            calendar = exchange_calendars.get_calendar("XSHG")
            for session in calendar.sessions_in_range(start, end):
                day = session.date().isoformat()
                if day not in known:
                    opened.add(stamp(day))
        except (ImportError, ValueError) as exc:
            raise ValueError(f"无法确认 {start} 至 {end} 的交易日，请提供完整 calendar.csv") from exc
    return opened


class SessionCheck:
    """Per-security coverage for an exclusive baseline and an inclusive final date."""
    def __init__(self, root, after, latest, codes, *, strict=None):
        start = (date.fromisoformat(after) + timedelta(days=1)).isoformat()
        self.days = _open_days(root, start, latest)
        self.after, self.latest = stamp(after), latest
        self.halted = suspensions(root, start, latest, codes) if root else {}
        self.history = History(root, prices=False) if root else None
        folder = Path(root) / "market" / "ashares" if root else None
        if strict is None:
            self.strict = bool(folder and ((folder / "suspensions.csv").is_file() or (folder / "universe.csv").is_file()))
        else:
            self.strict = bool(strict)

    def check(self, code, rows):
        halted = self.halted.get(code, set())
        expected = self.days
        if self.history and code in self.history.events:
            events = tuple(self.history._listing_events(code, self.latest, self.latest))
            if events:
                expected = set()
                for day in self.days:
                    _, state = self.history.listing(code, bulk.day_string(day), known_by=self.latest)
                    if state == "list" or (state is None and events[0][1] == "delist"):
                        expected.add(day)
        observed = set()
        if rows is not None:
            rows = rows[rows[:, 0].searchsorted(self.after, side="right"):]
            observed = set(rows[:, 0].tolist())
            for day in halted & observed:
                if rows[rows[:, 0].searchsorted(day), 5]:
                    raise ValueError(f"{code} 在 {bulk.day_string(day)} 的成交与停牌记录冲突")
        unexpected = observed - expected
        if unexpected:
            raise ValueError(f"{code} 在 {bulk.day_string(min(unexpected))} 的行情与交易日历或上市范围冲突")
        if self.strict:
            missing = expected - observed - halted
            if missing:
                raise ValueError(f"{code} 缺少 {bulk.day_string(min(missing))} 行情，请核对日线、停牌或上市记录")


class History:
    """Effective dates govern membership. Observation dates govern what was knowable."""

    def __init__(self, root, *, prices=True):
        self.root = Path(root)
        folder = self.root / "market" / "ashares"
        events = folder / "universe.csv"
        quotes = folder / "benchmarks.csv"
        self.events = {}
        self.quotes = {}
        self.calendar = calendar_flags(self.root) if prices else None
        self.has_calendar = self.calendar is not None
        self.calendar = self.calendar or {}
        if events.exists():
            seen = set()
            for symbol, effective, known, kind, value in _records(
                    events, "symbol,effective,known_at,event,value"):
                if not is_stock(symbol) or kind not in ("list", "delist", "join", "leave", "industry"):
                    raise ValueError("股票池代码或事件类型无效")
                if kind in ("join", "leave", "industry"):
                    _identifier(value)
                elif value:
                    raise ValueError("上市与退市事件的 value 应为空")
                category = ("listing" if kind in ("list", "delist") else
                            "industry" if kind == "industry" else "index:" + value)
                key = symbol, _date(effective), _date(known), category
                if key in seen:
                    raise ValueError("同一股票存在重复或冲突的历史事件")
                seen.add(key)
                self.events.setdefault(symbol, []).append((effective, known, kind, value))
            if not self.events:
                raise ValueError("历史股票池文件为空")
            for changes in self.events.values():
                changes.sort()
        if prices and quotes.exists():
            for day, code, opening, close in _records(quotes, "date,code,open,close"):
                key = _date(day), _identifier(code)
                values = [float(opening), float(close)]
                if key in self.quotes or not all(isfinite(x) and x > 0 for x in values):
                    raise ValueError("指数日线有重复或无效点位")
                self.quotes[key] = values
        # Outside an explicit calendar's span, use observed index sessions, never future quotes.
        self.sessions = {d for d, _ in self.quotes if d not in self.calendar}
        self.sessions.update(d for d, opened in self.calendar.items() if opened)

    def _listing_events(self, symbol, day, horizon, at_open=False):
        """Resolve only visible notices. A listing must be strictly later than a delisting."""
        for effective, known, kind, _ in self.events.get(symbol, ()):
            if effective > day:
                break
            if kind in ("list", "delist") and (known < horizon or (known == horizon and not at_open)):
                yield effective, kind

    def listing(self, symbol, day, *, at_open=False, known_by=None):
        """Separate the effective day from the disclosure horizon for sealed reviews."""
        events = self._listing_events(symbol, day, known_by or day, at_open)
        return max(events, key=lambda event: (event[0], event[1] == "delist"), default=(None, None))

    def listing_boundary(self, symbol, after, as_of, *, known_by=None):
        """First observable break in a listing, including an unpaired new listing."""
        events = self._listing_events(symbol, as_of, known_by or as_of)
        return min((e for e in events if e[0] > after),
                   key=lambda event: (event[0], event[1] != "delist"), default=None)

    def active_start(self, symbol, start, as_of):
        """Never take warm-up bars from an earlier listing of the same code."""
        effective, state = self.listing(symbol, as_of)
        if state == "delist":
            raise ValueError("截止日标的已退市，缺少已生效且已知的重新上市记录")
        return max(start, effective) if effective else start

    def require_single_listing(self, symbol, first, end):
        """One ordinary wallet, including its indicator history, must stay in one listing."""
        effective, kind = self.listing(symbol, first, known_by=end)
        change = self.listing_boundary(symbol, first, end)
        if kind == "delist" or change:
            day = effective if kind == "delist" else change[0]
            raise ValueError(f"{day} 存在退市或重新上市记录，请选择同一上市轮次内的回测区间。")
        return effective

    def _industry(self, symbol, day):
        since, state = self.listing(symbol, day, at_open=True)
        if state == "delist":
            return None
        for effective, known, kind, value in reversed(self.events.get(symbol, ())):
            if since and effective < since:
                break
            if kind == "industry" and effective <= day and known < day:
                return value
        return None

    def members(self, as_of, index=None):
        _date(as_of)
        if not self.events:
            if index:
                raise ValueError("按指数筛选必须提供 universe.csv 历史成分事件")
            feeds = bulk.installed(self.root)[1].get("feeds", {})
            return sorted(k for k, m in feeds.items() if is_stock(k) and m["start"] <= as_of)
        selected = []
        for symbol, changes in self.events.items():
            since, state = self.listing(symbol, as_of)
            if state != "list":
                continue
            if not index or next((kind == "join" for effective, known, kind, value in reversed(changes)
                                  if since <= effective <= as_of and known <= as_of
                                  and kind in ("join", "leave") and value == index), False):
                selected.append(symbol)
        return sorted(selected)

    def snapshot(self, as_of, index=None):
        from ..strategy.diagnostics import fingerprint
        members = self.members(as_of, index)
        return dict(as_of=as_of, index=index, source="events" if self.events else "coverage",
                    count=len(members), pool_id=fingerprint(members), members=members)

    def references(self, symbol, dates, market=MARKET, industry=None, *, sessions=(), leading=()):
        """Only explicitly requested sessions may extend beyond the last observed stock bar."""
        dates = list(dates)
        if not dates and not leading:
            return {}
        timeline = set(dates).union(leading)
        if dates:
            timeline.update(d for d in self.sessions if dates[0] <= d <= dates[-1])
            timeline.update(d for d in sessions if d >= dates[0])
        rows = self.daily_references(symbol, sorted(timeline), market, industry)
        return align_references(rows, dates, leading=leading)

    def daily_references(self, symbol, sessions, market=MARKET, industry=None):
        """One independent observation per ordered market session, even without a stock bar."""
        previous = None
        result = {}
        market = _identifier(market)
        if industry:
            _identifier(industry)
        for day in sessions:
            # Today's close disclosures cannot select the sector for today's return.
            sector = industry or self._industry(symbol, day)
            row = {}
            for level, code in (("market", market), ("industry", sector)):
                quote = self.quotes.get((day, code))
                prior = self.quotes.get((previous, code))
                row[level] = [code, quote[0] if quote else None, quote[1] if quote else None,
                              prior[1] if prior else None]
            result[day] = row
            previous = day
        return result
