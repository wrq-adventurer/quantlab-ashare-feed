"""Comparable daily returns, parameter sensitivity and selection-bias diagnostics."""
from dataclasses import replace
from hashlib import sha256
import json
from math import exp, sqrt
from statistics import NormalDist, median, stdev

import numpy as np
import pandas as pd

from . import nautilus_ashare as engine
from .agent_rules import indicator_lines
from .indicators import MA_TYPES, PARAM_LIMITS

SHIFTS = (-20, -10, 10, 20)
# Parameter indices in output-line order. Unlisted indicators share all numeric
# parameters across their outputs. A price-only condition consumes no indicator.
LINE_PARAMS = {
    "MA": ((0,), (1,), (2,)),
    "EMA": ((0,), (1,), (2,)),
    "VOL": ((), (0,), (1,)),
    "BOLL": ((0, 1, 3), (0, 3), (0, 2, 3)),
    "MACD": ((0, 1), (0, 1, 2), (0, 1, 2)),
    "KDJ": ((0, 1), (0, 1, 2), (0, 1, 2)),
    "STOCH": ((0, 1, 2), (0, 1, 2, 3, 4)),
    "STOCHRSI": ((0, 1), (0, 1, 2, 3)),
}


def spark(values, width):
    low, high = min(values), max(values)
    return "".join("▁▂▃▄▅▆▇█"[round((v - low) * 7 / max(1, high - low))]
                   for v in np.asarray(values)[np.linspace(0, len(values) - 1, width).round().astype(int)])


def fingerprint(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def moments(curve, initial=engine.START_CASH):
    equity = np.asarray([initial, *curve], dtype=float)
    if not np.isfinite(equity).all() or (equity <= 0).any():
        raise ValueError("权益序列无效")
    r = np.diff(equity) / equity[:-1]
    result = dict(bars=len(r), path=sha256(r.astype("<f8").tobytes()).hexdigest(),
                  daily_sr=None, sharpe=None, skew=None, kurtosis=None)
    if len(r) < 4 or r.std() < 1e-14:
        return result
    z = (r - r.mean()) / r.std()
    sr = float(r.mean() / r.std(ddof=1))
    result.update(daily_sr=sr, sharpe=sr * sqrt(252), skew=float((z**3).mean()),
                  kurtosis=float((z**4).mean()))
    return result


def deflated(selected, variants):
    """Bailey & López de Prado (2014), daily units and non-excess kurtosis.

    Exact return paths are deduplicated. Treating remaining paths as independent
    is an explicit approximation. We cannot infer independence from trial IDs.
    """
    paths = {v["path"]: v["daily_sr"] for v in variants if v["daily_sr"] is not None}
    n = len(paths)
    out = dict(dsr=None, n=n, threshold_daily=None)
    if selected["daily_sr"] is None:
        return dict(out, reason="收益无波动或不足 4 日")
    if n < 2 or stdev(paths.values()) < 1e-14:
        return dict(out, reason="有效试验不足或夏普无离散度")
    normal = NormalDist()
    gamma = 0.5772156649015329
    threshold = stdev(paths.values()) * ((1 - gamma) * normal.inv_cdf(1 - 1 / n)
                                         + gamma * normal.inv_cdf(1 - exp(-1) / n))
    sr = selected["daily_sr"]
    var = 1 - selected["skew"] * sr + (selected["kurtosis"] - 1) * sr**2 / 4
    if var <= 0:
        return dict(out, reason="夏普方差不可估计")
    z = (sr - threshold) * sqrt((selected["bars"] - 1) / var)
    return dict(out, dsr=normal.cdf(z), threshold_daily=threshold)


def benchmark(code, scored, previous, curve, days, *, actions=()):
    """Same execution constraints as the strategy, no subsequent rebalancing."""
    values = []
    base = engine.run_backtest(code, pd.Series(np.ones(len(scored))), scored, previous_close=previous,
                               curve=values, buy_hold=True, actions=actions)
    for bar, value in zip(days, values, strict=True):
        bar["benchmark_equity"] = float(value)
    base["sharpe"] = moments(values)["sharpe"]
    return base, _information_ratio(curve, values)


def _information_ratio(curve, values):
    a, b = (np.array([engine.START_CASH, *c], dtype=float) for c in (curve, values))
    active = np.diff(a) / a[:-1] - np.diff(b) / b[:-1]
    ir = None
    if len(active) >= 2 and active.std() > 1e-14:
        ir = float(active.mean() / active.std(ddof=1)) * sqrt(252)
    return ir


def index_results(days, references, *, leading=()):
    """Price every market close. Match the final index value against the last stock NAV."""
    curve = [day["equity"] for day in days]
    return index_metrics([day["date"] for day in days], references,
                         curve[-1] if curve else engine.START_CASH, curve=curve, leading=leading)


def index_metrics(dates, references, final_equity, *, curve=None, leading=()):
    """Blind scores store the ending NAV but no daily strategy path for the information ratio."""
    if dates:
        leading = references.get(dates[0], {}).get("leading", ())
    if not dates and not leading:
        return {}
    stock_end = dates[-1] if dates else None
    tail = references.get(stock_end, {}).get("tail", ())
    index_end = tail[-1]["date"] if tail else stock_end or leading[-1]["date"]
    result = {}
    for level in ("market", "industry"):
        daily, aligned, codes, missing = [], [], [], []
        equity = engine.START_CASH
        missing_code = False

        def consume(session, day, first=False):
            nonlocal equity, missing_code
            code, opening, close, previous = session.get(level) or (None,) * 4
            if code and (not codes or codes[-1] != code):
                codes.append(code)
            anchor = opening if first else previous
            if not code or not anchor or not close:
                missing.append(day)
                missing_code |= not code
                return
            equity *= close / anchor
            daily.append(equity)

        for i, session in enumerate(leading):
            consume(session, session["date"], first=i == 0)
        cash_end = equity
        for i, day in enumerate(dates):
            ref = references.get(day, {})
            # Ignore all history before the first scored open, including its warm-up gap.
            gap = ref.get("gap", ()) if i else ()
            before = len(missing)
            for session in gap:
                consume(session, session["date"])
            consume(ref, day, first=i == 0 and not leading)
            if len(missing) == before:
                aligned.append(equity)
        for session in tail:
            consume(session, session["date"])
        entry = result[level] = dict(codes=codes, covered=len(aligned), bars=len(dates),
                                     sessions=len(daily) + len(missing), covered_sessions=len(daily),
                                     stock_end=stock_end, index_end=index_end, tail_sessions=len(tail),
                                     return_pct=None, excess_pct=None)
        if leading:
            entry.update(leading_sessions=len(leading), index_start=leading[0]["date"])
        if missing:
            entry.update(reason="缺少历史行业归属" if level == "industry" and missing_code else "指数日线覆盖不足",
                         first_missing=missing[0])
            continue
        series = np.array([engine.START_CASH, *daily])
        entry.update(return_pct=(equity / engine.START_CASH - 1) * 100,
                     excess_pct=(final_equity - equity) / engine.START_CASH * 100,
                     max_dd=float((1 - series / np.maximum.accumulate(series)).max() * 100),
                     sharpe=moments(daily)["sharpe"])
        if curve is None:
            continue
        matched = list(curve)
        if leading:
            # One matched cash observation. There is still no stock bar or order.
            matched.insert(0, engine.START_CASH)
            aligned.insert(0, cash_end)
        if tail:
            # One matched end-of-window observation, without fabricating any stock trades.
            matched.append(matched[-1])
            aligned.append(equity)
        entry["information_ratio"] = _information_ratio(matched, aligned)
    return result


def _used_parameters(condition):
    name = condition.indicator
    labels = indicator_lines(name)
    used = set()
    for line in (condition.line, condition.target.removeprefix("prev_")):
        if line in labels:
            used.update(LINE_PARAMS[name][labels.index(line)] if name in LINE_PARAMS
                        else range(len(condition.params)))
    return used


def _shift_parameter(cond, used, index, value):
    params = list(cond.params)
    params[index] = value
    # A spare MA endpoint must not veto a perturbation of the referenced line.
    if cond.indicator in ("MA", "EMA") and params[0] >= params[-1]:
        limits = PARAM_LIMITS[cond.indicator]
        if 0 not in used:
            params[0] = limits[0][0]
        elif len(params) - 1 not in used:
            params[-1] = limits[-1][1]
    return replace(cond, params=tuple(params))


def neighbours(plan):
    """Change one factor at a time. Shared buy/sell parameters move together."""
    seen = {plan}
    deps = {side: _used_parameters(getattr(plan, side)) for side in ("buy", "sell")}
    shared = deps["buy"] & deps["sell"]
    # Categorical smoothing types affect identity but are never numeric probes.
    coupled = (plan.buy.indicator == plan.sell.indicator and shared
               and all(plan.buy.params[i] == plan.sell.params[i] for i in shared))
    groups = [("buy", "sell")] if coupled else [("buy",), ("sell",)]
    for sides in groups:
        name = getattr(plan, sides[0]).indicator
        used = set().union(*(deps[s] for s in sides))
        for i in sorted(used.difference(MA_TYPES.get(name, ()))):
            active = [s for s in sides if i in deps[s]]
            old = getattr(plan, active[0]).params[i]
            lo, hi = PARAM_LIMITS[name][i]
            for shift in SHIFTS:
                value = old * (100 + shift) / 100
                value = round(value) if isinstance(lo, int) else round(value, 8)
                if value == old or not lo <= value <= hi:
                    continue
                try:
                    candidate = replace(plan, **{
                        s: _shift_parameter(getattr(plan, s), deps[s], i, value) for s in active})
                except ValueError:
                    continue
                if candidate not in seen:
                    seen.add(candidate)
                    yield f"{'/'.join(sides)}.{name}[{i}]", old, value, shift, candidate
    for side in ("buy", "sell"):
        cond = getattr(plan, side)
        try:
            old = float(cond.target)
        except ValueError:
            continue
        for shift in SHIFTS:
            value = round(old * (100 + shift) / 100, 8)
            if value == old or abs(value) > 1e9:
                continue
            candidate = replace(plan, **{side: replace(cond, target=str(value))})
            if candidate not in seen:
                seen.add(candidate)
                yield f"{side}.target", old, value, shift, candidate
    for shift in SHIFTS:
        value = round(plan.exposure * (100 + shift) / 100)
        if 1 <= value <= 100:
            candidate = replace(plan, exposure=value)
            if candidate not in seen:
                seen.add(candidate)
                yield "exposure", plan.exposure, value, shift, candidate


def plateau(plan, code, frame, start, base_pct, central_pct, *, raw=None, actions=()):
    trials = []
    scored, previous, events = engine.execution_window(frame, raw, actions, start)
    for field, old, value, shift, candidate in neighbours(plan):
        row = dict(field=field, old=old, value=value, shift=shift, plan_id=fingerprint(candidate.to_dict()))
        trials.append(row)
        try:
            row["signal_bars"] = candidate.require_ready(frame, start)
        except ValueError:
            row["error"] = "预热不足或指标无效"
            continue
        try:
            positions = candidate.function(frame).iloc[start:]
            values = []
            res = engine.run_backtest(code, positions, scored, previous_close=previous, curve=values, actions=events)
            row.update(execution=res["execution"], trades=res["trades"],
                       target_days=int((positions > 0).sum()))
            if res["execution"] == "cash":
                row["error"] = "全期无持仓目标"
                continue
            if res["execution"] == "unfilled":
                row["error"] = "有持仓目标但未成交"
                continue
            row.update(return_pct=float(res["return_pct"]), excess_pct=float(res["return_pct"] - base_pct),
                       max_dd=float(res["max_dd"]), stats=moments(values))
        except Exception:
            row["error"] = "邻域参数执行失败"
    xs = [x["excess_pct"] for x in trials if "stats" in x]
    paths = {t["stats"]["path"]: t["excess_pct"] for t in trials if "stats" in t}
    return dict(trials=trials, total=len(trials), valid=len(xs),
                unique_paths=len(paths),
                unique_win_rate=sum(x > 0 for x in paths.values()) / len(paths) if paths else None,
                cash=sum(t.get("execution") == "cash" for t in trials),
                unready=sum("signal_bars" not in t for t in trials),
                median_excess_pct=median(xs) if xs else None,
                min_excess_pct=min(xs) if xs else None,
                win_rate=sum(x > 0 for x in xs) / len(xs) if xs else None,
                worst_drop_pp=max(0.0, central_pct - base_pct - min(xs)) if xs else None)


def describe(data, *, details=False):
    lines = []
    if data.get("execution_issue"):
        lines.append("无法判定超额表现 · " + data["execution_issue"])
    elif data.get("metrics", {}).get("execution") == "cash":
        lines.append("全期无持仓目标 · 按空仓收益比较")
    if "benchmark" in data:
        b = data["benchmark"]
        ir = data["information_ratio"]
        fmt = lambda x: "—" if x is None else f"{x:.2f}"
        lines.append(f"买入持有 {b['return_pct']:+.2f}%   超额 {data['excess_pct']:+.2f} 个百分点   "
                     f"基准回撤 {b['max_dd']:.2f}%   夏普 {fmt(data['stats']['sharpe'])}   信息比 {fmt(ir)}")
    for level, b in data.get("benchmarks", {}).items():
        title = "市场指数" if level == "market" else "行业指数"
        name = " → ".join(b["codes"])
        if b.get("reason"):
            covered = b.get("covered_sessions", b["covered"])
            count = b["sessions"] if "covered_sessions" in b else b["bars"]
            lines.append(f"{title} {name}   {b['reason']}（{covered}/{count} 日）")
        else:
            lines.append(f"{title} {name}   {b['return_pct']:+.2f}%   超额 {b['excess_pct']:+.2f} 个百分点"
                         f"   回撤 {b['max_dd']:.2f}%")
        if b.get("leading_sessions") and level == "market":
            lines.append(f"指数自 {b['index_start']} 计分   期初停牌 {b['leading_sessions']} 日")
        if b.get("tail_sessions") and level == "market":
            dates = (f"个股至 {b['stock_end']}   指数计分至 {b['index_end']}   "
                     if b.get("stock_end") and b.get("index_end") else "")
            lines.append(f"{dates}期末停牌 {b['tail_sessions']} 日")
    if p := data.get("plateau"):
        n = p["valid"]
        total = p.get("total", len(p.get("trials", ())))
        if "unique_paths" in p:
            rate = p.get("unique_win_rate")
            wins = f"（胜基准 {rate:.0%}）" if rate is not None else ""
            lines.append(f"不同收益路径 {p['unique_paths']} 条{wins}   空仓 {p['cash']} 组   预热不足 {p['unready']} 组")
        lines.append(f"参数高原 {n}/{total}   中位超额 {p['median_excess_pct']:+.2f}   "
                     f"最差超额 {p['min_excess_pct']:+.2f} 个百分点   胜基准 {p['win_rate']:.0%}"
                     if n else "参数邻域暂无有效样本")
    if d := data.get("selection"):
        value = f"{d['dsr']:.1%}" if d["dsr"] is not None else d["reason"]
        lines.append(f"同窗口试验 {d['runs']} 次（失败 {d['failed']}）   邻域试算 {d['probes']}   "
                     f"有效路径 {d['n']}   DSR 估计 {value}")
    if details and (p := data.get("plateau")) and p["trials"]:
        lines.append("逐项扰动   参数原值 → 实际试算值   ·   超额单位为百分点")
        for t in p["trials"]:
            label = t["field"].replace("buy/sell", "买卖").replace("buy", "买入").replace("sell", "卖出")
            label = label.replace("target", "阈值").replace("exposure", "仓位%")
            outcome = t.get("error") or (f"收益 {t['return_pct']:+.2f}%   超额 {t['excess_pct']:+.2f}   "
                                         f"回撤 {t['max_dd']:.2f}%")
            lines.append(f"  {label}  {t['shift']:+d}%   {t['old']:g} → {t['value']:g}    {outcome}")
    return "\n".join(lines)
