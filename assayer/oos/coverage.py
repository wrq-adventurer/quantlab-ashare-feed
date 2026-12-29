"""Operator-side calendar checks. Blind identities and post-cutoff sessions stay sealed."""
from datetime import date

from ..market import corporate_actions
from ..strategy import nautilus_ashare as engine
from ..market.trading_days import calendar_flags, sessions, stamp, suspensions


def freeze_calendar(history, spec, study, hidden):
    root = history.root
    public = {spec["symbol"], spec["peer"]}
    blind = set(hidden["blind"])
    symbols = public | blind
    flags = history.calendar if history.has_calendar else None
    days = sessions(root, flags, spec["start"], spec["end"], spec["rehearsal"], symbols)
    cutoff = stamp(spec["cutoff"])
    before = [d for d in days if d <= cutoff]
    after = [d for d in days if d > cutoff]
    if len(after) < 2:
        raise ValueError("终测期间交易日不足")
    halted = suspensions(root, spec["start"], spec["end"], symbols)
    if any(not dates.issubset(days) for dates in halted.values()):
        raise ValueError("停牌日不在交易日历内")

    def calendar(names, dates):
        return dict(source="pack" if flags is None else "calendar", sessions=dates,
                    suspended={k: sorted(v.intersection(dates)) for k, v in halted.items() if k in names})

    # Only a known listing event can excuse missing days at the start of a study.
    def warmup(names):
        result = calendar(names, before)
        result["listed"] = {}
        for name in names:
            effective, state = history.listing(name, spec["cutoff"])
            if state == "list":
                result["listed"][name] = stamp(effective)
        return result

    study["calendar"] = warmup(public)
    hidden["warmup"] = warmup(blind)
    hidden["calendar"] = calendar(blind | {spec["symbol"]}, after)
    hidden["delisted"] = {}
    hidden["relisted"] = {}
    hidden["final_listed"] = {}
    for symbol in blind | {spec["symbol"]}:
        # Reconstruct the listing in force at cutoff using only disclosures by end.
        # Never feed these corrections back into the public study.
        effective, state = history.listing(symbol, spec["cutoff"], known_by=spec["end"])
        if state == "list":
            hidden["final_listed"][symbol] = stamp(effective)
            if symbol in blind:
                hidden["warmup"]["listed"][symbol] = stamp(effective)
        change = ((effective, state) if state == "delist" else
                  history.listing_boundary(symbol, spec["cutoff"], spec["end"]))
        if change:
            stop, kind = change
            hidden["delisted" if kind == "delist" else "relisted"][symbol] = stop
            if symbol == spec["symbol"]:
                # Scoring ends at the first break. Registration needs the last known cycle.
                hidden["forward_listing"] = list(history.listing(symbol, spec["end"]))
            rows = hidden["main"] if symbol == spec["symbol"] else hidden["blind"][symbol]
            rows[:] = [r for r in rows if r[0] < stamp(stop)]
    spec["study_coverage"] = require_study(spec, study)


def _expected_sessions(calendar, symbol, stop=None):
    listed = calendar.get("listed", {}).get(symbol, 0)
    sessions = {d for d in calendar["sessions"] if d >= listed and (not stop or d < stamp(stop))}
    suspended = sessions.intersection(calendar["suspended"].get(symbol, ()))
    return sessions - suspended, suspended


def _compare(calendar, symbol, scored, period, stop=None):
    expected, suspended = _expected_sessions(calendar, symbol, stop)
    actual = {r[0] for r in scored if r[5] > 0}
    missing, extra = expected - actual, actual - expected
    out = dict(source=calendar["source"], sessions=len(expected) + len(suspended), suspended=len(suspended),
               expected=len(expected), actual=len(actual), missing=len(missing), unexpected=len(extra),
               coverage_pct=100 * len(expected & actual) / len(expected) if expected else None)
    if missing:
        out["first_missing"] = date.fromisoformat(str(min(missing))).isoformat()
        out["error"] = f"{period}缺失 {len(missing)} 个交易日，首个缺失日 {out['first_missing']}"
    elif extra or len(actual) != len(scored) or any(a[0] >= b[0] for a, b in zip(scored, scored[1:])):
        out["error"] = f"{period}日线与交易日历、停牌记录或日期顺序不符"
    elif len(actual) < 2:
        out["error"] = f"{period}交易日不足"
    return out


def require_study(spec, study):
    calendar = study.get("calendar")
    if not calendar or not calendar["sessions"] or calendar["sessions"][-1] > stamp(spec["cutoff"]):
        raise ValueError("研究快照缺少有效交易日历，无法确认完整验证")
    results = {}
    dev_end = stamp(spec["dev_end"])
    for key, label in (("main", "主标的"), ("peer", "公开对照")):
        check = _compare(calendar, spec["symbol" if key == "main" else "peer"], study[key], "研究期")
        if "error" in check:
            raise ValueError(label + check["error"])
        check["validation_bars"] = sum(r[0] > dev_end for r in study[key])
        results[key] = check
    return results


def listing_stop(hidden, symbol):
    return hidden.get("delisted", {}).get(symbol) or hidden.get("relisted", {}).get(symbol)


def sealed_listing(hidden, symbol):
    """Last verified event for the primary. Older snapshots kept only the first break."""
    if "forward_listing" in hidden:
        effective, kind = hidden["forward_listing"]
        # Older snapshots may retain a conflicting list as the last disclosure.
        stop = hidden.get("delisted", {}).get(symbol)
        if stop and (not effective or effective <= stop):
            return stop, "delist"
        return effective, kind
    stop = listing_stop(hidden, symbol)
    if stop:
        return stop, "delist" if symbol in hidden["delisted"] else "list"
    listed = hidden.get("final_listed", {}).get(symbol)
    return (date.fromisoformat(str(listed)).isoformat(), "list") if listed else (None, None)


def coverage(spec, hidden, symbol):
    calendar = hidden.get("calendar")
    if not calendar:
        raise ValueError("任务缺少封存交易日历，无法确认终测覆盖")
    cutoff = stamp(spec["cutoff"])
    rows = hidden["main"] if symbol == spec["symbol"] else [
        r for r in hidden["blind"][symbol] if r[0] > cutoff]
    stop = listing_stop(hidden, symbol)
    result = _compare(calendar, symbol, rows, "终测", stop)
    listed = hidden.get("final_listed", {}).get(symbol)
    if listed:
        result["listed_on"] = date.fromisoformat(str(listed)).isoformat()
    if stop:
        result["delisted_on" if symbol in hidden["delisted"] else "relisted_on"] = stop
        if stamp(stop) <= cutoff:
            result["error"] = "截至研究截止日已退市，原上市轮次不可计分"
    return result


def blind_warmup(hidden, name, rows):
    return _compare(hidden["warmup"], name, rows, "盲测预热期")


def primary_warmup(spec, study, hidden, min_bars):
    symbol = spec["symbol"]
    if "final_listed" not in hidden:
        raise ValueError("旧快照缺少终测上市轮次检查")
    listed = hidden["final_listed"].get(symbol, 0)
    rows = [r for r in study["main"] if r[0] >= listed]
    if len(rows) < min_bars:
        raise ValueError("终测上市轮次预热不足，未消耗终测资格")
    return rows, [e for e in study["actions"][symbol] if e[0] >= listed]


def require_primary(spec, hidden):
    result = coverage(spec, hidden, spec["symbol"])
    if "error" in result:
        raise ValueError("主标的" + result["error"])
    return result


class _InvalidBar(ValueError):
    def __init__(self, index, reason):
        super().__init__(reason)
        self.index = index


def _check_feed(symbol, rows, events, first, last, *, prior=None, reset_on=()):
    """Check exchange units and ex-date chains without running a rule or creating a wallet."""
    rate = engine.limit_pct(symbol)
    dates = [r[0] for r in rows if r[5] > 0]
    schedule = corporate_actions.schedule(dates, events)
    previous_day, traded = first - 1, 0
    for i, row in enumerate(rows):
        try:
            day, opening, high, low, close, volume = row
            if (not all(type(x) is int for x in row) or not previous_day < day <= last or volume < 0):
                raise ValueError("原价日线无效")
            date.fromisoformat(str(day))
            previous_day = day
            if day in reset_on:
                prior = None
            if volume and prior is not None and traded in schedule:
                terms = schedule[traded]
                corporate_actions.factors(prior, terms)
                prior = corporate_actions.reference(prior, terms)
            engine.trading_band(prior if volume else None, rate, opening / 100, high / 100, low / 100, close / 100)
            if volume:
                prior = close / 100
                traded += 1
        except (ArithmeticError, ValueError, TypeError) as exc:
            raise _InvalidBar(i, str(exc)) from None


def forward_prefix(symbol, anchor, rows, events):
    """Return only the usable prefix. The first ex-date can fall during a suspension."""
    try:
        _check_feed(symbol, rows, [e for e in events if e[0] > anchor[0]],
                    anchor[0] + 1, rows[-1][0], prior=anchor[4] / 100)
    except _InvalidBar as exc:
        day = date.fromisoformat(str(rows[exc.index][0])).isoformat()
        return rows[:exc.index], f"{day} {exc}，该日及后续交易日暂缓记账"
    return rows, ""


def require_forward_warmup(root, spec, end, rows, events):
    """Use the declared listing boundary, never the first or last observed bar."""
    name, start = spec["symbol"], spec["start"]
    flags = calendar_flags(root)
    days = sessions(root, flags, start, end, spec["rehearsal"], {name})
    halted = suspensions(root, start, end, {name})
    if not halted.get(name, set()).issubset(days):
        raise ValueError("前向预热停牌记录与交易日历不一致")
    calendar = dict(source="calendar" if flags is not None else "pack", sessions=days, suspended=halted)
    check = _compare(calendar, name, rows, "前向预热期")
    if "error" in check:
        raise ValueError(check["error"])
    _check_feed(name, rows, events, stamp(start), stamp(end))
    return check


def _blind_restarts(hidden, symbol, rows):
    """A missing expected close breaks the price chain. A confirmed suspension does not."""
    stop = listing_stop(hidden, symbol)
    warm, _ = _expected_sessions(hidden["warmup"], symbol, stop)
    scored, _ = _expected_sessions(hidden["calendar"], symbol, stop)
    expected = sorted(warm | scored)
    actual = {row[0] for row in rows if row[5] > 0}
    return {day for previous, day in zip(expected, expected[1:]) if previous not in actual and day in actual}


def preflight_inputs(spec, study, hidden):
    """Check only frozen data. Never identify a blind member or expose a sealed date."""
    if "relisted" not in hidden or "final_listed" not in hidden:
        raise ValueError("旧快照未记录终测上市轮次检查，无法确认原轮次边界，未消耗终测资格")
    try:
        first, cutoff, end = map(stamp, (spec["start"], spec["cutoff"], spec["end"]))
        main, peer = spec["symbol"], spec["peer"]
        public, sealed = study["actions"], hidden["actions"]
        if (set(public) != {main, peer} or set(sealed) != {main, *hidden["blind"]}
                or any(not first <= e[0] <= cutoff for events in public.values() for e in events)
                or any(not cutoff < e[0] <= end for e in sealed[main])
                or any(not first <= e[0] <= end for name in hidden["blind"] for e in sealed[name])):
            raise ValueError("公司行动与封存区间不符")
        # An ex-date chain can straddle the cutoff while the stock is suspended.
        rows, actions = primary_warmup(spec, study, hidden, 0)
        if len(rows) != len(study["main"]):
            _check_feed(main, study["main"], public[main], first, cutoff)
        _check_feed(main, rows + hidden["main"], actions + sealed[main], first, end)
        _check_feed(peer, study["peer"], public[peer], first, cutoff)
        for name, rows in hidden["blind"].items():
            since = hidden["final_listed"].get(name, 0)
            current = [r for r in rows if r[0] >= since]
            # Check every continuous segment. Coverage still disqualifies this member at scoring.
            _check_feed(name, current, sealed[name], first, end,
                        reset_on=_blind_restarts(hidden, name, current))
    except (ValueError, TypeError, KeyError, IndexError, ArithmeticError):
        raise ValueError("原始行情或公司行动预检失败，请由评估端核对封存数据") from None
