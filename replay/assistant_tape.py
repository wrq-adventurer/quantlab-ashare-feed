"""Account snapshots and deterministic comparisons shared by evaluation and playback."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from .agent_rules import Plan, indicator_lines
from .series import CST, Candle, Span
from .strategy_signals import PriorClose

if TYPE_CHECKING:
    from .tape import StrategySpec


@dataclass(frozen=True, slots=True)
class Trade:
    side: int
    shares: int
    price: float
    fee: float


@dataclass(frozen=True, slots=True)
class Session:
    time: datetime
    close: int
    target: float
    shares: int
    cash: float
    equity: float
    pnl: float
    count: int
    fees: float
    max_drawdown: float
    drawdown: float
    blocked: int
    fills: tuple[Trade, ...]
    messages: tuple[str, ...]
    signal: tuple[tuple[float | None, float | None, bool], ...]
    benchmark_equity: float | None = None
    actions: tuple[dict, ...] = ()


@dataclass(frozen=True, slots=True)
class AssistantTape:
    market: str
    plan: Plan
    starting_cash: float
    span: Span
    bars: tuple[Candle, ...]
    frames: tuple[Session, ...]
    events: tuple[int, ...]
    checks: tuple[tuple[str, str], ...]
    version: str
    dataset: str
    analysis: dict | None = None
    prior: PriorClose | None = None
    template: StrategySpec | None = None

    def previous_close(self, index):
        return self.frames[index - 1] if index else self.prior

    def averages(self, xs, scale=1):
        """Both charts use the recorded decision inputs, including warmup and adjustment."""
        condition = self.plan.buy
        if condition.indicator not in ("MA", "EMA"):
            return []
        lines = indicator_lines(condition.indicator)
        overlays = []
        for index, token in enumerate((condition.line, condition.target)):
            if token in lines:
                values = (self.frames[i].signal[0][index] for i in xs)
                overlays.append((condition.display_name(token),
                                 [v * scale if v is not None else None for v in values]))
        return overlays

    @property
    def spec(self):
        return self.template or self.plan

    @classmethod
    def from_days(cls, market, plan, days, starting_cash, checks, *, span, version, dataset,
                  analysis=None, template=None):
        if not days:
            raise ValueError("回测没有可回放的交易日")
        if template and plan.ema_periods != (template.fast, template.slow):
            raise ValueError("双均线配置与回放策略不一致")
        bars, frames, events = [], [], []
        peak = starting_cash
        for day in days:
            start = datetime.fromisoformat(day["date"]).replace(hour=9, minute=30, tzinfo=CST)
            end = start.replace(hour=15, minute=0)
            if template:
                start, end = map(datetime.fromisoformat, day["interval"])
                if start >= end or start.date().isoformat() != day["date"] or (bars and bars[-1].end > start):
                    raise ValueError("双均线回放时间不一致")
            o, h, l, c = (round(day[key] * 100) for key in ("open", "high", "low", "close"))
            bars.append(Candle(start, end, o, h, l, c, int(day["volume"])))
            fills = (Trade(**day["fill"]),) if day["fill"] else ()
            if day["events"]:
                events.append(len(frames))
            peak = max(peak, day["equity"])
            frames.append(Session(
                time=end, close=c, target=day["target"], shares=day["shares"],
                cash=day["cash"], equity=day["equity"], pnl=day["equity"] - starting_cash,
                count=day["trades"], fees=day["fees_paid"], max_drawdown=day["max_dd"],
                drawdown=day["equity"] - peak, blocked=day["blocked"], fills=fills,
                messages=tuple(day["events"]), signal=tuple(map(tuple, day["signal"])),
                benchmark_equity=day.get("benchmark_equity"),
                actions=tuple(day.get("actions", ())),
            ))
        return cls(market, plan, starting_cash, span, tuple(bars), tuple(frames), tuple(events),
                   tuple(map(tuple, checks)), version, dataset, analysis, PriorClose.read(days), template)

    def snapshot(self):
        days = []
        for bar, frame in zip(self.bars, self.frames, strict=True):
            days.append({
                "date": bar.time.date().isoformat(), "open": bar.open / 100, "high": bar.high / 100,
                "low": bar.low / 100, "close": bar.close / 100, "volume": bar.volume,
                "target": frame.target, "shares": frame.shares, "cash": frame.cash, "equity": frame.equity,
                "trades": frame.count, "fees_paid": frame.fees, "max_dd": frame.max_drawdown,
                "blocked": frame.blocked, "fill": asdict(frame.fills[0]) if frame.fills else None,
                "events": frame.messages, "signal": frame.signal,
                "benchmark_equity": frame.benchmark_equity,
                "actions": frame.actions,
            })
            if self.template:
                days[-1]["interval"] = [bar.time.isoformat(), bar.end.isoformat()]
        if self.prior:
            days[0]["prior_signal"] = self.prior.snapshot()
        return {"format": 1, "market": self.market, "plan": self.plan.to_dict(), "span": asdict(self.span),
                "days": days, "starting_cash": self.starting_cash, "checks": self.checks,
                "version": self.version, "dataset": self.dataset, "analysis": self.analysis,
                **({"template": asdict(self.template)} if self.template else {})}

    @classmethod
    def from_snapshot(cls, raw):
        from json import dumps
        from .agent_rules import parse_plan

        if not isinstance(raw, dict) or raw.get("format") != 1:
            raise ValueError("策略回放格式不受支持")
        template = None
        if "template" in raw:
            from .tape import StrategySpec
            template = StrategySpec(**raw["template"])
        return cls.from_days(raw["market"], parse_plan(dumps(raw["plan"])), raw["days"],
                             raw["starting_cash"], raw["checks"], span=Span(**raw["span"]),
                             version=raw["version"], dataset=raw["dataset"], analysis=raw.get("analysis"),
                             template=template)


def different_fill_indices(left, right):
    if ((left.analysis or {}).get("comparison_id") != (right.analysis or {}).get("comparison_id")
            or not left.dataset or left.market != right.market or left.dataset != right.dataset
            or left.bars != right.bars or (left.template and not left.dataset.startswith("equity:"))
            or left.starting_cash != right.starting_cash or left.version != right.version):
        raise ValueError("请比较相同标的、相同行情快照和运行环境的两次回测")
    return (i for i, (a, b) in enumerate(zip(left.frames, right.frames, strict=True))
            if a.fills != b.fills)


def first_different_fill(left, right):
    return next(different_fill_indices(left, right), None)
