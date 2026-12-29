"""Append-only index observations for a frozen strategy ledger."""
from collections.abc import Callable
import csv
from dataclasses import dataclass
from datetime import date, timedelta
import json

from ..strategy import diagnostics
from ..market.bulk import market_snapshot
from ..market.history import History, MARKET
from .engine import digest, encode, runtime
from .evidence import run_wallet
from ..market.trading_days import calendar_flags, sessions, stamp, suspensions


_CHANGED = "前向计算期间行情输入发生变化，已放弃本批，等待下次刷新重算"


SCHEMA = """
CREATE TABLE IF NOT EXISTS benchmark_updates (
    task TEXT NOT NULL, seq INTEGER NOT NULL, entry TEXT NOT NULL, PRIMARY KEY(task, seq)
);
CREATE TABLE IF NOT EXISTS benchmark_health (task TEXT PRIMARY KEY, message TEXT NOT NULL);
"""


def summary(db, config, days, replacements=None):
    """Return the original marks separately from the latest confirmed index view."""
    task = config["task"]
    previous = digest(config)
    marks = {day["account"]["date"]: day["id"] for day in days}
    # A pre-trade index observation anchors to registration, never to a fabricated mark.
    marks[None] = previous
    updates = []
    for seq, raw in db.execute("SELECT seq,entry FROM benchmark_updates WHERE task=? ORDER BY seq", (task,)):
        if replacements:
            from .forward_recovery import project
            item = project(raw, replacements)
        else:
            item = json.loads(raw)
        stamp = item.pop("id")
        if (seq != len(updates) + 1 or previous != item["previous"] or digest(item) != stamp
                or marks.get(item["through"]) != item["mark_id"]):
            raise ValueError("指数补录记录校验失败")
        if item["through"] is None:
            dates = item["references"]
            if (not dates or min(dates) <= config["registered"][:10]
                    or (days and max(dates) >= days[0]["account"]["date"])
                    or (updates and updates[-1]["through"] is not None)):
                raise ValueError("期初停牌指数记录越出登记或首笔日账边界")
        previous = item["id"] = stamp
        updates.append(item)
    latest = days[-1].get("benchmarks", {}) if days else {}
    if updates and (not days or updates[-1]["mark_id"] == days[-1]["id"]):
        latest = updates[-1]["benchmarks"]
    health = db.execute("SELECT message FROM benchmark_health WHERE task=?", (task,)).fetchone()
    return dict(benchmarks=latest, benchmark_updates=updates, benchmark_warning=health[0] if health else "")


def _sessions(refs):
    for day, row in refs.items():
        for first in row.get("leading", ()):
            yield first["date"], first
        for gap in row.get("gap", ()):
            yield gap["date"], gap
        yield day, row
        for tail in row.get("tail", ()):
            yield tail["date"], tail


def _reference_batches(past, updates):
    """Read marks and their supplements in commit order, including pre-reopening tails."""
    supplements = {}
    for update in updates:
        supplements.setdefault(update["through"], []).append(update["references"])
    yield from supplements.get(None, ())
    for mark in past:
        day = mark["account"]["date"]
        yield {day: mark.get("references", {})}
        yield from supplements.get(day, ())


def confirmed_halts(past, updates):
    known = {day for update in updates if update["through"] is None for day in update["references"]}
    known.update(item["date"] for batch in _reference_batches(past, updates)
                 for row in batch.values() for key in ("leading", "tail") for item in row.get(key, ()))
    return known


def halt_warning(lost):
    return f"{min(lost)} 已确认停牌记录缺失或变更，保留原账目与指数点位，暂停记账"


def check_archived_halts(root, state):
    """Guard a frozen ledger before its original updater gets to append a supplement."""
    known = confirmed_halts(state["days"], state.get("benchmark_updates", ()))
    if known:
        name = state["symbol"]
        current = suspensions(root, min(known), max(known), {name}).get(name, set())
        lost = {d for d in known if stamp(d) not in current}
        if lost:
            raise ValueError(halt_warning(lost))


def _reference_history(past, updates):
    # The latest bar layout can change. A confirmed daily observation cannot.
    old, daily = {}, {}
    for batch in _reference_batches(past, updates):
        old.update(batch)
        for day, row in _sessions(batch):
            recorded = daily.setdefault(day, {})
            for level in ("market", "industry"):
                current = row[level]
                saved = recorded.get(level)
                if not saved or not saved[0]:
                    recorded[level] = current
                elif saved[0] == current[0]:
                    recorded[level] = [v if v is not None else x for v, x in zip(saved, current, strict=True)]
    return old, dict(sorted(daily.items()))


def _references(root, spec, dates, past, updates, halted=(), *, stopped_before=None):
    """Only fill unknown facts. Anchor a previous close to its actual index and market date."""
    old, prior = _reference_history(past, updates)
    leading = {d for d in halted if not dates or d < dates[0]}
    if dates:
        # The first real stock mark will carry the frozen pre-trade observations.
        old = {d: row for d, row in old.items() if d >= dates[0]}
    # On reopening the same observations move to the new bar's gap. This alone
    # is not a correction and must not create a second supplement.
    for day, row in old.items():
        if dates and day != dates[-1] and "tail" in row:
            old[day] = {k: v for k, v in row.items() if k != "tail"}
    market, industry = spec.get("market_index", MARKET), spec.get("industry_index")
    try:
        history = History(root)
        if stopped_before:
            # A stopped account can fill an observed session, never acquire a new one.
            history.sessions = set(prior)
        elif hasattr(history, "sessions"):
            history.sessions.update(prior)
        # Archived accounts keep the reference API and return formula of their evaluator.
        options = {"sessions": set(halted).union(prior)} if hasattr(history, "daily_references") else {}
        if leading:
            options["leading"] = leading
        refs = history.references(spec["symbol"], dates, market, industry, **options)
    except (OSError, ValueError, csv.Error):
        # A broken optional feed must not suppress a valid daily strategy mark.
        empty = dict(market=[market, None, None, None], industry=[industry, None, None, None])
        warning = "指数数据暂不可读，保留已确认点位，缺失项待补录"
        if not hasattr(History, "daily_references"):
            return {d: old.get(d, empty) for d in dates}, {}, warning
        from ..market.history import align_references
        daily = {d: {key: prior.get(d, empty)[key] for key in empty}
                 for d in set(dates).union(halted, prior)}
        refs = align_references(daily, dates, **({"leading": leading} if leading else {}))
        return refs, _changed(refs, old, dates), warning

    # A close can be used twice, including as the anchor of a newly appended day or sector.
    closes = {}
    previous = None
    for day, row in prior.items():
        for level in ("market", "industry"):
            code, _, close, anchor = row[level]
            if close is not None:
                closes.setdefault((day, code), close)
            if anchor is not None:
                closes.setdefault((previous, code), anchor)
        previous = day

    warning = ""
    previous = None
    for day, row in _sessions(refs):
        for level in ("market", "industry"):
            if stopped_before and day >= stopped_before:
                # A late disclosure can leave immutable marks at or beyond the stop.
                # Preserve those observations, including any missing prices or anchors.
                row[level] = prior[day][level]
                continue
            code, opening, close, anchor = row[level]
            frozen = prior.get(day, {}).get(level)
            if frozen and frozen[0] and frozen[0] != code:
                warning = warning or f"{day} 已确认的行业归属发生变化，保留原归属"
                code = frozen[0]
                opening, close = history.quotes.get((day, code), (None, None))
                anchor = history.quotes.get((previous, code), (None, None))[1]
            fixed = [code, frozen[1] if frozen and frozen[1] is not None else opening,
                     closes.get((day, code), close), closes.get((previous, code), anchor)]
            if fixed != [code, opening, close, anchor]:
                warning = warning or f"{day} {code} 已确认指数点位变更或缺失，继续使用原值"
            row[level] = fixed
        previous = day
    return refs, _changed(refs, old, dates), warning


def _changed(refs, old, dates):
    if not dates:
        return refs if refs != old else {}
    return {day: refs[day] for day in old if refs[day] != old[day]}


def _append_supplement(db, config, now, updates, mark_id, marks, refs, filled):
    if marks:
        scores = diagnostics.index_results(marks, refs)
    else:
        leading = [dict(row, date=day) for day, row in sorted(refs.items())]
        scores = diagnostics.index_results([], {}, leading=leading)
    supplement = dict(previous=updates[-1]["id"] if updates else digest(config),
                      observed=now.isoformat(), through=marks[-1]["date"] if marks else None,
                      mark_id=mark_id, references=filled, benchmarks=scores)
    supplement["id"] = digest(supplement)
    db.execute("INSERT INTO benchmark_updates VALUES(?,?,?)", (config["task"], len(updates) + 1, encode(supplement)))


def _supplement_stopped(vault, config, spec, state, stop, now):
    """Fill missing index facts only. Never read new stock bars or invoke a wallet."""
    from . import forward, integrity as oos_integrity

    available = forward._available(now)
    stop = forward.forward_listing.recheck_stopped(vault, config, spec["start"], available, now, stop)
    boundary = stop["effective"]
    if not any(entry.get("first_missing") and entry["first_missing"] < boundary
               for entry in state["benchmarks"].values()):
        return False
    task, past, updates = config["task"], state["days"], state["benchmark_updates"]
    marks = [d["account"] for d in past]
    dates = [m["date"] for m in marks]
    _, prior = _reference_history(past, updates)
    if not prior or max(prior) > available:
        return False
    halted = set(prior).difference(dates)
    def supplement():
        current = suspensions(vault.forward_source, min(prior), max(prior), {spec["symbol"]})
        lost = {d for d in halted if stamp(d) not in current.get(spec["symbol"], set())}
        if lost:
            return {}, {}, halt_warning(lost)
        refs, filled, warning = _references(vault.forward_source, spec, dates, past, updates, halted,
                                            stopped_before=boundary)
        if not dates:
            # Before the first trade each halted session has its own key.
            filled = {day: row for day, row in filled.items() if day < boundary and row != prior[day]}
        return refs, filled, warning

    refs, filled, warning = supplement()
    if not filled and warning == state["benchmark_warning"]:
        return False
    with vault._db(True) as db:
        oos_integrity.require_completed(vault, db, task)
        latest = forward.read(db, task, source=vault.forward_source, known_by=available)
        if latest.get("review_required"):
            forward.forward_listing.pin_review(db, config, latest["days"][-1] if latest["days"] else None)
            return False
        if (latest["listing_stop"] != stop or latest["days"] != past
                or latest["benchmark_updates"] != updates):
            return False
        if forward.forward_listing.recheck_stopped(vault, config, spec["start"], available, now, stop, db=db) != stop:
            # Retain the new boundary but discard the batch prepared against the old one.
            return False
        if filled:
            forward.oos_intervals.require_registry(db)
            if supplement() != (refs, filled, warning):
                raise ValueError(_CHANGED)
            mark_id = past[-1]["id"] if past else digest(config)
            _append_supplement(db, config, now, updates, mark_id, marks, refs, filled)
            forward.forward_heads.check(db, task, True)
        if warning != latest["benchmark_warning"]:
            db.execute("INSERT OR REPLACE INTO benchmark_health VALUES(?,?)", (task, warning))
    return bool(filled)


def _continuous(root, spec, context, fixed, raw, available):
    """Accept only a contiguous prefix. A late bar must never become a historical revision."""
    symbol = spec["symbol"]
    start = (date.fromisoformat(str(context[-1][0])) + timedelta(days=1)).isoformat()
    flags = calendar_flags(root)
    expected = sessions(root, flags, start, available, spec["rehearsal"], {symbol})
    halted = suspensions(root, start, available, {symbol}).get(symbol, set())
    if not halted.issubset(expected):
        raise ValueError("前向停牌记录与交易日历不一致，暂停记账")
    # Include sessions beyond the first gap, before trimming the publishable prefix.
    calendar_id = digest([expected, sorted(halted)])
    expected = [d for d in expected if d not in halted]
    last = fixed[-1][0]
    recorded = [r[0] for r in fixed[len(context):]]
    if recorded != [d for d in expected if d <= last]:
        raise ValueError("既有前向账目与交易日历不连续，保留原记录并暂停记账")
    if not raw or raw[0][0] > last or any(a[0] >= b[0] for a, b in zip(raw, raw[1:])):
        raise ValueError("前向行情缺少冻结区间或日期顺序错误，暂停记账")
    history = [r for r in raw if r[0] <= last and not (r[0] in halted and r[5] == 0)]
    if [r for r in fixed if r[0] >= raw[0][0]] != history:
        raise ValueError("已冻结行情发生修订，暂停前向记账")
    pending = {r[0]: r for r in raw if r[0] > last and not (r[0] in halted and r[5] == 0)}
    if pending.keys() - set(expected):
        raise ValueError("前向日线与交易日历或停牌记录不一致，暂停记账")
    ready, waiting = [], ""
    for d in expected:
        if d <= last:
            continue
        if d not in pending or pending[d][5] <= 0:
            day = date.fromisoformat(str(d)).isoformat()
            waiting = f"等待 {day} 有效个股日线或停牌确认，后续交易日暂缓记账"
            halted = {h for h in halted if h < d}
            break
        ready.append(pending[d])
    return ready, waiting, [date.fromisoformat(str(d)).isoformat() for d in sorted(halted)], calendar_id


def _pending(vault, spec, context, past, available, *, archived=False):
    """Read once, validate through the first bad observation, and bind those same events to execution."""
    from . import forward

    with market_snapshot(vault.forward_source):
        raw = forward._source(vault, spec, available)
        fixed = context + (past[0]["warm"] if past else []) + [d["raw"] for d in past]
        ready, waiting, halted, calendar_id = _continuous(vault.forward_source, spec, context, fixed, raw, available)
        actions = None
        if hasattr(forward, "input_id"):
            actions = forward._actions(vault.forward_source, spec, fixed + ready)
            if ready and hasattr(forward, "forward_prefix"):
                accepted, issue = forward.forward_prefix(spec["symbol"], fixed[-1], ready, actions)
                if issue:
                    if archived:
                        raise ValueError(issue)
                    waiting = issue
                    # Do not advance index coverage across an invalid stock observation.
                    rejected = ready[len(accepted)][0]
                    halted = [d for d in halted if stamp(d) < rejected]
                    ready = accepted
    if archived:
        return dict(source_id=digest(raw), calendar_id=calendar_id, end=available,
                    actions=actions, through=(fixed + ready)[-1][0],
                    halted=halted, dates=[row[0] for row in fixed + ready])
    return ready, waiting, halted, actions, digest([raw, calendar_id, actions])


def check_archived_feed(vault, task, spec, *, observed=None):
    """An old updater cannot trim its own batch. Stop it before it writes a bad bar."""
    from . import forward

    observed = observed or forward._now()
    available = forward._available(observed)
    with vault._db() as db:
        db.execute("BEGIN")
        state = forward.read(db, task, source=vault.forward_source, known_by=available)
        if not state["registered"]:
            return
        config, context = map(json.loads, db.execute(
            "SELECT config,context FROM registrations WHERE task=?", (task,)).fetchone())
    if state.get("review_required"):
        forward.forward_listing.block_advance(vault, state)
    if state.get("listing_stop") or available <= state["registered"][:10]:
        return
    spec = dict(spec, start=state.get("warmup_start", spec["start"]))
    if state.get("listing_pending") or forward.forward_listing.transition(
            vault.forward_source, config, spec["start"], available):
        # The original wallet may simulate the prefix, but cannot write across a listing boundary.
        return dict(observed=observed.isoformat(), operator_ledger=True)
    check_archived_halts(vault.forward_source, state)
    guard = _pending(vault, spec, context, state["days"], available, archived=True)
    boundary = config["registered"][:10]
    first = next((d for d in guard.pop("dates") if d > stamp(boundary)), None)
    leading = any(day > boundary and (first is None or stamp(day) < first) for day in guard.pop("halted"))
    return dict(guard, observed=observed.isoformat(), operator_ledger=leading)


def _registration(vault, task, available, bound_runtime):
    """Read and verify the registration and its ledger in one database snapshot."""
    from . import forward, integrity as oos_integrity

    with vault._db() as db:
        db.execute("BEGIN")
        state = forward.read(db, task, source=vault.forward_source, known_by=available)
        if state["registered"]:
            oos_integrity.require_completed(vault, db, task)
        if state.get("invalid_days") and not state.get("review_required"):
            raise ValueError(state["warning"])
        if not state["registered"] or (not state.get("review_required") and available <= state["registered"][:10]):
            return None
        config, context = map(json.loads, db.execute(
            "SELECT config,context FROM registrations WHERE task=?", (task,)).fetchone())
        manifest = json.loads(db.execute("SELECT manifest FROM tasks WHERE id=?", (task,)).fetchone()[0])
    if state.get("review_required"):
        forward.forward_listing.block_advance(vault, state)
    spec, candidate = manifest["spec"], manifest["candidate"]
    if (digest(manifest) != config["manifest_id"] or digest(context) != config["source_id"]
            or candidate["runtime"] != (bound_runtime or runtime())):
        raise ValueError("冻结清单、策略环境或历史行情不一致，暂停前向记账")
    if "warmup_start" in config:
        spec = dict(spec, start=config["warmup_start"])
    return state, config, context, spec, candidate


@dataclass(frozen=True)
class _WalletInputs:
    warm: list
    new: list
    rows: list
    start: int
    execution: dict
    input_id: Callable
    prices: list | None


def _wallet_inputs(root, spec, config, context, past, ready, actions, available, bound_runtime):
    """Bind the raw, adjusted and previously recorded prefixes before simulation."""
    from . import forward

    # Registration-day close can arrive after registration. It only warms the first signal.
    boundary = stamp(config["registered"][:10])
    if past:
        warm = past[0]["warm"]
        new = ready
    else:
        warm = [r for r in ready if r[0] <= boundary]
        new = [r for r in ready if r[0] > boundary]
    available_int = stamp(available)
    if any(r[0] <= boundary or r[0] > available_int for r in new):
        raise ValueError("前向候选日线越出有效已收盘边界，暂停记账")
    all_raw = context + warm + [d["raw"] for d in past] + new
    actions = [e for e in (actions or ()) if e[0] <= all_raw[-1][0]]
    rows = forward._adjust(root, spec, all_raw, actions)
    execution = dict(raw=all_raw, actions=actions)

    def input_id(prefix):
        return forward.input_id(prefix, actions)

    if input_id(rows[:len(context)]) != config["context_id"]:
        raise ValueError("预热复权发生修订，暂停前向记账")
    start = len(context) + len(warm)
    if past and input_id(rows[:start + len(past)]) != past[-1]["input_id"]:
        raise ValueError("已记账日期复权发生修订，暂停前向记账")
    prices = forward.forward_recovery.references_for_marks(all_raw, start + len(past), actions) if new else None
    return _WalletInputs(warm, new, rows, start, execution, input_id, prices)


def _stage_marks(run, config, candidate, past, batch, refs, now):
    """Validate the complete wallet reply and build the chain without writing it."""
    accounts = [d["account"] for d in past]
    marks = accounts
    if batch.new:
        marks = run_wallet(run, config, candidate, batch.rows, batch.start, **batch.execution)
        if len(marks) != len(past) + len(batch.new) or marks[:len(past)] != accounts:
            raise ValueError("前向复算与已记账结果不一致")
    prev_id = past[-1]["id"] if past else digest(config)
    staged = []
    for idx, bar_raw in enumerate(batch.new):
        account = marks[len(past) + idx]
        day_str = account["date"]
        if stamp(day_str) != bar_raw[0]:
            raise ValueError("前向复算日期与原始日线不一致")
        prefix_len = batch.start + len(past) + idx + 1
        lag_days = (now.date() - date.fromisoformat(day_str)).days
        entry = dict(
            previous=prev_id,
            observed=now.isoformat(),
            lag_days=lag_days,
            raw=bar_raw,
            warm=batch.warm if (not past and idx == 0) else [],
            input_id=batch.input_id(batch.rows[:prefix_len]),
            references=refs[day_str],
            benchmarks=diagnostics.index_results(marks[:len(past) + idx + 1], refs),
            account=account,
        )
        if batch.prices is not None:
            entry["price_reference"] = batch.prices[idx]
        entry["id"] = digest(entry)
        prev_id = entry["id"]
        staged.append((day_str, entry))
    return staged, marks, prev_id


def advance(vault, task, run, *, now=None, bound_runtime=None):
    from . import forward, integrity as oos_integrity

    now = now or forward._now()
    available = forward._available(now)
    registration = _registration(vault, task, available, bound_runtime)
    if registration is None:
        return False
    state, config, context, spec, candidate = registration
    past = state["days"]
    listing = forward.forward_listing
    observed_end = available
    through = past[-1]["account"]["date"] if past else config["registered"][:10]
    limit = state.get("listing_stop") or state.get("listing_pending")
    if not state.get("listing_stop"):
        limit = listing.observe(vault, config, spec["start"], observed_end, now, through)
    if limit:
        if not limit.get("pending"):
            return _supplement_stopped(vault, config, spec, state, limit, now)
        available = min(observed_end, limit["catchup_through"])
    ready, waiting, halted, actions, feed_id = _pending(vault, spec, context, past, available)
    halted = [day for day in halted if day > config["registered"][:10]]
    updates = state["benchmark_updates"]
    lost = confirmed_halts(past, updates).difference(halted)
    if lost:
        # A disappearing suspension cannot turn into a newly tradable day or
        # retract an already observed close. Only publish a health warning.
        waiting = halt_warning(lost)
        ready = []
    batch = _wallet_inputs(vault.forward_source, spec, config, context, past, ready, actions, available, bound_runtime)
    dates = [date.fromisoformat(str(row[0])).isoformat() for row in batch.rows[batch.start:]]
    if lost:
        refs, filled, warning = {}, {}, waiting
    else:
        refs, filled, warning = _references(vault.forward_source, spec, dates, past, updates, halted)
    if not limit and not batch.new and not filled and warning == state["benchmark_warning"] and waiting == state["warning"]:
        return False
    staged, marks, prev_id = _stage_marks(run, config, candidate, past, batch, refs, now)
    with vault._db(True) as db:
        # A backup can have been restored while the isolated wallet was running.
        oos_integrity.require_completed(vault, db, task)
        counts = db.execute("""SELECT (SELECT COUNT(*) FROM marks WHERE task=?),
                                     (SELECT COUNT(*) FROM benchmark_updates WHERE task=?)""",
                            (task, task)).fetchone()
        if tuple(counts) != (len(past), len(updates)):
            return False
        last = past[-1] if past else None
        if listing.requires_review(db, config, last, limit, vault.forward_source, observed_end,
                                   check_marks=bool(state.get("recovery"))):
            listing.pin_review(db, config, last)
            return False
        if listing.observe(vault, config, spec["start"], observed_end, now, through, db=db) != limit:
            # A new event arrived during simulation. Discard the stale batch and retry with the pinned limit.
            return False
        if staged or filled or limit:
            forward.oos_intervals.require_registry(db)
        # SQLite serializes ledger writers, but the independent market feed can change
        # while the wallet runs. Re-read the same bounded batch before publishing anything.
        if staged or filled or limit:
            if _pending(vault, spec, context, past, available)[-1] != feed_id:
                raise ValueError(_CHANGED)
            if not lost and _references(vault.forward_source, spec, dates, past, updates, halted) != (
                    refs, filled, warning):
                raise ValueError(_CHANGED)
        if waiting != state["warning"] or limit:
            db.execute("INSERT OR REPLACE INTO forward_health VALUES(?,?)", (task, waiting))
        for day_str, entry in staged:
            forward._reserve(db, spec, day_str, day_str)
            db.execute("INSERT INTO marks VALUES(?,?,?)", (task, day_str, encode(entry)))
        if filled:
            _append_supplement(db, config, now, updates, prev_id, marks, refs, filled)
        if warning != state["benchmark_warning"]:
            db.execute("INSERT OR REPLACE INTO benchmark_health VALUES(?,?)", (task, warning))
        if limit and not waiting and available == limit["catchup_through"]:
            listing.complete(db, task, limit)
        forward.forward_heads.check(db, task, True)
    return bool(staged or filled)
