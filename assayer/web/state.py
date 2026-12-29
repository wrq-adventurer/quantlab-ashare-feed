"""Thread-safe service facade and clean JSON serializers over Assayer core modules."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
from math import isfinite
import os
from pathlib import Path
import re
import shutil
from threading import RLock, Thread
from typing import Any

from .. import APP_NAME, ROOT, __version__
from ..market import adjust as adj_mod, daily_patch, global_market as gm, hithink
from ..market.bulk import market_snapshot
from ..market.global_store import global_currency, is_global_stock, is_hk
from ..market.history import History, MARKET as DEFAULT_MARKET_INDEX
from ..market.series import MINUTES, Span, candles, limits, periods
from ..market.stocks import is_stock
from ..strategy import agent, checks, diagnostics, indicators as ind_mod, rules, tape as tape_mod
from ..strategy.ledger_tape import AssistantTape, different_fill_indices, first_different_fill
from ..strategy.results import Result, TEMPLATES
from ..strategy.tape import StrategySpec
from ..ui.workspace import Workspace, load_frames

PRICE_OVERLAY_INDICATORS = frozenset({
    "MA", "EMA", "WMA", "DEMA", "TEMA", "KAMA", "SAR", "LINEARREG", "BOLL", "DONCHIAN",
})
_REF_FILES = ("calendar.csv", "benchmarks.csv", "universe.csv", "suspensions.csv")
_PLAN_STEM_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[a-z0-9_]+-[0-9]{1,3}p-[0-9a-f]{6}$")


def clean_num(value: Any, digits: int | None = None) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not isfinite(num):
        return None
    return round(num, digits) if digits is not None else num


def sanitize_json(obj: Any) -> Any:
    """Recursively replace NaN/Inf with None so JSON output is strictly RFC-8259 compliant."""
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return obj if isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json(v) for v in obj]
    return str(obj)


def _bar_chart_time(bar_time: datetime, is_intraday: bool) -> str | int:
    if not is_intraday:
        return bar_time.date().isoformat()
    # Lightweight-charts renders numeric timestamps as UTC wall clock; project exchange-local
    # wall clock onto UTC so 09:30-15:00 CST / 09:30-16:00 HKT / 09:30-16:00 ET display naturally.
    return int(bar_time.replace(tzinfo=timezone.utc).timestamp())


def _bar_label(bar_time: datetime, is_intraday: bool) -> str:
    return bar_time.strftime("%Y-%m-%d %H:%M") if is_intraday else bar_time.date().isoformat()


def _market_region(code: str, store: Workspace) -> tuple[str, str, str]:
    if is_global_stock(code):
        item = store.global_stocks.get(code)
        if item:
            return item.region, item.board, item.currency
        return ("HK", "港股", "HKD") if is_hk(code) else ("US", "美股", "USD")
    stock = store.stocks.get(code)
    board = stock.board if stock else "A股"
    return "CN", board, "CNY"


def _display_symbol(code: str, store: Workspace) -> str:
    if is_global_stock(code):
        item = store.global_stocks.get(code)
        return item.yf_symbol if item else code[2:]
    return code[2:]


def _codex_available() -> bool:
    search = os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p))
    names = ("codex.exe", "codex.cmd") if os.name == "nt" else ("codex",)
    return any(shutil.which(name, path=search) for name in names)


def serialize_plan(plan: rules.Plan, *, include_source: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "config": plan.to_dict(),
        "indicator": plan.indicator,
        "group": plan.group,
        "name": plan.name,
        "description": plan.description,
        "exposure": plan.exposure,
        "min_bars": plan.min_bars,
        "ema_periods": list(plan.ema_periods) if plan.ema_periods else None,
        "buy_text": plan.buy.describe(),
        "sell_text": plan.sell.describe(),
    }
    if include_source:
        out["source"] = plan.source()
    return out


def serialize_result(result: Result, store: Workspace) -> dict[str, Any]:
    region, board, currency = _market_region(result.market, store)
    is_plan = result.is_plan
    spec_data = result.spec.to_dict() if is_plan else asdict(result.spec)
    return sanitize_json({
        "key": result.key,
        "created": result.created,
        "market": result.market,
        "symbol": _display_symbol(result.market, store),
        "market_name": store.name(result.market),
        "region": region,
        "board": board,
        "currency": currency,
        "is_plan": is_plan,
        "name": result.spec.name,
        "label": result.spec.label,
        "description": result.spec.description if is_plan else f"EMA {result.spec.fast}/{result.spec.slow} 双均线交叉",
        "spec": spec_data,
        "span": asdict(result.span),
        "coverage": list(result.coverage),
        "count": result.count,
        "pnl": clean_num(result.pnl, 2),
        "return_pct": clean_num(result.pnl / tape_mod.START * 100, 2),
        "drawdown": clean_num(result.drawdown, 2),
        "fills": result.fills,
        "engine": result.engine,
        "dataset": result.dataset,
        "benchmark_pct": clean_num(result.benchmark_pct, 2),
        "excess_pct": clean_num(result.excess_pct, 2),
        "curve": [clean_num(v, 2) for v in result.curve],
    })


def _compute_csi300_curve(root: Path, dates: list[str], starting_cash: float) -> tuple[str, list[float | None]]:
    """Build normalized market-index equity series matching the tape dates."""
    if not dates:
        return DEFAULT_MARKET_INDEX, []
    try:
        history = History(root)
    except (OSError, ValueError):
        return DEFAULT_MARKET_INDEX, []
    if not history.quotes:
        return DEFAULT_MARKET_INDEX, []
    equity = float(starting_cash)
    prev_close: float | None = None
    series: list[float | None] = []
    started = False
    for day in dates:
        bar = history.quotes.get((day, DEFAULT_MARKET_INDEX))
        if not bar:
            series.append(round(equity, 2) if started else None)
            continue
        op, cl = bar
        anchor = op if not started else prev_close
        if anchor and anchor > 0 and cl and cl > 0:
            equity *= cl / anchor
            started = True
        prev_close = cl
        series.append(round(equity, 2) if started else None)
    if not started:
        return DEFAULT_MARKET_INDEX, []
    return DEFAULT_MARKET_INDEX, series


def _serialize_indicator_series(tape: AssistantTape, chart_times: list[str | int]) -> dict[str, Any]:
    """Compute the active strategy indicator's exact series for chart overlay or sub-pane."""
    bank = ind_mod.Studies(tape)
    plan = tape.plan
    study = plan.study
    outputs = bank.compute(study)
    display_labels = study.display_labels
    raw_labels = rules.indicator_lines(study.name)
    lines = []
    for raw_label, disp_label, arr in zip(raw_labels, display_labels, outputs, strict=True):
        kind = "line"
        if study.name == "MACD" and raw_label == "柱":
            kind = "histogram"
        elif study.name == "VOL" and raw_label == "股":
            kind = "histogram"
        points = []
        for t, val in zip(chart_times, arr.tolist(), strict=True):
            cleaned = clean_num(val, max(2, study.digits))
            if cleaned is not None:
                points.append({"time": t, "value": cleaned})
        lines.append({
            "id": raw_label,
            "label": disp_label,
            "kind": kind,
            "points": points,
        })
    return {
        "name": study.name,
        "group": study.group,
        "params": list(study.params),
        "hint": study.hint,
        "overlay": study.name in PRICE_OVERLAY_INDICATORS,
        "lines": lines,
    }


def serialize_tape(
    tape: AssistantTape,
    root: Path,
    store: Workspace | None = None,
    *,
    result: Result | None = None,
    summary_text: str = "",
) -> dict[str, Any]:
    """Convert an AssistantTape into a rich interactive chart + diagnostics payload."""
    is_intraday = tape.span.period in MINUTES
    dates = [b.time.date().isoformat() for b in tape.bars]
    chart_times = [_bar_chart_time(b.time, is_intraday) for b in tape.bars]
    currency = global_currency(tape.market) if is_global_stock(tape.market) else "CNY"
    market_name = store.name(tape.market) if store else tape.market.upper()
    symbol = _display_symbol(tape.market, store) if store else tape.market[2:]

    csi_code = DEFAULT_MARKET_INDEX
    csi_curve: list[float | None] = []
    if is_stock(tape.market) and tape.span.period == "1d":
        csi_code, csi_curve = _compute_csi300_curve(root, dates, tape.starting_cash)

    bars_out = []
    equity_out = []
    markers = []
    ledger = []
    peak = tape.starting_cash

    for idx, (bar, frame, ct) in enumerate(zip(tape.bars, tape.frames, chart_times, strict=True)):
        o, h, l, c = bar.open / 100.0, bar.high / 100.0, bar.low / 100.0, bar.close / 100.0
        lbl = _bar_label(bar.time, is_intraday)
        bars_out.append({
            "idx": idx,
            "time": ct,
            "label": lbl,
            "open": round(o, 2),
            "high": round(h, 2),
            "low": round(l, 2),
            "close": round(c, 2),
            "volume": int(bar.volume or 0),
        })
        peak = max(peak, frame.equity)
        dd_pct = ((frame.equity - peak) / peak * 100.0) if peak > 0 else 0.0
        bench_eq = clean_num(frame.benchmark_equity, 2)
        idx_eq = csi_curve[idx] if idx < len(csi_curve) else None
        equity_out.append({
            "idx": idx,
            "time": ct,
            "label": lbl,
            "equity": round(frame.equity, 2),
            "return_pct": round((frame.equity / tape.starting_cash - 1.0) * 100.0, 2),
            "benchmark_equity": bench_eq,
            "benchmark_return_pct": (
                round((bench_eq / tape.starting_cash - 1.0) * 100.0, 2) if bench_eq is not None else None
            ),
            "index_equity": idx_eq,
            "index_return_pct": (
                round((idx_eq / tape.starting_cash - 1.0) * 100.0, 2) if idx_eq is not None else None
            ),
            "drawdown_pct": round(dd_pct, 2),
            "shares": frame.shares,
            "cash": round(frame.cash, 2),
            "target": round(frame.target, 4),
            "fees": round(frame.fees, 2),
            "blocked": frame.blocked,
        })

        fill = frame.fills[0] if frame.fills else None
        if fill:
            is_buy = fill.side > 0
            markers.append({
                "idx": idx,
                "time": ct,
                "position": "belowBar" if is_buy else "aboveBar",
                "shape": "arrowUp" if is_buy else "arrowDown",
                "color": "#10b981" if is_buy else "#f43f5e",
                "text": f"{'买' if is_buy else '卖'} {fill.shares}",
                "kind": "buy" if is_buy else "sell",
            })
        elif frame.messages:
            markers.append({
                "idx": idx,
                "time": ct,
                "position": "aboveBar",
                "shape": "circle",
                "color": "#f59e0b",
                "text": "拒/异",
                "kind": "event",
            })

        if frame.actions:
            act = frame.actions[0]
            markers.append({
                "idx": idx,
                "time": ct,
                "position": "belowBar",
                "shape": "square",
                "color": "#38bdf8",
                "text": "除权",
                "kind": "action",
            })

        if fill or frame.messages or frame.actions:
            ledger.append({
                "idx": idx,
                "time": ct,
                "label": lbl,
                "close": round(c, 2),
                "fill": asdict(fill) if fill else None,
                "messages": list(frame.messages),
                "actions": list(frame.actions),
                "shares": frame.shares,
                "cash": round(frame.cash, 2),
                "equity": round(frame.equity, 2),
                "fees_paid": round(frame.fees, 2),
                "target": round(frame.target, 4),
            })

    last_frame = tape.frames[-1]
    curve = [f.equity for f in tape.frames]
    moments = diagnostics.moments(curve, initial=tape.starting_cash)
    bench_final = last_frame.benchmark_equity
    bench_ret = ((bench_final / tape.starting_cash - 1.0) * 100.0) if bench_final is not None else None
    strat_ret = (last_frame.equity / tape.starting_cash - 1.0) * 100.0
    excess_pct = (strat_ret - bench_ret) if bench_ret is not None else None

    analysis = tape.analysis or {}
    info_ratio = analysis.get("information_ratio")
    if info_ratio is None and all(f.benchmark_equity is not None for f in tape.frames):
        info_ratio = diagnostics._information_ratio(curve, [f.benchmark_equity for f in tape.frames])

    market_bm = (analysis.get("benchmarks") or {}).get("market")
    if not market_bm and csi_curve and csi_curve[-1] is not None:
        csi_ret = (csi_curve[-1] / tape.starting_cash - 1.0) * 100.0
        market_bm = {
            "codes": [csi_code],
            "return_pct": round(csi_ret, 2),
            "excess_pct": round(strat_ret - csi_ret, 2),
            "covered": sum(1 for v in csi_curve if v is not None),
            "bars": len(csi_curve),
        }

    metrics = {
        "starting_cash": tape.starting_cash,
        "final_equity": round(last_frame.equity, 2),
        "final_cash": round(last_frame.cash, 2),
        "final_shares": last_frame.shares,
        "pnl": round(last_frame.pnl, 2),
        "return_pct": round(strat_ret, 2),
        "benchmark_return_pct": clean_num(bench_ret, 2),
        "excess_pct": clean_num(excess_pct, 2),
        "max_dd_pct": round(last_frame.max_drawdown, 2),
        "sharpe": clean_num((analysis.get("stats") or moments).get("sharpe"), 2),
        "information_ratio": clean_num(info_ratio, 2),
        "trades": last_frame.count,
        "fees_paid": round(last_frame.fees, 2),
        "blocked": last_frame.blocked,
        "bars": len(tape.frames),
        "start_date": dates[0],
        "end_date": dates[-1],
        "market_benchmark": market_bm,
    }

    indicator_data = _serialize_indicator_series(tape, chart_times)

    return sanitize_json({
        "key": result.key if result else "",
        "created": result.created if result else "",
        "market": tape.market,
        "symbol": symbol,
        "market_name": market_name,
        "currency": currency,
        "span": asdict(tape.span),
        "is_intraday": is_intraday,
        "version": tape.version,
        "dataset": tape.dataset,
        "plan": serialize_plan(tape.plan, include_source=True),
        "template": asdict(tape.template) if tape.template else None,
        "summary_text": summary_text,
        "metrics": metrics,
        "checks": [{"title": k, "detail": v} for k, v in tape.checks],
        "analysis": {
            "plateau": analysis.get("plateau"),
            "selection": analysis.get("selection"),
            "benchmarks": analysis.get("benchmarks"),
            "benchmark": analysis.get("benchmark"),
            "execution_issue": analysis.get("execution_issue"),
        },
        "indicator": indicator_data,
        "index_code": csi_code if csi_curve else None,
        "bars": bars_out,
        "equity": equity_out,
        "markers": markers,
        "ledger": ledger,
        "event_indices": list(tape.events),
    })


class WorkbenchService:
    """Thread-safe controller bridging FastAPI endpoints and Assayer Workspace."""

    def __init__(self, root: Path = ROOT, *, auto_sync: bool = False):
        self.root = Path(root)
        self._lock = RLock()
        self._run_lock = RLock()
        self.store = Workspace(self.root)
        self._sync_state: dict[str, Any] = {
            "enabled": bool(auto_sync),
            "running": False,
            "started_at": "",
            "finished_at": "",
            "ashare": {"ok": None, "changed": False, "message": ""},
            "global": {"ok": None, "changed": False, "message": ""},
        }
        if auto_sync:
            self.start_auto_sync()

    def _sync_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(json.dumps(self._sync_state, ensure_ascii=False))

    def start_auto_sync(self) -> None:
        with self._lock:
            if self._sync_state["running"]:
                return
            self._sync_state.update(
                running=True,
                started_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                finished_at="",
                ashare={"ok": None, "changed": False, "message": "检查 A 股日线、复权与基准指数..."},
                global_={"ok": None, "changed": False, "message": "检查港美股最新收盘与盘中..."},
            )
            self._sync_state["global"] = self._sync_state.pop("global_")

        def _worker() -> None:
            changed_any = False
            try:
                has_pack = False
                with self._lock:
                    has_pack = bool(self.store.pack)
                if has_pack:
                    try:
                        changed, msg = daily_patch.sync_from_feed(self.root)
                        changed_any = changed_any or bool(changed)
                        with self._lock:
                            self._sync_state["ashare"] = {"ok": True, "changed": bool(changed), "message": msg}
                    except Exception as exc:
                        with self._lock:
                            self._sync_state["ashare"] = {
                                "ok": False,
                                "changed": False,
                                "message": str(exc) if isinstance(exc, ValueError) else "A 股自动同步失败，可在数据中心重试。",
                            }
                else:
                    with self._lock:
                        self._sync_state["ashare"] = {"ok": True, "changed": False, "message": "未安装 A 股全市场基线包"}

                try:
                    res = gm.sync_all_global(self.root)
                    g_changed = bool(res.saved)
                    changed_any = changed_any or g_changed
                    with self._lock:
                        self._sync_state["global"] = {
                            "ok": bool(res.complete),
                            "changed": g_changed,
                            "message": res.message or "港美股日线与盘中已是最新。",
                        }
                except Exception as exc:
                    with self._lock:
                        self._sync_state["global"] = {
                            "ok": False,
                            "changed": False,
                            "message": str(exc) if isinstance(exc, ValueError) else "港美股自动同步失败，可在数据中心重试。",
                        }

                if changed_any:
                    self.reload()
            finally:
                with self._lock:
                    self._sync_state["running"] = False
                    self._sync_state["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        Thread(target=_worker, name="assayer-web-autosync", daemon=True).start()

    def sync_status(self) -> dict[str, Any]:
        return sanitize_json({"auto_sync": self._sync_snapshot(), "status": self.market_status()})

    def reload(self) -> None:
        with self._lock:
            self.store = Workspace(self.root)

    def health(self) -> dict[str, Any]:
        import nautilus_trader as nt
        import talib

        return {
            "app": APP_NAME,
            "version": __version__,
            "engine_version": nt.__version__,
            "talib_version": talib.__version__,
            "workspace": str(self.root),
        }

    def market_status(self) -> dict[str, Any]:
        with self._lock:
            store = self.store
            pack = store.pack or {}
            adj = store.adjust_info or {}
            ref_dir = self.root / "market" / "ashares"
            references = {}
            for name in _REF_FILES:
                p = ref_dir / name
                references[name] = {
                    "exists": p.is_file(),
                    "size_kb": round(p.stat().st_size / 1024, 1) if p.is_file() else 0.0,
                }
            bench_latest = ""
            bench_path = ref_dir / "benchmarks.csv"
            if bench_path.is_file():
                try:
                    with bench_path.open("rb") as stream:
                        stream.seek(max(0, bench_path.stat().st_size - 512))
                        tail_lines = [ln.strip() for ln in stream.read().decode("utf-8", "ignore").splitlines() if ln.strip()]
                    if tail_lines and "," in tail_lines[-1]:
                        candidate = tail_lines[-1].split(",", 1)[0]
                        if len(candidate) == 10 and candidate[4] == "-":
                            bench_latest = candidate
                except OSError:
                    bench_latest = ""
            hk_count = sum(1 for item in store.global_stocks.values() if item.region == "HK")
            us_count = sum(1 for item in store.global_stocks.values() if item.region != "HK")
            total_global_feeds = 0
            verified_global_feeds = 0
            for code in store.global_stocks:
                for meta in store.feeds.get(code, {}).values():
                    total_global_feeds += 1
                    if meta.get("observed_at"):
                        verified_global_feeds += 1
            cn_count = len(pack.get("feeds", {})) if pack else sum(
                1 for c in store.feeds if is_stock(c)
            )
            key, source_label, _ = hithink.credentials()
            return sanitize_json({
                "ashare": {
                    "count": cn_count,
                    "latest": pack.get("latest", ""),
                    "directory_date": store.directory_date,
                    "adjust_installed": bool(adj),
                    "adjust_stocks": adj.get("stock_count", 0),
                    "adjust_events": adj.get("event_count", 0),
                    "adjust_updated_at": adj.get("updated_at", ""),
                    "references": references,
                    "references_complete": all(v["exists"] for v in references.values()),
                    "benchmarks_latest": bench_latest,
                },
                "auto_sync": self._sync_snapshot(),
                "global": {
                    "total": len(store.global_stocks),
                    "hk_count": hk_count,
                    "us_count": us_count,
                    "feeds_total": total_global_feeds,
                    "feeds_verified": verified_global_feeds,
                },
                "credentials": {
                    "hithink_configured": bool(key),
                    "hithink_source": source_label or "",
                    "deepseek_env": bool(os.environ.get("DEEPSEEK_API_KEY", "").strip()),
                    "codex_available": _codex_available(),
                },
                "errors": list(store.errors),
            })

    def strategy_catalog(self) -> dict[str, Any]:
        studies = []
        for s in ind_mod.STUDIES:
            raw_lines = list(rules.indicator_lines(s.name))
            disp_lines = list(s.display_labels)
            limits_spec = [
                {
                    "index": idx,
                    "kind": ind_mod._param_kind(lo),
                    "min": lo,
                    "max": hi,
                    "integer": isinstance(lo, int),
                    "default": s.params[idx],
                }
                for idx, (lo, hi) in enumerate(ind_mod.PARAM_LIMITS[s.name])
            ]
            preset = rules.PRESETS[s.name]
            studies.append({
                "name": s.name,
                "group": s.group,
                "params": list(s.params),
                "limits": limits_spec,
                "parameter_hint": ind_mod.parameter_hint(s.name),
                "lines": [{"id": r, "label": d} for r, d in zip(raw_lines, disp_lines, strict=True)],
                "hint": s.hint,
                "overlay": s.name in PRICE_OVERLAY_INDICATORS,
                "preset": preset.to_dict(),
                "preset_description": preset.description,
            })

        with self._lock:
            saved = []
            folder = self.root / "agent_strategies"
            if folder.is_dir():
                for path in sorted(folder.glob("*.json"), reverse=True):
                    if path.stat().st_size > 8192:
                        continue
                    try:
                        parsed = rules.parse_plan(path.read_text(encoding="utf8"))
                    except (OSError, ValueError):
                        continue
                    item = serialize_plan(parsed)
                    item["stem"] = path.stem
                    item["file"] = path.with_suffix(".py").name
                    item["saved_at"] = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
                    saved.append(item)
                    if len(saved) >= 40:
                        break
            ema_specs = [asdict(s) for s in self.store.specs]

        return sanitize_json({
            "groups": list(rules.GROUPS),
            "by_group": {g: list(rules.BY_GROUP[g]) for g in rules.GROUPS},
            "ops": [{"id": k, "label": v} for k, v in rules.OPS.items()],
            "price_lines": [{"id": k, "label": rules.LINE_LABELS[k]} for k in rules.PRICE_LINES],
            "self_ma_targets": [{"id": k, "label": rules.LINE_LABELS[k]} for k in rules.SELF_MA_TARGETS],
            "studies": studies,
            "ema_templates": [asdict(t) for t in TEMPLATES],
            "ema_specs": ema_specs,
            "saved_plans": saved,
            "deepseek_default_model": agent.DEEPSEEK_MODEL,
        })

    def bootstrap(self) -> dict[str, Any]:
        with self._lock:
            store = self.store
            code = store.market
            region, board, currency = _market_region(code, store)
            span = store.span
            try:
                avail_periods = list(periods(code, self.root))
                lo, hi = limits(code, span.period, self.root)
            except (OSError, ValueError):
                avail_periods = ["1d"]
                lo, hi = "", ""
            active = {
                "market": code,
                "symbol": _display_symbol(code, store),
                "name": store.name(code),
                "region": region,
                "board": board,
                "currency": currency,
                "is_stock": is_stock(code),
                "is_global": is_global_stock(code),
                "favorite": code in store.favorites,
                "adjust": store.adjust,
                "adjust_label": store.adjust_label,
                "adjust_modes": [
                    {"id": m, "label": adj_mod.LABELS[m], "description": adj_mod.DESCRIPTIONS[m]}
                    for m in adj_mod.MODES
                ],
                "events_count": store.adjust_events_count(code),
                "span": asdict(span),
                "periods": avail_periods,
                "date_limits": {"min": lo, "max": hi},
            }
            runs_count = len(store.all_runs)
            favorites = sorted(store.favorites)
        return sanitize_json({
            "health": self.health(),
            "active": active,
            "status": self.market_status(),
            "catalog": self.strategy_catalog(),
            "favorites": favorites,
            "runs_count": runs_count,
        })

    def list_markets(self, q: str = "", region: str = "all", limit: int = 80, offset: int = 0) -> dict[str, Any]:
        query = q.strip().casefold()
        limit = max(1, min(int(limit), 300))
        offset = max(0, int(offset))
        with self._lock:
            store = self.store
            codes = list(store.catalog.keys())
            favs = store.favorites
            matched = []
            for code in codes:
                reg, board, currency = _market_region(code, store)
                if region == "fav" and code not in favs:
                    continue
                if region == "cn" and reg != "CN":
                    continue
                if region == "hk" and reg != "HK":
                    continue
                if region == "us" and reg not in ("US", "ETF"):
                    continue
                name = store.name(code)
                sym = _display_symbol(code, store)
                if query:
                    if (query not in code.casefold()
                            and query not in sym.casefold()
                            and query not in name.casefold()):
                        continue
                feeds = store.feeds.get(code, {})
                daily = feeds.get("1d") or next(iter(feeds.values()), {})
                matched.append({
                    "code": code,
                    "symbol": sym,
                    "name": name,
                    "region": reg,
                    "board": board,
                    "currency": currency,
                    "favorite": code in favs,
                    "periods": list(feeds.keys()),
                    "start": daily.get("start", ""),
                    "end": daily.get("end", ""),
                    "count": daily.get("count", 0),
                })
            # Rank favorites first, then exact symbol prefix match, then code order
            if query:
                matched.sort(key=lambda x: (
                    0 if x["symbol"].casefold() == query else
                    1 if x["symbol"].casefold().startswith(query) else
                    2 if x["name"].casefold().startswith(query) else 3,
                    0 if x["favorite"] else 1,
                    x["symbol"],
                ))
            else:
                matched.sort(key=lambda x: (0 if x["favorite"] else 1, 0 if x["code"] in ("sh600519", "sz000001", "hk00700", "usAAPL", "usNVDA") else 1))
            total = len(matched)
            page = matched[offset:offset + limit]
        return sanitize_json({"total": total, "offset": offset, "limit": limit, "items": page})

    def get_candles(
        self,
        code: str,
        *,
        period: str = "1d",
        start: str = "",
        end: str = "",
        adjust: str | None = None,
        tail: int = 500,
        indicator: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            store = self.store
            if code not in store.catalog:
                raise ValueError(f"标的 {code} 不在当前本地行情池中")
            adj_mode = adj_mod.normalize_mode(adjust or store.adjust)
            region, board, currency = _market_region(code, store)
            name = store.name(code)
            sym = _display_symbol(code, store)
            fav = code in store.favorites
        avail_periods = list(periods(code, self.root))
        use_period = period if period in avail_periods else ("1d" if "1d" in avail_periods else avail_periods[0])
        lo, hi = limits(code, use_period, self.root)
        span = Span(use_period, start, end).validate(code, self.root)
        with market_snapshot(self.root):
            rows = list(candles(self.root, code, span, adjust=adj_mode))
            events = list(adj_mod.stock_events(self.root, code)) if is_stock(code) else []
        if tail and len(rows) > tail:
            rows = rows[-tail:]
        is_intraday = use_period in MINUTES
        chart_times = [_bar_chart_time(b.time, is_intraday) for b in rows]
        bars = [
            {
                "idx": idx,
                "time": ct,
                "label": _bar_label(b.time, is_intraday),
                "open": round(b.open / 100.0, 2),
                "high": round(b.high / 100.0, 2),
                "low": round(b.low / 100.0, 2),
                "close": round(b.close / 100.0, 2),
                "volume": int(b.volume or 0),
            }
            for idx, (b, ct) in enumerate(zip(rows, chart_times, strict=True))
        ]
        # Filter corporate actions within displayed window
        actions_out = []
        if events and rows:
            first_ymd = int(rows[0].time.strftime("%Y%m%d"))
            last_ymd = int(rows[-1].time.strftime("%Y%m%d"))
            date_to_ct = {b.time.date().isoformat(): ct for b, ct in zip(rows, chart_times, strict=True)}
            for ymd, cash_div, bonus, transfer, rights in events:
                if first_ymd <= ymd <= last_ymd:
                    d_str = f"{ymd // 10000:04d}-{ymd // 100 % 100:02d}-{ymd % 100:02d}"
                    parts = []
                    if cash_div:
                        parts.append(f"派{cash_div:.2f}")
                    if bonus:
                        parts.append(f"送{bonus:.2f}")
                    if transfer:
                        parts.append(f"转{transfer:.2f}")
                    if rights:
                        parts.append(f"配{rights:.2f}")
                    actions_out.append({
                        "date": d_str,
                        "time": date_to_ct.get(d_str, d_str),
                        "cash_div": cash_div,
                        "bonus": bonus,
                        "transfer": transfer,
                        "rights": rights,
                        "text": " ".join(parts) or "除权",
                    })

        indicator_out = None
        if indicator and indicator in ind_mod.INDICATORS and len(rows) >= 5:
            import numpy as np
            study = ind_mod.INDICATORS[indicator]
            inputs = {
                "o": np.array([b.open for b in rows], dtype=float) / 100.0,
                "h": np.array([b.high for b in rows], dtype=float) / 100.0,
                "l": np.array([b.low for b in rows], dtype=float) / 100.0,
                "c": np.array([b.close for b in rows], dtype=float) / 100.0,
                "v": np.array([b.volume or 0 for b in rows], dtype=float),
            }
            outputs = ind_mod.compute_outputs(study.name, study.params, inputs)
            raw_labels = rules.indicator_lines(study.name)
            lines = []
            for rl, dl, arr in zip(raw_labels, study.display_labels, outputs, strict=True):
                kind = "histogram" if (study.name == "MACD" and rl == "柱") or (study.name == "VOL" and rl == "股") else "line"
                pts = [
                    {"time": ct, "value": v}
                    for ct, raw_v in zip(chart_times, arr.tolist(), strict=True)
                    if (v := clean_num(raw_v, max(2, study.digits))) is not None
                ]
                lines.append({"id": rl, "label": dl, "kind": kind, "points": pts})
            indicator_out = {
                "name": study.name,
                "group": study.group,
                "params": list(study.params),
                "hint": study.hint,
                "overlay": study.name in PRICE_OVERLAY_INDICATORS,
                "lines": lines,
            }

        latest_bar = bars[-1] if bars else None
        prev_bar = bars[-2] if len(bars) >= 2 else None
        change_pct = (
            round((latest_bar["close"] / prev_bar["close"] - 1.0) * 100.0, 2)
            if latest_bar and prev_bar and prev_bar["close"] > 0 else None
        )
        return sanitize_json({
            "market": code,
            "symbol": sym,
            "name": name,
            "region": region,
            "board": board,
            "currency": currency,
            "favorite": fav,
            "period": use_period,
            "periods": avail_periods,
            "adjust": adj_mode if is_stock(code) else "auto",
            "date_limits": {"min": lo, "max": hi},
            "is_intraday": is_intraday,
            "latest": latest_bar,
            "change_pct": change_pct,
            "bars": bars,
            "actions": actions_out,
            "indicator": indicator_out,
        })

    def update_settings(
        self,
        *,
        market: str | None = None,
        period: str | None = None,
        start: str | None = None,
        end: str | None = None,
        adjust: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            store = self.store
            target_market = market or store.market
            if target_market not in store.catalog:
                raise ValueError(f"行情来源 {target_market} 不可用")
            cur_span = store.spans.get(target_market, Span.default(target_market))
            new_span = None
            if period is not None or start is not None or end is not None:
                p = period if period is not None else cur_span.period
                s = start if start is not None else (cur_span.start if p == cur_span.period else "")
                e = end if end is not None else (cur_span.end if p == cur_span.period else "")
                new_span = Span(p, s, e).validate(target_market, self.root)
            store.settings(store.speed, store.warmup, market=target_market, span=new_span, adjust=adjust)
        return self.bootstrap()["active"]

    def toggle_favorite(self, code: str) -> dict[str, Any]:
        with self._lock:
            self.store.toggle_favorite(code)
            return {"code": code, "favorite": code in self.store.favorites, "favorites": sorted(self.store.favorites)}

    def sync_ashare(self) -> dict[str, Any]:
        changed, message = daily_patch.sync_from_feed(self.root)
        self.reload()
        return sanitize_json({"ok": True, "changed": bool(changed), "message": message, "status": self.market_status()})

    def sync_global(self, force: bool = False) -> dict[str, Any]:
        result = gm.sync_all_global(self.root, force=force)
        self.reload()
        return sanitize_json({
            "ok": bool(result.complete),
            "complete": bool(result.complete),
            "message": result.message or "港美股日线与盘中行情已覆盖最近完整交易时段。",
            "status": self.market_status(),
        })

    def preview_plan(self, config: dict[str, Any]) -> dict[str, Any]:
        plan = rules.parse_plan(json.dumps(config, ensure_ascii=False))
        return sanitize_json(serialize_plan(plan, include_source=True))

    def save_plan(self, config: dict[str, Any]) -> dict[str, Any]:
        plan = rules.parse_plan(json.dumps(config, ensure_ascii=False))
        path = plan.save(self.root)
        return sanitize_json({"stem": path.stem, "file": path.name, "plan": serialize_plan(plan, include_source=True)})

    def delete_saved_plan(self, stem: str) -> dict[str, Any]:
        if not _PLAN_STEM_RE.fullmatch(stem):
            raise ValueError("无效的策略文件标识")
        folder = (self.root / "agent_strategies").resolve()
        removed = False
        for ext in (".json", ".py"):
            target = (folder / f"{stem}{ext}").resolve()
            if target.is_relative_to(folder) and target.is_file():
                target.unlink()
                removed = True
        if not removed:
            raise FileNotFoundError(f"找不到已保存策略 {stem}")
        return {"deleted": stem}

    def generate_plan(self, provider: str, prompt: str, model: str = "", key: str = "") -> dict[str, Any]:
        plan = agent.generate(provider, prompt, model=model, key=key)
        return sanitize_json(serialize_plan(plan, include_source=True))

    def run_plan_backtest(
        self,
        config: dict[str, Any],
        *,
        market: str | None = None,
        start: str = "",
        end: str = "",
        adjust: str | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        plan = rules.parse_plan(json.dumps(config, ensure_ascii=False))
        with self._run_lock:
            with self._lock:
                store = self.store
                target_market = market or store.market
                if not is_stock(target_market):
                    raise ValueError("35 指标完整核验引擎（含未来函数/跨股/参数高原/DSR）仅支持 A 股日线；请先选择 A 股，或改用双均线回测。")
                adj_mode = adj_mod.normalize_mode(adjust or store.adjust)
                span = Span("1d", start, end).validate(target_market, self.root)
                store.settings(store.speed, store.warmup, market=target_market, span=span, adjust=adj_mode)

            summary_text, tape = checks.run_plan(plan, store)
            if save:
                with self._lock:
                    saved_res = self.store.save_run(tape)
                    result_payload = serialize_result(saved_res, self.store)
            else:
                saved_res = Result.measure(tape)
                with self._lock:
                    result_payload = serialize_result(saved_res, self.store)

            with self._lock:
                tape_payload = serialize_tape(tape, self.root, self.store, result=saved_res, summary_text=summary_text)
        return sanitize_json({"result": result_payload, "tape": tape_payload})

    def run_ema_backtest(
        self,
        name: str,
        fast: int,
        slow: int,
        *,
        market: str | None = None,
        period: str = "1d",
        start: str = "",
        end: str = "",
        adjust: str | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        spec = StrategySpec(name=name, fast=fast, slow=slow)
        with self._lock:
            store = self.store
            target_market = market or store.market
            if target_market not in store.catalog:
                raise ValueError(f"标的 {target_market} 不在本地行情中")
            adj_mode = adj_mod.normalize_mode(adjust or store.adjust)
            span = Span(period, start, end).validate(target_market, self.root)
            store.remember(spec)
            store.settings(store.speed, store.warmup, market=target_market, span=span, adjust=adj_mode)

        tape = tape_mod.record(spec, target_market, self.root, span, adj_mode)
        if not isinstance(tape, AssistantTape):
            raise ValueError("当前所选区间过短，不足以完成均线预热与模拟撮合")
        if save:
            with self._lock:
                saved_res = self.store.save_run(tape)
                result_payload = serialize_result(saved_res, self.store)
        else:
            saved_res = Result.measure(tape)
            with self._lock:
                result_payload = serialize_result(saved_res, self.store)
        with self._lock:
            tape_payload = serialize_tape(tape, self.root, self.store, result=saved_res)
        return sanitize_json({"result": result_payload, "tape": tape_payload})

    def list_runs(self, market: str | None = None) -> dict[str, Any]:
        with self._lock:
            store = self.store
            all_rows = [serialize_result(r, store) for r in store.all_runs]
            if market:
                filtered = [r for r in all_rows if r["market"] == market]
            else:
                filtered = all_rows
            matching = [serialize_result(r, store) for r in store.runs]
            examples = [serialize_result(r, store) for r in store.examples]
        return sanitize_json({
            "total": len(all_rows),
            "runs": filtered,
            "matching": matching,
            "examples": examples,
        })

    def get_run(self, key: str) -> dict[str, Any]:
        with self._lock:
            store = self.store
            row = next((r for r in store.all_runs if r.key == key), None)
            if row is None:
                raise FileNotFoundError(f"找不到回测记录 {key}")
            tape = load_frames(self.root, row)
            return serialize_tape(tape, self.root, store, result=row)

    def compare_runs(self, left_key: str, right_key: str) -> dict[str, Any]:
        if left_key == right_key:
            raise ValueError("请选择两条不同的回测记录进行 A/B 对比")
        with self._lock:
            store = self.store
            left_res = next((r for r in store.all_runs if r.key == left_key), None)
            right_res = next((r for r in store.all_runs if r.key == right_key), None)
            if not left_res or not right_res:
                raise FileNotFoundError("未找到要对比的回测记录")
            left_tape = load_frames(self.root, left_res)
            right_tape = load_frames(self.root, right_res)
            left_data = serialize_tape(left_tape, self.root, store, result=left_res)
            right_data = serialize_tape(right_tape, self.root, store, result=right_res)

        diff_indices = list(different_fill_indices(left_tape, right_tape))
        first_idx = first_different_fill(left_tape, right_tape)
        divergences = []
        for idx in diff_indices[:100]:
            bar = left_tape.bars[idx]
            lf, rf = left_tape.frames[idx], right_tape.frames[idx]
            divergences.append({
                "idx": idx,
                "label": _bar_label(bar.time, left_tape.span.period in MINUTES),
                "close": round(bar.close / 100.0, 2),
                "left_fill": asdict(lf.fills[0]) if lf.fills else None,
                "right_fill": asdict(rf.fills[0]) if rf.fills else None,
                "left_equity": round(lf.equity, 2),
                "right_equity": round(rf.equity, 2),
                "equity_delta": round(lf.equity - rf.equity, 2),
            })

        lm, rm = left_data["metrics"], right_data["metrics"]
        return sanitize_json({
            "left": left_data,
            "right": right_data,
            "first_diff_idx": first_idx,
            "first_diff_label": divergences[0]["label"] if divergences else None,
            "diff_count": len(diff_indices),
            "divergences": divergences,
            "delta": {
                "return_pct": clean_num((lm["return_pct"] or 0) - (rm["return_pct"] or 0), 2),
                "excess_pct": (
                    clean_num(lm["excess_pct"] - rm["excess_pct"], 2)
                    if lm["excess_pct"] is not None and rm["excess_pct"] is not None else None
                ),
                "max_dd_pct": clean_num((lm["max_dd_pct"] or 0) - (rm["max_dd_pct"] or 0), 2),
                "sharpe": (
                    clean_num(lm["sharpe"] - rm["sharpe"], 2)
                    if lm["sharpe"] is not None and rm["sharpe"] is not None else None
                ),
                "trades": (lm["trades"] or 0) - (rm["trades"] or 0),
                "fees_paid": clean_num((lm["fees_paid"] or 0) - (rm["fees_paid"] or 0), 2),
            },
        })
