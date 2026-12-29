"""Forward-only paper accounts for frozen, closed evaluations. All clocks are operator-side."""
from datetime import datetime, timedelta
import json

import numpy as np

from ..market import adjust
from ..strategy import diagnostics, nautilus_ashare as engine
from . import forward_heads, forward_ledger, forward_listing, forward_recovery, intervals as oos_intervals
from ..strategy.rules import parse_plan
from ..market.bulk import market_snapshot
from ..market.history import History
from .coverage import forward_prefix, require_forward_warmup
from .engine import _frame, _series, digest, encode, runtime
from ..market.series import CST, cn_metadata
from ..market.trading_days import suspensions

REFRESH_ERROR = "前向刷新暂停，"

SCHEMA = forward_ledger.SCHEMA + forward_listing.SCHEMA + forward_recovery.SCHEMA + """
CREATE TABLE IF NOT EXISTS registrations (
    task TEXT PRIMARY KEY, config TEXT NOT NULL, context TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS marks (
    task TEXT NOT NULL, day TEXT NOT NULL, entry TEXT NOT NULL, PRIMARY KEY(task, day)
);
CREATE TABLE IF NOT EXISTS forward_health (task TEXT PRIMARY KEY, message TEXT NOT NULL);
"""
for table in ("registrations", "marks", "benchmark_updates", "forward_recoveries", "listing_stops",
              "listing_revisions"):
    for operation in ("UPDATE", "DELETE"):
        SCHEMA += f"""CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation}
                      BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT, 'append only'); END;
                  """


def _now():
    return datetime.now(CST)


def _available(now):
    return (now.date() - timedelta(days=now.hour < 15)).isoformat()


def _source(vault, spec, end):
    root = vault.forward_source
    meta = cn_metadata(root, spec["symbol"]).get("1d")
    if not meta or spec["adjust"] == "hfq" and ("source" not in meta or not adjust.has_adjustments(root)):
        raise ValueError("请核对评估端前向日线和复权因子包")
    raw = _series(root, spec["symbol"], spec["start"], end, "none")
    halted = suspensions(root, spec["start"], end, {spec["symbol"]}).get(spec["symbol"], set())
    if any(r[0] in halted and r[5] != 0 for r in raw):
        raise ValueError("个股日线与停牌记录冲突，暂停记账")
    return [r for r in raw if r[0] not in halted]


def _actions(root, spec, rows):
    return [e for e in adjust.stock_events(root, spec["symbol"]) if rows[0][0] <= e[0] <= rows[-1][0]]


def input_id(rows, actions):
    return digest([rows, [e for e in actions if e[0] <= rows[-1][0]]])


def _adjust(root, spec, rows, actions=None):
    if spec["adjust"] == "none":
        return rows
    events = _actions(root, spec, rows) if actions is None else actions
    return adjust.apply_rows(np.array(rows, dtype=np.int64), events, "hfq", anchor_day=rows[-1][0]).tolist()


def _reserve(db, spec, start, end):
    if db.execute("""SELECT 1 FROM intervals i JOIN tasks t ON t.id=i.task WHERE symbol=?
                     AND hi>=? AND lo<=? AND role IN ('blind','final') AND t.phase!='closed'""",
                  (spec["symbol"], start, end)).fetchone():
        raise ValueError("前向行情与尚未结案的预留区间重叠")
    db.execute("INSERT INTO intervals VALUES(?,?,?,'forward',?)", (spec["symbol"], start, end, spec["task"]))


def registration_inputs(vault, spec, sealed, end):
    """Check the whole observable window before any account or interval is written."""
    if end < spec["end"]:
        raise ValueError("终测截止日尚未过去")
    history = History(vault.forward_source, prices=False)
    live = history.listing(spec["symbol"], end)
    start = forward_listing.registration_start(spec["start"], sealed, live)
    spec = dict(spec, start=start)
    with market_snapshot(vault.forward_source):
        raw = _source(vault, spec, end)
        if not raw:
            raise ValueError("前向预热缺少有效日线")
        events = _actions(vault.forward_source, spec, raw)
    coverage = require_forward_warmup(vault.forward_source, spec, end, raw, events)
    coverage["sealed_listing"] = list(sealed)
    if live[1] == "list" and (not sealed[0] or live[0] >= sealed[0]):
        coverage["listed_on"] = live[0]
    return start, raw, events, coverage


def register(vault, task):
    from .integrity import require_completed

    with vault._db(True) as db:
        sealed = require_completed(vault, db, task)
        if db.execute("SELECT 1 FROM registrations WHERE task=?", (task,)).fetchone():
            return read(db, task, source=vault.forward_source)
        oos_intervals.require_registry(db)
        report = json.loads(db.execute("SELECT report FROM tasks WHERE id=?", (task,)).fetchone()[0])
        manifest = report["manifest"]
        spec, candidate = manifest["spec"], manifest["candidate"]
        if ("metrics" not in report["final"] or digest(manifest) != report["manifest_id"]
                or candidate["runtime"] != runtime() or manifest["plan_id"] != digest(candidate["plan"])):
            raise ValueError("需要已完成终测且与当前引擎一致的冻结候选")
        now = _now()
        end = _available(now)
        start, raw, events, coverage = registration_inputs(vault, spec, sealed, end)
        if len(raw) < parse_plan(encode(candidate["plan"])).min_bars:
            raise ValueError("前向观察预热不足")
        adjusted = _adjust(vault.forward_source, spec, raw, events)
        _reserve(db, spec, start, now.date().isoformat())
        config = dict(task=task, registered=now.isoformat(), manifest_id=report["manifest_id"],
                      plan_id=manifest["plan_id"], symbol=spec["symbol"], rehearsal=spec["rehearsal"],
                      warmup_start=start, warmup_end=end, warmup_coverage=coverage,
                      source_id=digest(raw), context_id=input_id(adjusted, events))
        db.execute("INSERT INTO registrations VALUES(?,?,?)", (task, encode(config), encode(raw)))
        return read(db, task, source=vault.forward_source)


def read(db, task, *, source=None, known_by=None):
    row = db.execute("SELECT config, context FROM registrations WHERE task=?", (task,)).fetchone()
    # Compare physical entries before projecting any authorized historical corrections.
    forward_heads.check(db, task, row is not None)
    if not row:
        return {"registered": None, "days": []}
    config = json.loads(row[0])
    context = json.loads(row[1])
    if config["task"] != task or digest(context) != config["source_id"]:
        raise ValueError("前向登记或预热记录校验失败")
    forward_listing.check_registration(db, config, context)
    receipt, replacements = forward_recovery.load(db, task)
    previous = digest(config)
    days = []
    for key, entry in db.execute("SELECT day,entry FROM marks WHERE task=? ORDER BY day", (task,)):
        day = forward_recovery.project(entry, replacements)
        stamp = day.pop("id")
        if key != day["account"]["date"] or previous != day["previous"] or digest(day) != stamp:
            raise ValueError("前向账本校验失败")
        previous = day["id"] = stamp
        days.append(day)
    health = db.execute("SELECT message FROM forward_health WHERE task=?", (task,)).fetchone()
    indices = forward_ledger.summary(db, config, days, replacements)
    if replacements:
        raise ValueError("前向更正所依据的原始记录缺失")
    invalid = forward_recovery.invalid_days(db, config, context, days, source)
    stop = forward_listing.read(db, config)
    check_marks = bool(invalid or receipt)
    horizon = _now().date().isoformat() if check_marks else (known_by or _available(_now()))
    review = forward_listing.requires_review(db, config, days[-1] if days else None, stop, source,
                                            horizon, check_marks=check_marks)
    pending = stop if stop and stop.get("pending") else None
    if pending:
        stop = None
    warning = stop["message"] if stop else (health[0] if health else None)
    if health and health[0] and health[0].startswith(REFRESH_ERROR):
        warning = health[0]
    if pending and not warning:
        warning = f"已确认上市轮次边界，等待补记至 {pending['catchup_through']}"
    if invalid:
        warning = f"{invalid[0]} 已记账原价日线无效，暂停记账，请管理员核查更正"
    if review:
        warning = forward_listing.REVIEW
    return dict(**config, days=days, warning=warning, listing_stop=stop, listing_pending=pending,
                invalid_days=invalid, review_required=review, recovery=receipt, **indices)


def status(vault, task):
    with vault._db() as db:
        db.execute("BEGIN")
        vault._row(db, task)
        return read(db, task, source=vault.forward_source)


def simulate(symbol, plan_data, rows, start, raw=None, actions=()):
    """Rebuild the wallet from its frozen start to preserve lots, T+1 and fees."""
    plan = parse_plan(encode(plan_data))
    frame = _frame(rows)
    plan.require_ready(frame, start)
    target = plan.function(frame).iloc[start:]
    scored, previous, events = engine.execution_window(frame, _frame(raw) if raw is not None else None,
                                                        actions, start)
    curve, days = [], []
    engine.run_backtest(symbol, target, scored, previous_close=previous,
                        curve=curve, snapshots=days, actions=events)
    diagnostics.benchmark(symbol, scored, previous, curve, days, actions=events)
    for day in days:
        for key in ("gen", "total", "bar"):
            del day[key]
        day["return_pct"] = (day["equity"] / engine.START_CASH - 1) * 100
        day["excess_pct"] = (day["equity"] - day["benchmark_equity"]) / engine.START_CASH * 100
    return days


def advance(vault, task, run, *, now=None):
    return forward_ledger.advance(vault, task, run, now=now)


def refresh(vault, run):
    from . import runtime as oos_runtime
    oos_runtime.refresh(vault, run)
