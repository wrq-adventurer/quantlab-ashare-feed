"""Ordinary workbench EMA signals and playback on the A-share execution ledger."""
from nautilus_trader import __version__ as engine_version
import numpy as np

from ..market import adjust
from . import nautilus_ashare as engine
from .checks import market_bars, price_frame
from .rules import Condition, Plan
from .ledger_tape import AssistantTape
from ..market.bulk import market_snapshot
from .tape import StudyPreview, equity_dataset
from ..market.history import History
from ..market.series import Span, aggregate, cn_candles, native
from .signals import record_signals
from ..market.trading_days import stamp


def _ema_plan(spec):
    # Only the two outer outputs participate in the decision.
    params = (spec.fast, (spec.fast + spec.slow) // 2, spec.slow)
    return Plan("EMA", Condition("EMA", "E5", "gt", "E20", params),
                Condition("EMA", "E5", "lt", "E20", params))


def _collapse(rows, bars, starts):
    """Keep one decision per period while settling every intervening session."""
    for bar, start, stop in zip(bars, starts, [*starts[1:], len(rows)], strict=True):
        group = rows[start:stop]
        yield dict(group[-1], date=bar.time.date().isoformat(), open=bar.open / 100,
                   high=bar.high / 100, low=bar.low / 100, volume=bar.volume,
                   fill=group[0]["fill"], events=[e for row in group for e in row["events"]],
                   actions=[a for row in group for a in row["actions"]])


def record_ema(spec, symbol, root, span, mode, *, study=False):
    intraday = native(span.period) != "1d"
    source = span if intraday else Span("1d", span.start, span.end)
    with market_snapshot(root):
        raw = market_bars(root, symbol, source, "none")
        if not raw:
            raise ValueError("所选时段没有行情，请改选交易日")
        first = raw[0].time.date().isoformat()
        end = span.dates(symbol, root)[1]
        listed = History(root, prices=False).require_single_listing(symbol, first, end)
        events = adjust.stock_events(root, symbol)
        previous = None
        anchor = None
        if intraday:
            for bar in cn_candles(root, symbol, "1d", adjust="none"):
                day = bar.time.date().isoformat()
                if day >= first:
                    break
                if bar.volume and (not listed or day >= listed):
                    previous, anchor = bar.close / 100, stamp(day)
        start_day, end_day = stamp(first), stamp(end)
        actions = [e for e in events if (e[0] > anchor if anchor else e[0] >= start_day) and e[0] <= end_day]
        signals = market_bars(root, symbol, source, mode) if mode != "none" and events else raw
        dataset = equity_dataset(root, symbol, span, mode)
    if len(signals) != len(raw) or any(a.time != b.time or a.end != b.end for a, b in zip(signals, raw)):
        raise ValueError("原始成交行情与指标日期不一致")

    grouped = not intraday and span.period != "1d"
    bars = list(aggregate(raw, span.period, True)) if grouped else raw
    prices = price_frame(raw)
    frame = (price_frame(aggregate(signals, span.period, True)) if grouped else
             prices if signals is raw else price_frame(signals))
    plan = _ema_plan(spec)
    if study and len(frame) <= plan.min_bars:
        display = aggregate(signals, span.period, True) if grouped else signals
        return StudyPreview(symbol, spec, span, tuple(display))
    plan.require_ready(frame, unit="日线" if span.period == "1d" else f"{span.period} K 线")
    targets = plan.function(frame).to_numpy()
    order_indices = None
    if grouped:
        positions = {bar.time: i for i, bar in enumerate(raw)}
        starts = [positions[bar.time] for bar in bars]
        targets = np.repeat(targets, np.diff([*starts, len(raw)]))
        order_indices = set(starts)

    days, benchmark = [], []
    options = dict(previous_close=previous, actions=actions, intraday_bars=raw if intraday else ())
    result = engine.run_backtest(symbol, targets, prices, snapshots=days, order_indices=order_indices, **options)
    engine.run_backtest(symbol, np.ones(len(raw)), prices, buy_hold=True, curve=benchmark, **options)
    if abs(sum(d["fill"]["fee"] for d in days if d["fill"]) - result["fees_paid"]) > 0.05:
        raise ValueError("逐笔费用与账本不符")
    for day, equity in zip(days, benchmark, strict=True):
        day["benchmark_equity"] = equity
    if grouped:
        days = list(_collapse(days, bars, starts))
    for day, bar in zip(days, bars, strict=True):
        day["interval"] = (bar.time.isoformat(), bar.end.isoformat())
    record_signals(days, plan.signals(frame), frame.date, 0)
    checks = [("成交与账本", f"成交 {result['trades']} 笔，逐笔费用合计 {result['fees_paid']:,.2f} 元。")]
    return AssistantTape.from_days(symbol, plan, days, engine.START_CASH, checks, span=span,
                                   version=engine_version, dataset=dataset, template=spec)
