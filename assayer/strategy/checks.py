"""Unified NautilusTrader A-share backtest and verification for all 35-indicator plans."""
from datetime import date

import pandas as pd
from nautilus_trader import __version__ as engine_version

from ..market import adjust
from . import diagnostics, nautilus_ashare
from ..market.bulk import market_snapshot
from ..market.history import History
from ..market.series import Span, candles
from .signal_checks import gate_no_peek, gate_other_market
from .signals import record_signals
from ..market.stocks import is_stock
from ..market.trading_days import stamp, suspensions


def market_bars(root, market, span, mode):
    rows = candles(root, market, span, adjust=mode)
    halted = suspensions(root, span.start or "0001-01-01", span.end or "9999-12-31",
                         {market}).get(market, set())
    if halted:
        if any(b.volume and stamp(b.time.date().isoformat()) in halted for b in rows):
            raise ValueError("个股日线与停牌记录冲突，请核对行情。")
        rows = [b for b in rows if stamp(b.time.date().isoformat()) not in halted]
    return rows


def price_frame(rows):
    return pd.DataFrame([(pd.Timestamp(b.time.date()), b.open / 100, b.high / 100,
                          b.low / 100, b.close / 100, b.volume) for b in rows],
                        columns=["date", "open", "high", "low", "close", "volume"])


def _daily(store, market, span, *, raw=False):
    return price_frame(market_bars(store.root, market, Span("1d", span.start, span.end),
                                   "none" if raw else store.adjust))


def _index_edges(history, symbol, start, end, first, last):
    """Extend each edge only through adjacent, confirmed suspension sessions."""
    if start >= first and end <= last:
        return [], []
    halted = suspensions(history.root, start, end, {symbol}).get(symbol, set())
    confirmed = {date.fromisoformat(str(d)).isoformat() for d in halted}
    if any(not history.calendar.get(d, True) for d in confirmed):
        raise ValueError("停牌日不在交易日历内")
    sessions = history.sessions | confirmed

    def adjacent(days):
        result = []
        for day in days:
            if day not in confirmed:
                break
            result.append(day)
        return result

    leading = adjacent(sorted((d for d in sessions if start <= d < first), reverse=True))
    tail = adjacent(sorted(d for d in sessions if last < d <= end))
    return leading[::-1], tail


def _ordinary_references(root, symbol, span, dates):
    history = History(root)
    first, last = dates[0], dates[-1]
    start, end = span.dates(symbol, root)
    listed = history.require_single_listing(symbol, first, end)
    if listed:
        start = max(start, listed)
    leading, tail = _index_edges(history, symbol, start, end, first, last)
    return history.references(symbol, dates, sessions=tail, leading=leading)


def current_reference_id(root, symbol, span):
    """Match saved research against only the index observations used in this window."""
    with market_snapshot(root):
        dates = [b.time.date().isoformat() for b in market_bars(root, symbol, span, "none")]
        if not dates:
            raise ValueError("缺少基准对应的交易日。")
        return diagnostics.fingerprint(_ordinary_references(root, symbol, span, dates))


def check(plan, store, *, snapshots=None, checks=None, analysis=None):
    if not store or not store.stock:
        raise ValueError("请返回工作台，按 S 选一只已导入日线的 A 股。")
    root, symbol = store.root, store.market
    code = symbol[2:]
    with market_snapshot(root):
        span = Span("1d", store.span.start, store.span.end)
        frame = _daily(store, symbol, span)
        other = next((c for c in store.feeds if is_stock(c) and c != symbol and "1d" in store.feeds[c]), None)
        if not other:
            raise ValueError("跨股票检查还需要另一只股票的日线。请按 S 或 U 导入。")
        comparison = (other[2:], _daily(store, other, Span("1d")))
        adj_lbl = store.adjust_label
        if frame.empty:
            raise ValueError("样本过短，缺少有效日线")
        dates = frame.date.dt.strftime("%Y-%m-%d").tolist()
        first_day, last_day = dates[0], dates[-1]
        references = _ordinary_references(root, symbol, span, dates)
        try:
            raw = _daily(store, symbol, Span("1d", first_day, last_day), raw=True)
        except FileNotFoundError:
            raise ValueError("请先安装与策略日期匹配的未复权日线") from None
        first, last = stamp(first_day), stamp(last_day)
        actions = [e for e in adjust.stock_events(root, symbol) if first <= e[0] <= last]
        if analysis is not None:
            analysis["dataset"] = store.dataset_for(span)
    from ..oos import research_log
    with research_log.ordinary(root, plan, code, frame, adj_lbl,
                               raw=raw, actions=actions, references=references) as data:
        summary, details = check_frames(plan, code, frame, comparison, adj_lbl, references=references,
                                        snapshots=snapshots, checks=checks, sensitivity=True, raw=raw, actions=actions)
        data.update(details)
    if analysis is not None:
        analysis.update(data)
    return summary + "\n" + diagnostics.describe(data, details=True)


def verify_frames(plan, frame, comparison, start=0):
    """Validate a declarative rule without creating a wallet or computing any performance."""
    plan.require_ready(frame, start)
    if comparison[1].empty:
        raise ValueError("公开对照行情为空")

    fn = plan.function
    # 1. Pre-execution causal & cross-stock determinism gates
    ok_peek, reason_peek = gate_no_peek(fn, frame)
    if not ok_peek:
        raise ValueError(f"未偷看未来未通过 · {reason_peek}")
    ok_other, reason_other = gate_other_market(fn, comparison[1])
    if not ok_other:
        raise ValueError(f"换股复跑未通过 · {reason_other}")

    return reason_peek, reason_other


def check_frames(plan, code, frame, comparison, adj_lbl, *, snapshots=None, checks=None, start=0,
                 sensitivity=False, references=None, raw=None, actions=()):
    """Evaluate supplied snapshots only. Earlier bars prime signals, never the wallet."""
    reason_peek, reason_other = verify_frames(plan, frame, comparison, start)
    target = plan.function(frame)
    curve = []
    local_snaps = snapshots if snapshots is not None else []
    scored, previous, events = nautilus_ashare.execution_window(frame, raw, actions, start)
    result = nautilus_ashare.run_backtest(code, target.iloc[start:], scored, actions=events,
                                          previous_close=previous, curve=curve, snapshots=local_snaps)

    # 3. Post-execution cost & ledger consistency verification against actual fills
    fills_fee_sum = sum(day["fill"]["fee"] for day in local_snaps if day["fill"])
    if abs(fills_fee_sum - result["fees_paid"]) > 0.05:
        raise ValueError(
            f"账本与费用核对未通过 · 逐笔费用合计 {fills_fee_sum:,.2f} != 报告费用 {result['fees_paid']:,.2f}"
        )
    reason_cost = (
        f"{result['engine']} 真实撮合并扣费 {result['fees_paid']:,.2f} 元，"
        f"期末现金 ¥{result['final_cash']:,.2f} 与逐笔账本一致"
    )

    if checks is not None:
        checks.extend([
            ("未偷看未来", reason_peek),
            ("已扣真实手续费（Nautilus 账本核对）", reason_cost),
            (f"换股复跑 ({comparison[0]})", reason_other),
        ])

    if snapshots is not None:
        record_signals(local_snaps, plan.signals(frame), frame.date, start)

    base, ir = diagnostics.benchmark(code, scored, previous, curve, local_snaps, actions=events)
    data = dict(metrics=result, stats=diagnostics.moments(curve), benchmark=base,
                benchmarks=diagnostics.index_results(local_snaps, references or {}),
                information_ratio=ir, excess_pct=float(result["return_pct"] - base["return_pct"]))
    if result["execution"] == "unfilled":
        data["execution_issue"] = "策略有持仓目标但未成交"
    elif not base["trades"]:
        data["execution_issue"] = "买入持有基准未成交"
    if sensitivity:
        data["plateau"] = diagnostics.plateau(plan, code, frame, start, base["return_pct"], result["return_pct"],
                                              raw=raw, actions=actions)
    return (f"{code}   {frame.date.iloc[start]:%Y-%m-%d} → {frame.date.iloc[-1]:%Y-%m-%d}   {len(curve)} 日 · {adj_lbl}\n"
            f"引擎 {result['engine']}   ·   原价撮合 · 回测检查通过（未来数据 · 账本费用 · 换股 {comparison[0]}）\n"
            f"模拟收益 {result['return_pct']:+.2f}%   成交 {result['trades']} 次   "
            f"费用 {result['fees_paid']:,.0f} 元\n"
            f"权益  {diagnostics.spark(curve, 30)}   最大回撤 {result['max_dd']:.2f}%"), data


def run_plan(plan, store):
    """Return the summary and the exact tape produced by a checked backtest."""
    from .ledger_tape import AssistantTape

    days, checks = [], []
    analysis = {}
    summary = check(plan, store, snapshots=days, checks=checks, analysis=analysis)
    span = Span("1d", store.span.start, store.span.end)
    tape = AssistantTape.from_days(store.market, plan, days, nautilus_ashare.START_CASH, checks,
                                   span=span, version=engine_version, dataset=analysis.pop("dataset"), analysis=analysis)
    return summary, tape
