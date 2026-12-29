"""Trusted A-share daily snapshot preparation and evaluation. Never execute submitted Python."""
import ast
from datetime import date
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import version
import json
import sys
from pathlib import Path
from secrets import SystemRandom

import numpy as np
import pandas as pd
import talib
from nautilus_trader import __version__ as engine_version

from ..market import adjust
from ..strategy import nautilus_ashare as engine
from . import evidence as oos_evidence, final as oos_final, research_log
from ..strategy.checks import check_frames
from ..strategy.rules import parse_plan
from ..strategy.ledger_tape import AssistantTape
from ..strategy.diagnostics import fingerprint as digest
from ..market.history import History, archived_bars
from .coverage import (
    freeze_calendar, listing_stop, preflight_inputs, primary_warmup, require_primary, require_study,
)
from ..market.series import Span, cn_candles, cn_metadata
from ..market.stocks import is_stock
from ..market.trading_days import suspensions


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


# Shared modules also serve interactive exports, feed installation and non-A-share
# markets. Only these deferred imports are outside the sealed worker's contract.
# Importing any of them at module scope or from another caller still binds it.
_WORKBENCH_IMPORTS = {
    "market.adjust": {"core.file_io", "market.hithink"},
    "strategy.rules": {"core.file_io"},
    "strategy.ledger_tape": {"strategy.tape"},
    "market.bulk": {"core.file_io", "strategy.results", "strategy.tape", "market.hithink_pack"},
    "market.series": {"market.global_market"},
    "market.stocks": {"core.file_io"},
}


def _resolve_target(pkg_root, mod):
    """Map a dotted assayer-relative module name to (relative_posix_path, is_package)."""
    if mod == "":
        return "__init__.py", True
    parts = mod.split(".")
    if any(not p.isidentifier() for p in parts):
        raise ValueError("评估源码包含不支持的模块路径")
    if pkg_root.joinpath(*parts, "__init__.py").is_file():
        return "/".join(parts) + "/__init__.py", True
    return "/".join(parts) + ".py", False


def _imports(pkg_root, caller, is_pkg, source):
    """Follow local imports across subpackages, including deferred evaluation and forward imports."""
    caller_pkg = caller if is_pkg else caller.rpartition(".")[0]
    caller_parts = caller_pkg.split(".") if caller_pkg else []
    modules = set()
    for node in ast.walk(ast.parse(source)):
        found = set()
        if isinstance(node, ast.ImportFrom):
            if node.level > 0:
                up = node.level - 1
                if up > len(caller_parts):
                    raise ValueError("评估源码包含不支持的模块路径")
                base_parts = caller_parts[: len(caller_parts) - up]
                if node.module:
                    base_parts = [*base_parts, *node.module.split(".")]
                base = ".".join(base_parts)
            elif node.module == "assayer" or (node.module or "").startswith("assayer."):
                base = node.module.removeprefix("assayer").lstrip(".")
            else:
                continue
            _, base_is_pkg = _resolve_target(pkg_root, base)
            if base_is_pkg:
                has_sub = False
                for alias in node.names:
                    candidate = f"{base}.{alias.name}" if base else alias.name
                    cparts = candidate.split(".")
                    if (pkg_root.joinpath(*cparts).with_suffix(".py").is_file()
                            or pkg_root.joinpath(*cparts, "__init__.py").is_file()):
                        found.add(candidate)
                        has_sub = True
                if not has_sub:
                    found.add(base)
            else:
                found.add(base)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "assayer":
                    found.add("")
                elif alias.name.startswith("assayer."):
                    found.add(alias.name[8:])
        if not found:
            continue
        if node.col_offset:
            found.difference_update(_WORKBENCH_IMPORTS.get(caller, ()))
        modules.update(found)
    return frozenset(modules)


def evaluation_sources(root):
    """Seed subprocess and service entry points, hash the same bytes we inspect."""
    root = Path(root).resolve()
    pkg_root = (root / "assayer").resolve()
    pending = {"", "oos.worker", "oos.vault", "oos.harness", "oos.runtime", "oos.reproduce"}
    sources = {}
    while pending:
        module = pending.pop()
        rel, is_pkg = _resolve_target(pkg_root, module)
        if rel in sources:
            continue
        path = pkg_root / rel
        if not path.resolve().is_relative_to(pkg_root):
            raise ValueError("评估源码路径超出项目目录")
        source = path.read_bytes()
        sources[rel] = source
        parts = module.split(".") if module else []
        for depth in range(len(parts)):
            pending.add(".".join(parts[:depth]))
        pending.update(_imports(pkg_root, module, is_pkg, source))
    return {rel: sources[rel] for rel in sorted(sources)}


def runtime():
    sources = evaluation_sources(Path(__file__).resolve().parents[2])
    return dict(engine=engine_version, prior_signal=True, research_evidence=True, task_evidence=True,
                talib=talib.__version__, pandas=pd.__version__, numpy=np.__version__,
                python=[sys.implementation.name, *sys.version_info[:3]],
                dependencies={k: version(k) for k in ("nautilus_trader", "numpy", "pandas", "TA-Lib")},
                source_scope="evaluation", code={f: sha256(data).hexdigest() for f, data in sources.items()},
                cash=engine.START_CASH, commission=engine.COMMISSION, minimum=engine.MIN_COMMISSION,
                stamp=engine.STAMP_TAX, slippage=engine.SLIPPAGE, rebalance=engine.REBALANCE_BAND,
                benchmark="Buy & Hold",
                criterion="benchmark_filled and (strategy_filled or no_target) and net_return_pct > benchmark_return_pct")


def _raw(root, symbol, start, end):
    raw = []
    for bar in cn_candles(root, symbol, "1d", adjust="none"):
        day = bar.time.date().isoformat()
        if day > end:
            break
        if day >= start:
            raw.append([int(day.replace("-", "")), bar.open, bar.high, bar.low, bar.close, bar.volume])
    if any(a[0] >= b[0] for a, b in zip(raw, raw[1:])):
        raise ValueError(f"{symbol} 缺少有效的按日递增行情")
    return raw


def _series(root, symbol, start, end, mode):
    raw = _raw(root, symbol, start, end)
    if not raw:
        raise ValueError(f"{symbol} 缺少有效日线")
    return _adjusted(root, symbol, raw, int(end.replace("-", "")), mode)


def _snapshot_rows(root, symbol, start, end, mode):
    """Merge raw observations by date before slicing and adjusting either snapshot."""
    meta = cn_metadata(root, symbol).get("1d")
    rows = {}
    if meta and (mode == "none" or "source" in meta):
        rows = {r[0]: r for r in _raw(root, symbol, start, end)}
    for row in archived_bars(root, symbol, start, end) or ():
        if rows.setdefault(row[0], row) != row:
            raise ValueError(f"{symbol} {row[0]} 当日行情与独立归档冲突")
    # Remove declared placeholders before computing adjustment factors and signals.
    if any(row[5] == 0 for row in rows.values()):
        for day in suspensions(root, start, end, {symbol}).get(symbol, ()):
            if day in rows and rows[day][5] == 0:
                del rows[day]
    return [rows[k] for k in sorted(rows)]


def _adjusted(root, symbol, raw, limit, mode):
    if mode == "none" or not raw:
        return raw
    events = tuple(e for e in adjust.stock_events(root, symbol) if e[0] <= limit)
    return adjust.apply_rows(np.array(raw, dtype=np.int64), events, mode, anchor_day=limit).tolist()


def prepare(root, symbol, peer, start, dev_end, cutoff, end, mode, *, history=None):
    if not is_stock(symbol) or not is_stock(peer) or symbol == peer:
        raise ValueError("请指定两只不同的 A 股")
    dates = (start, dev_end, cutoff, end)
    if any(date.fromisoformat(s).isoformat() != s for s in dates) or not start < dev_end < cutoff < end:
        raise ValueError("需要 起点 < 开发截止 < 研究截止 < 终测截止（YYYY-MM-DD）")
    if mode not in ("none", "hfq") or (mode == "hfq" and not adjust.has_adjustments(root)):
        raise ValueError("严格模式仅支持不复权或有有效因子包的因果后复权")
    history = history or History(root, prices=False)
    raw = _snapshot_rows(root, symbol, history.active_start(symbol, start, cutoff), end, mode)
    peer_raw = _snapshot_rows(root, peer, history.active_start(peer, start, cutoff), cutoff, mode)
    limit = int(cutoff.replace("-", ""))
    visible = [r for r in raw if r[0] <= limit]
    split = int(dev_end.replace("-", ""))
    if any(not rows or not (rows[0][0] <= split < rows[-1][0]) for rows in (visible, peer_raw)):
        raise ValueError("主标的及对照股票均需覆盖开发期及验证期")
    hidden = raw[len(visible):]
    if len(hidden) < 2:
        raise ValueError("终测区间缺少足够交易日")
    return {"main": visible, "peer": peer_raw}, hidden


def blind_snapshot(root, spec, names, count, universe=None, *, history=None):
    """Draw before looking at final coverage or performance. Never replace a failed member."""
    exclude = {spec["symbol"], spec["peer"]}
    history = history or History(root, prices=False)
    if universe is None:
        universe = history.snapshot(spec["cutoff"])
    eligible = sorted(set(universe["members"]) - exclude)
    if names is None:
        if len(eligible) < count or not 1 <= count <= 50:
            raise ValueError("盲测池不足，请提供独立股票列表或调整抽取数量（1–50）")
        names = SystemRandom().sample(eligible, count)
    if (not 1 <= len(names) <= 50 or len(set(names)) != len(names) or
            exclude.intersection(names) or not all(map(is_stock, names))):
        raise ValueError("须指定 1–50 只不重复的盲测 A 股，排除主标的与公开对照")
    if universe["source"] == "events" and not set(names).issubset(eligible):
        raise ValueError("指定盲测股票不在当时已知且已生效的股票池内")
    pool = {}
    for name in sorted(names):
        start = history.active_start(name, spec["start"], spec["cutoff"])
        pool[name] = _snapshot_rows(root, name, start, spec["end"], spec["adjust"])
    return pool


def freeze_references(history, spec, study, hidden):
    """Do not pass post-cutoff index levels or any blind data to research workers."""
    freeze_calendar(history, spec, study, hidden)
    require_primary(spec, hidden)
    cutoff = int(spec["cutoff"].replace("-", ""))
    first = int(spec["start"].replace("-", ""))
    end = int(spec["end"].replace("-", ""))
    # Keep exchange prices immutable. Only the rule sees adjusted prices.
    study["actions"], hidden["actions"] = {}, {}
    actions, meta, _ = adjust.load(history.root)
    if spec["adjust"] == "hfq" and not meta:
        raise ValueError("后复权需要有效因子包")
    listed = study["calendar"]["listed"] | hidden["warmup"]["listed"]
    for name in (spec["symbol"], spec["peer"], *hidden["blind"]):
        since = max(first, listed.get(name, first))
        stop = listing_stop(hidden, name)
        until = int(stop.replace("-", "")) if stop else end + 1
        events = [e for e in actions.get(name, ()) if since <= e[0] < until]
        if name in hidden["blind"]:
            hidden["actions"][name] = events
        else:
            study["actions"][name] = [e for e in events if e[0] <= cutoff]
            if name == spec["symbol"]:
                hidden["actions"][name] = [e for e in events if e[0] > cutoff]
    preflight_inputs(spec, study, hidden)
    # A research subwindow can end in the middle of a suspension. Keep daily observations
    # separate until its end is known. Never attach a sealed date to a research bar.
    before = [date.fromisoformat(str(d)).isoformat() for d in study["calendar"]["sessions"]
              if d >= listed.get(spec["symbol"], first)]
    after = [date.fromisoformat(str(d)).isoformat() for d in hidden["calendar"]["sessions"]]
    study["references"] = history.daily_references(
        spec["symbol"], before, spec["market_index"], spec["industry_index"])

    def final_quotes(symbol, industry=None):
        stop = listing_stop(hidden, symbol)
        sessions = [d for d in after if not stop or d < stop]
        return history.daily_references(symbol, sessions, spec["market_index"], industry)

    hidden["references"] = final_quotes(spec["symbol"], spec["industry_index"])
    hidden["blind_references"] = {name: final_quotes(name) for name in hidden["blind"]}
    spec["study_id"] = digest(study)


def _frame(rows):
    frame = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])
    frame["date"] = pd.to_datetime(frame.date.astype(str), format="%Y%m%d")
    for field in ("open", "high", "low", "close"):
        frame[field] = frame[field] / 100
    return frame


def signal_frame(rows, events, mode):
    if mode == "none":
        return _frame(rows)
    limit = rows[-1][0]
    active = [e for e in events if e[0] <= limit]
    return _frame(adjust.apply_rows(np.asarray(rows, dtype=np.int64), active, mode, anchor_day=limit))


def score_blind(plan, spec, hidden, comparison):
    scores = []
    for name in hidden["blind"]:
        entry, rows, start, listed = oos_final.blind_inputs(spec, hidden, name)
        check, warmup = entry["coverage"], entry["warmup_coverage"]
        scores.append(entry)
        if "error" in check or "error" in warmup or start < plan.min_bars:
            entry["error"] = check.get("error") or warmup.get("error") or "预热数据不足"
            continue
        try:
            actions = [e for e in hidden["actions"][name] if e[0] >= listed]
            signals = signal_frame(rows, actions, spec["adjust"])
            _, data = check_frames(plan, name[2:], signals, comparison, adjust.label(spec["adjust"]),
                                   start=start, references=oos_evidence.scored_references(
                                       spec, hidden, name, rows[start:], "final"),
                                   raw=_frame(rows), actions=actions)
            entry.update(data)
            if data.get("execution_issue"):
                entry["error"] = data["execution_issue"]
        except Exception:
            entry["error"] = "盲测回测失败"
    return oos_final.blind_summary(spec, scores)


def evaluate(spec, plan_data, study, phase, hidden=None, window=None):
    """A frozen rule uses past bars for warmup and a new wallet for each scored period."""
    if digest(study) != spec["study_id"]:
        raise ValueError("研究快照损坏")
    require_study(spec, study)
    plan = parse_plan(encode(plan_data))
    main, peer = study["main"], study["peer"]
    cutoff = int(spec["cutoff"].replace("-", ""))
    if any(e[0] > cutoff for events in study["actions"].values() for e in events):
        raise ValueError("研究快照公司行动越界")
    actions = study["actions"][spec["symbol"]]
    if any(day > spec["cutoff"] for day in study["references"]):
        raise ValueError("研究基准越界")
    if any(rows[-1][0] > int(spec["cutoff"].replace("-", "")) for rows in (main, peer)):
        raise ValueError("研究快照越界")
    if phase == "final":
        primary = require_primary(spec, hidden)
        main, actions = primary_warmup(spec, study, hidden, plan.min_bars)
        start = len(main)
        main = main + hidden["main"]
        actions = actions + hidden["actions"][spec["symbol"]]
    else:
        start, stop = research_log.window_bounds(spec, study, phase, window)
        main = main[:stop]
        if main:
            peer = [r for r in peer if r[0] <= main[-1][0]]
    if start >= len(main) or (phase != "dev" and start < plan.min_bars):
        raise ValueError("窗口为空或先前的预热数据不足")
    frame = signal_frame(main, actions, spec["adjust"])
    days, checks = [], []
    symbol = spec["symbol"]
    snapshot = hidden if phase == "final" else study
    references = oos_evidence.scored_references(spec, snapshot, symbol, main[start:], phase, window)
    title = {"dev": "样本内开发", "validation": "研究型 OOS", "final": "裁决型 OOS"}[phase]
    if spec["rehearsal"]:
        title = "演练 · " + title
    comparison = spec["peer"][2:], signal_frame(peer, study["actions"][spec["peer"]], spec["adjust"])
    summary, data = check_frames(plan, symbol[2:], frame, comparison, adjust.label(spec["adjust"]),
                                 snapshots=days, checks=checks, start=start, sensitivity=phase != "final",
                                 references=references, raw=_frame(main), actions=actions)
    market = data["benchmarks"]["market"]
    bounds = [market.get("index_start", days[0]["date"]), market["index_end"]]
    environment = runtime()
    data["comparison_id"] = oos_evidence.comparison_id(spec, phase, start, len(main), bounds, environment)
    result = dict(phase=phase, summary=title + "  " + summary, **data)
    if phase == "final":
        result["coverage"] = primary
        result["passed"] = "execution_issue" not in data and data["excess_pct"] > 0
        result["blind"] = score_blind(plan, spec, hidden, comparison)
    tape = AssistantTape.from_days(symbol, plan, days, engine.START_CASH, [(title, spec["task"]), *checks],
                                   span=Span("1d", days[0]["date"], days[-1]["date"]),
                                   version=engine_version, dataset=digest([main, actions, spec["adjust"]]), analysis=data)
    result["tape"] = tape.snapshot()
    if phase == "final" and spec.get("final_evidence"):
        result["evidence_id"] = oos_final.evidence_id(spec, digest(hidden), plan_data, result)
    elif phase in ("dev", "validation"):
        result["evidence_id"] = oos_evidence.research_id(spec, plan_data, environment, window, result, result["tape"])
    return result
