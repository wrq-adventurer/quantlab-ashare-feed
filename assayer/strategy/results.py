"""Shared backtest summaries for saved experiments and imported market examples."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
from math import isfinite
from typing import TYPE_CHECKING

from .. import ROOT
from ..market.global_store import GLOBAL_ALL_PERIODS
from ..market.series import CNPERIODS, Span
from ..market.stocks import is_global_stock, is_stock
from .tape import StrategySpec, StudyPreview

if TYPE_CHECKING:
    from .rules import Plan
    from .ledger_tape import AssistantTape

TEMPLATES = (StrategySpec(), StrategySpec("短周期交叉", 5, 15), StrategySpec("长周期交叉", 20, 60))


@dataclass(frozen=True)
class Result:
    spec: StrategySpec | Plan
    pnl: float
    drawdown: float
    fills: int
    curve: list[float]
    engine: str
    created: str = ""
    key: str = ""
    market: str = "sh600519"
    span: Span = Span()
    count: int = 0
    dataset: str = ""
    coverage: tuple[str, ...] = ()
    benchmark_pct: float | None = None
    excess_pct: float | None = None
    reference_id: str = ""

    @property
    def is_plan(self):
        return not isinstance(self.spec, StrategySpec)

    @classmethod
    def measure(cls, tape: AssistantTape, created="", key=""):
        if isinstance(tape, StudyPreview):
            raise ValueError("只读行情不能保存为回测结果")
        frames = tape.frames
        # Display samples only. The metrics above always use every bar.
        curve = [round(frames[round(i * (len(frames) - 1) / 239)].pnl, 2) for i in range(240)]
        coverage = (tape.bars[0].time.date().isoformat(), tape.bars[-1].end.date().isoformat())
        base = frames[-1].benchmark_equity
        return cls(
            tape.spec,
            round(frames[-1].pnl, 2),
            round(min(f.drawdown for f in frames), 2),
            frames[-1].count,
            curve,
            tape.version,
            created,
            key,
            tape.market,
            tape.span,
            len(frames),
            tape.dataset,
            coverage,
            (base / tape.starting_cash - 1) * 100 if base is not None else None,
            (frames[-1].equity - base) / tape.starting_cash * 100 if base is not None else None,
            (tape.analysis or {}).get("reference_id", ""),
        )

    @classmethod
    def decode(cls, raw, root=ROOT):
        spec = raw["spec"]
        if "indicator" in spec:
            from .rules import parse_plan
            spec = parse_plan(json.dumps(spec))
        else:
            spec = StrategySpec(**spec)
        result = cls(**{**raw, "spec": spec, "span": Span(**raw.get("span", {})),
                        "coverage": tuple(raw.get("coverage", ()))})
        if not (is_stock(result.market) or is_global_stock(result.market)):
            raise ValueError("实验摘要标的代码无效")
        periods = GLOBAL_ALL_PERIODS if is_global_stock(result.market) else CNPERIODS
        if (result.span.period not in periods
                or (result.is_plan and (not is_stock(result.market) or result.span.period != "1d"))
                or len(result.coverage) != 2):
            raise ValueError("策略回放的标的、周期或日期无效")
        dates = (*result.coverage, result.span.start, result.span.end)
        if any(date.fromisoformat(value).isoformat() != value for value in dates if value):
            raise ValueError("策略回放的日期无效")
        if (not result.coverage[0] or result.coverage[0] > result.coverage[1]
                or (result.span.start and result.span.end and result.span.start > result.span.end)):
            raise ValueError("策略回放的日期区间无效")
        if result.benchmark_pct is not None or result.excess_pct is not None:
            if any(type(x) not in (int, float) or not isfinite(x) for x in (result.benchmark_pct, result.excess_pct)):
                raise ValueError("基准摘要损坏")
        if (type(result.count) is not int or result.count <= 0
                or not isinstance(result.curve, list) or len(result.curve) != 240
                or any(type(v) not in (int, float) or not isfinite(v) for v in [*result.curve, result.pnl,
                                                                                result.drawdown])
                or type(result.fills) is not int
                or any(not isinstance(s, str) for s in (result.engine, result.created, result.key,
                                                        result.dataset, result.reference_id))):
            raise ValueError("实验摘要损坏")
        return result
