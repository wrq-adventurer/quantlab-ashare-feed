"""Strategy specifications, dataset fingerprints, and unified equity playback."""
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from .. import ROOT
from ..market.global_market import global_currency, is_global_stock
from ..market.series import Candle, Span, candles
from ..market.stocks import is_stock

START = 1_000_000
GLOBAL_ORDER_SHARES = 100  # Fixed HK/US simulation size, independent of exchange board lots.


@dataclass(frozen=True, slots=True)
class StrategySpec:
    name: str = "双均线基准"
    fast: int = 10
    slow: int = 20

    def __post_init__(self):
        if (not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 24
                or not self.name.isprintable()):
            raise ValueError("名称请使用 1 至 24 个可显示字符")
        if type(self.fast) is not int or type(self.slow) is not int:
            raise ValueError("周期必须是整数")
        if not 2 <= self.fast < self.slow <= 250:
            raise ValueError("周期应满足 2 ≤ 快线 < 慢线 ≤ 250")

    @property
    def label(self):
        return f"EMA {self.fast}/{self.slow}"


@dataclass(frozen=True, slots=True)
class StudyPreview:
    """Price-only indicator view with no simulated account or savable result."""
    market: str
    spec: StrategySpec
    span: Span
    bars: tuple[Candle, ...]
    events: tuple = ()

    @property
    def frames(self):
        return self.bars


@lru_cache(maxsize=2)
def _execution_code(ashare):
    pkg = Path(__file__).resolve().parents[1]
    files = (
        "market/series.py",
        "strategy/tape.py",
        "strategy/ashare_ema.py",
        "strategy/rules.py",
        "strategy/indicators.py",
        "strategy/ledger_tape.py",
    )
    if ashare:
        files += ("strategy/nautilus_ashare.py", "market/corporate_actions.py", "market/adjust.py")
    else:
        files += ("market/global_store.py",)
    return tuple(sha256((pkg / rel).read_bytes()).hexdigest() for rel in files)


@lru_cache(maxsize=128)
def _window(root, market, span, source_id):
    """Resolve actual trading bounds once per immutable price and suspension snapshot."""
    if is_stock(market):
        from .checks import market_bars
        rows = market_bars(root, market, span, "none")
    else:
        rows = candles(root, market, span)
    if not rows:
        return ()
    return rows[0].time.isoformat(), rows[-1].end.isoformat(), len(rows)


def market_file_digests(root, *names):
    folder = Path(root) / "market" / "ashares"
    return tuple(sha256(path.read_bytes()).hexdigest() if path.is_file() else None
                 for path in (folder / name for name in names))


def equity_dataset(root, market, span, mode):
    """Identify inputs shared by comparable strategies, independently of their parameters."""
    import sys
    import nautilus_trader as nt
    import talib
    from .diagnostics import fingerprint

    if is_stock(market):
        from ..market import adjust
        from . import nautilus_ashare as engine
        from ..market.bulk import market_snapshot
        from ..market.series import cn_metadata, native, verified_cn_digest

        with market_snapshot(root):
            feeds = cn_metadata(root, market)
            if base := native(span.period):
                if base not in feeds:
                    return ""
            digest = verified_cn_digest(root, market, base, feeds[base])
            source = adjust.dataset_tag(root, digest, mode, market)
            prior = verified_cn_digest(root, market, "1d", feeds["1d"]) if base != "1d" else None
            references = market_file_digests(root, "suspensions.csv", "universe.csv")
            source = fingerprint([source, prior, references])
            bounds = _window(root, market, span, (source, feeds[base]["start"], feeds[base]["end"]))
        rules = (engine.START_CASH, engine.COMMISSION, engine.MIN_COMMISSION, engine.STAMP_TAX,
                 engine.SLIPPAGE, engine.REBALANCE_BAND, engine.limit_pct(market),
                 engine.lot_size_for(market), talib.__version__)
    elif is_global_stock(market):
        from ..market.global_store import (
            global_folder, global_metadata, global_native_period, verified_global_digest,
        )
        from ..market.commit import snapshot

        with snapshot(global_folder(root, market)):
            feeds = global_metadata(root, market)
            base = global_native_period(span.period, feeds)
            if base not in feeds:
                return ""
            source = verified_global_digest(root, market, base, feeds[base])
            bounds = _window(root, market, span, source)
        rules = (START, global_currency(market), GLOBAL_ORDER_SHARES, "auto", talib.__version__)
    else:
        return ""
    identity = [market, base, span.period, span.start, span.end, bounds, source, rules,
                nt.__version__, sys.version_info[:3], _execution_code(is_stock(market))]
    return "equity:" + fingerprint(identity)


def _record_global_ema(spec, market, root, span, adjust, *, study=False):
    from decimal import Decimal
    import nautilus_trader as nt
    from nautilus_trader.backtest import BacktestEngine
    from nautilus_trader.common import LogLevel
    from nautilus_trader.config import BacktestEngineConfig, LoggerConfig, StrategyConfig
    from nautilus_trader.execution import MakerTakerFeeModel
    from nautilus_trader.model import (
        AccountType, Currency, Equity, InstrumentId, Money, OmsType,
        OrderSide, Price, Quantity, QuoteTick, Symbol, Venue,
    )
    from nautilus_trader.trading import Strategy

    from .checks import price_frame
    from .ashare_ema import _ema_plan
    from .ledger_tape import AssistantTape
    from ..market.global_store import global_folder
    from ..market.commit import snapshot
    from .signals import record_signals

    with snapshot(global_folder(root, market)):
        bars = candles(root, market, span)
        dataset = equity_dataset(root, market, span, adjust)
    if not bars:
        raise ValueError("所选时段没有行情，请改选交易日")

    frame = price_frame(bars)
    plan = _ema_plan(spec)
    if study and len(frame) <= plan.min_bars:
        return StudyPreview(market, spec, span, tuple(bars))
    plan.require_ready(frame, unit="日线" if span.period == "1d" else f"{span.period} K 线")
    targets = plan.function(frame).to_numpy()

    currency_code = global_currency(market)
    currency = Currency.from_str(currency_code)
    venue = Venue("SIM")
    instrument = Equity(
        instrument_id=InstrumentId.from_str(f"{market[2:]}.SIM"),
        raw_symbol=Symbol(market[2:]),
        currency=currency,
        price_precision=2,
        price_increment=Price.from_str("0.01"),
        ts_event=0,
        ts_init=0,
        lot_size=Quantity.from_int(GLOBAL_ORDER_SHARES),
    )

    depth = Quantity.from_int(1_000_000)
    quotes, expected = [], {}
    for idx, bar in enumerate(bars):
        start_ns = int(bar.time.timestamp()) * 1_000_000_000
        end_ns = int(bar.end.timestamp()) * 1_000_000_000 - 1
        for ts, px_cents, closing in ((start_ns, bar.open, False), (end_ns, bar.close, True)):
            px = Price(px_cents / 100, precision=2)
            quotes.append(QuoteTick(instrument.id, px, px, depth, depth, ts, ts))
            expected[ts] = (idx, px_cents, closing)

    class GlobalEMA(Strategy):
        def __init__(self):
            super().__init__(StrategyConfig())
            self.seen_closes = 0

        def on_start(self):
            self.subscribe_quotes(instrument.id)

        def on_quote(self, tick):
            idx, _, closing = expected[tick.ts_event]
            if closing:
                self.seen_closes += 1
                return
            want = GLOBAL_ORDER_SHARES if targets[idx] > 0 else 0
            held = round(float(self.portfolio.net_position(instrument.id)))
            if held < want:
                self.submit_order(self.order_factory.market(
                    instrument.id, OrderSide.BUY, instrument.make_qty(Decimal(want - held)),
                ))
            elif held > want:
                self.submit_order(self.order_factory.market(
                    instrument.id, OrderSide.SELL, instrument.make_qty(Decimal(held - want)),
                ))

    strategy = GlobalEMA()
    engine = BacktestEngine(config=BacktestEngineConfig(
        logging=LoggerConfig(stdout_level=LogLevel.ERROR)))
    try:
        engine.add_venue(
            venue=venue, oms_type=OmsType.NETTING, account_type=AccountType.CASH,
            starting_balances=[Money(START, currency)], base_currency=currency,
            default_leverage=Decimal(1),
            fee_model=MakerTakerFeeModel(maker_rate=Decimal(0), taker_rate=Decimal(0)),
        )
        engine.add_instrument(instrument)
        engine.add_data(quotes)
        engine.add_strategy(strategy)
        engine.run()
        if strategy.seen_closes != len(bars):
            raise ValueError("引擎未收到全部历史报价")
        report = engine.generate_order_fills_report()
        account = engine.generate_account_report(venue=venue)
    finally:
        engine.dispose()

    fills_by_idx = {}
    for row in report.itertuples():
        qty = round(float(row.filled_qty))
        if qty != GLOBAL_ORDER_SHARES or row.side not in ("BUY", "SELL"):
            raise ValueError("回测只支持完整固定股数成交")
        idx, px_cents, _ = expected[row.ts_last.value]
        if round(float(row.avg_px) * 100) != px_cents or idx in fills_by_idx:
            raise ValueError("成交与对应时刻的开盘报价不一致")
        fills_by_idx[idx] = (1 if row.side == "BUY" else -1, qty, px_cents / 100)

    cash = float(START)
    shares = 0
    trades_count = 0
    peak = float(START)
    max_dd = 0.0
    first_open = bars[0].open / 100
    days = []
    for idx, bar in enumerate(bars):
        fill_obj = None
        events = []
        if idx in fills_by_idx:
            side, qty, px = fills_by_idx[idx]
            cash -= side * qty * px
            shares += side * qty
            trades_count += 1
            fill_obj = {"side": side, "shares": qty, "price": px, "fee": 0.0}
            verb = "买入" if side > 0 else "卖出"
            events.append(f"{verb} {qty:,} 股 @ {px:,.2f} {currency_code}")
        close_px = bar.close / 100
        equity = round(cash + shares * close_px, 2)
        peak = max(peak, equity)
        dd_pct = (peak - equity) / peak * 100 if peak > 0 else 0.0
        max_dd = max(max_dd, dd_pct)
        bench_equity = round(float(START) + (close_px - first_open) * GLOBAL_ORDER_SHARES, 2)
        days.append({
            "date": bar.time.date().isoformat(),
            "interval": (bar.time.isoformat(), bar.end.isoformat()),
            "open": bar.open / 100,
            "high": bar.high / 100,
            "low": bar.low / 100,
            "close": close_px,
            "volume": int(bar.volume or 0),
            "target": float(targets[idx]),
            "shares": shares,
            "cash": round(cash, 2),
            "equity": equity,
            "trades": trades_count,
            "fees_paid": 0.0,
            "max_dd": round(max_dd, 4),
            "blocked": 0,
            "fill": fill_obj,
            "events": events,
            "benchmark_equity": bench_equity,
            "actions": [],
        })

    engine_total = float(Decimal(str(account.iloc[-1].total)))
    expected_total = round(cash + shares * (bars[-1].close / 100), 2)
    if abs(round(cash, 2) - round(engine_total, 2)) > 0.02 and abs(expected_total - round(engine_total, 2)) > 0.02:
        raise ValueError("逐笔重算与引擎期末账户余额不一致，已停止回放")

    record_signals(days, plan.signals(frame), frame.date, 0)
    checks = [("成交与账本", f"NautilusTrader 现金账户成交 {trades_count} 笔，期末现金 {cash:,.2f} {currency_code} 已核对。")]
    return AssistantTape.from_days(market, plan, days, float(START), checks, span=span,
                                   version=nt.__version__, dataset=dataset, template=spec)


def record(spec=StrategySpec(), market="sh600519", root=ROOT, span=None, adjust="qfq", *, study=False):
    """Run the selected equity market and interval through the unified NautilusTrader ledger."""
    span = span or Span.default(market)
    if is_stock(market):
        from .ashare_ema import record_ema
        return record_ema(spec, market, root, span, adjust, study=study)
    if is_global_stock(market):
        return _record_global_ema(spec, market, root, span, adjust, study=study)
    raise ValueError("未知市场，请先选择已导入的 A 股或港美股标的")
