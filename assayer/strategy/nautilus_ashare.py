"""NautilusTrader A-share target-position execution for every local strategy.
  - Custom AShareFeeModel (0.025% commission min 5 CNY + 0.05% sell stamp tax)
  - Realistic open-price slippage via QuoteTick bid/ask spread (±0.1%)
  - A-share T+1 lot tracking, board price limits (±10%/±20%/±30%), lot rounding
  - Final cash cross-verification against NautilusTrader's own account ledger
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite
from typing import NamedTuple

import numpy as np
import pandas as pd
from nautilus_trader.config import StrategyConfig
from nautilus_trader.execution import FeeModel
from nautilus_trader.model import Money, OrderSide, Price, Quantity, QuoteTick
from nautilus_trader.trading import Strategy

from ..market import corporate_actions

START_CASH = 1_000_000.0
COMMISSION = 0.00025
MIN_COMMISSION = 5.0
STAMP_TAX = 0.0005
SLIPPAGE = 0.001
REBALANCE_BAND = 0.02
CENT = Decimal("0.01")


def limit_pct(code: str) -> float:
    raw = code[2:] if len(code) == 8 and code[:2].lower() in ("sh", "sz", "bj") else code
    if raw.startswith(("300", "301", "688", "689")):
        return 0.20
    if raw.startswith(("8", "4", "92")):
        return 0.30
    return 0.10


def price_limits(previous: float, rate: float) -> tuple[float, float]:
    """Daily lower and upper prices. Round the exchange reference before applying the band."""
    reference = Decimal(str(previous)).quantize(CENT, rounding=ROUND_HALF_UP)
    change = reference * Decimal(str(rate))
    lower = (reference - change).quantize(CENT, rounding=ROUND_HALF_UP)
    upper = (reference + change).quantize(CENT, rounding=ROUND_HALF_UP)
    return float(max(CENT, min(lower, reference - CENT))), float(max(upper, reference + CENT))


class OpeningQuote(NamedTuple):
    bid: float
    ask: float
    limit_down: bool
    limit_up: bool
    budget_ask: float
    has_reference: bool = True


def trading_band(previous, rate, opening, high, low, close):
    """Validate exchange prices before computing either side of the simulated spread."""
    if (not all(isfinite(x) for x in (opening, high, low, close))
            or not 0 < low <= min(opening, close) <= max(opening, close) <= high):
        raise ValueError("原价日线无效")
    if previous is None:
        return 0.0, float("inf")
    if not isfinite(previous) or previous <= 0:
        raise ValueError("涨跌停参考价无效")
    lower, upper = price_limits(previous, rate)
    if not lower <= opening <= upper:
        raise ValueError("开盘价超出模型涨跌停范围，请核对原价、公司行动及交易制度")
    if not lower <= close <= upper:
        raise ValueError("收盘价超出模型涨跌停范围，请核对原价、公司行动及交易制度")
    if low < lower or high > upper:
        raise ValueError("日内高低价超出模型涨跌停范围，请核对原价、公司行动及交易制度")
    return lower, upper


def opening_quote(open_px: float, previous: float | None, rate: float, slippage: float,
                  *, high=None, low=None, close=None) -> OpeningQuote:
    """Use only opening information for sizing. Daily extrema constrain fills, never orders."""
    lower, upper = trading_band(previous, rate, open_px, high if high is not None else open_px,
                                low if low is not None else open_px, close if close is not None else open_px)
    bid = max(lower, 0.0001, round(open_px * (1 - slippage), 4))
    ask = min(upper, round(open_px * (1 + slippage), 4))
    return OpeningQuote(max(low, bid) if low is not None else bid,
                        min(high, ask) if high is not None else ask,
                        open_px == lower, open_px == upper, ask, previous is not None)


def lot_size_for(code: str) -> int:
    raw = code[2:] if len(code) == 8 and code[:2].lower() in ("sh", "sz", "bj") else code
    return 200 if raw.startswith("688") else 100


def previous_traded_close(frame, start):
    for i in range(start - 1, -1, -1):
        volume = frame.volume.iloc[i]
        if np.isfinite(volume) and volume > 0:
            return float(frame.close.iloc[i])
    return None


def execution_window(signals, raw, actions, start):
    """Bind the price series and events to exactly the dates being scored."""
    if raw is None:
        if actions:
            raise ValueError("公司行动需要未复权的成交行情")
        raw = signals
    if len(raw) != len(signals) or not (raw.date.to_numpy() == signals.date.to_numpy()).all():
        raise ValueError("原始成交行情与指标日期不一致")
    first = int(raw.date.iloc[start - 1].strftime("%Y%m%d")) if start else 0
    last = int(raw.date.iloc[-1].strftime("%Y%m%d"))
    events = [e for e in actions if first < e[0] <= last]
    return raw.iloc[start:], previous_traded_close(raw, start), events


@dataclass
class _Market:
    ticks: list[QuoteTick]
    meta_by_ts: dict[int, tuple[int, bool | None]]
    base_dates: pd.Series
    dates: list[int]
    opens: np.ndarray
    highs: np.ndarray
    lows: np.ndarray
    closes: np.ndarray
    volumes: np.ndarray
    tradable: np.ndarray
    schedule: dict[int, list[tuple]]
    quotes: dict[int, OpeningQuote]
    transfer_price: Price


def _interval_times(base_dates, intraday_bars, i):
    day_ts = int(base_dates.iloc[i].value)
    open_ts = day_ts + 9 * 3600 * 1_000_000_000 + 30 * 60 * 1_000_000_000
    close_ts = day_ts + 15 * 3600 * 1_000_000_000
    if intraday_bars:
        bar = intraday_bars[i]
        if (bar.time.date() != base_dates.iloc[i].date() or bar.end.date() != bar.time.date()
                or bar.time >= bar.end or (i and bar.time < intraday_bars[i - 1].end)):
            raise ValueError("分时撮合区间与交易日期不一致或存在重叠")
        open_ts = int(bar.time.timestamp()) * 1_000_000_000
        close_ts = int(bar.end.timestamp()) * 1_000_000_000 - 1
    return open_ts, close_ts


def _prepare_market(inst_id, df, lim, previous_close, actions, intraday_bars) -> _Market:
    # Each interval has an opening quote and a closing mark. Limits and T+1
    # advance by trading date, including when there are many bars per session.
    depth = Quantity.from_int(100_000_000)
    ticks = []
    meta_by_ts: dict[int, tuple[int, bool | None]] = {}
    base_dates = pd.to_datetime(df["date"])
    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float, copy=True)
    volumes = df["volume"].to_numpy(dtype=float)
    tradable = np.isfinite(volumes) & (volumes > 0)
    n_bars = len(df)
    dates = [int(d.strftime("%Y%m%d")) for d in base_dates]
    schedule = corporate_actions.schedule(dates, actions)
    if intraday_bars and len(intraday_bars) != n_bars:
        raise ValueError("分时行情与撮合时间不一致")
    # Inventory credits on the venue are separate from strategy orders. Their
    # nominal book value is reversed in the cash reconciliation below.
    transfer_price = Price.from_str("0.0100")

    prior = mark = previous_close
    quotes = {}
    for i in range(n_bars):
        if i and dates[i] != dates[i - 1]:
            prior = mark
        if i in schedule:
            prior = mark = corporate_actions.reference(prior, schedule[i])
        if tradable[i]:
            quotes[i] = opening_quote(opens[i], prior, lim, SLIPPAGE,
                                      high=highs[i], low=lows[i], close=closes[i])
            mark = closes[i]
        elif mark is not None:
            # A suspension placeholder cannot move the mark or the next price-limit anchor.
            closes[i] = mark
        open_ts, close_ts = _interval_times(base_dates, intraday_bars, i)
        if i in schedule:
            ts = open_ts - 1_000_000_000
            ticks.append(QuoteTick(inst_id, transfer_price, transfer_price, depth, depth, ts, ts))
            meta_by_ts[ts] = (i, None)
        if tradable[i]:
            quote = quotes[i]
            ticks.append(QuoteTick(
                inst_id, Price(quote.bid, precision=4), Price(quote.ask, precision=4),
                depth, depth, open_ts, open_ts,
            ))
            meta_by_ts[open_ts] = (i, False)
        close_px = max(0.0001, round(closes[i], 4))
        ticks.append(QuoteTick(
            inst_id, Price(close_px, precision=4), Price(close_px, precision=4),
            depth, depth, close_ts, close_ts,
        ))
        meta_by_ts[close_ts] = (i, True)
    return _Market(ticks, meta_by_ts, base_dates, dates, opens, highs, lows, closes,
                   volumes, tradable, schedule, quotes, transfer_price)


@dataclass
class _Ledger:
    cash: float
    peak_equity: float = field(init=False)
    last_equity: float = field(init=False)
    trades: int = 0
    blocked: int = 0
    blocked_reasons: dict[str, int] = field(default_factory=dict)
    fees_paid: float = 0.0
    max_dd: float = 0.0
    lots: list[list[int]] = field(default_factory=list)  # [trading date, shares]
    day_events: list[str] = field(default_factory=list)
    day_fill: dict | None = None
    current_day: int = 0
    transfer: int = 0
    transfer_count: int = 0
    journal: list[dict] = field(default_factory=list)
    day_actions: list[dict] = field(default_factory=list)

    def __post_init__(self):
        self.peak_equity = self.last_equity = self.cash

    def total_shares(self) -> int:
        return sum(s for _, s in self.lots)

    def block(self, reason, message):
        self.blocked += 1
        counts = self.blocked_reasons
        counts[reason] = counts.get(reason, 0) + 1
        self.day_events.append(message)

    def begin_bar(self, i):
        self.current_day = i
        self.day_events = []
        self.day_fill = None
        self.day_actions = []


class AShareFeeModel(FeeModel):
    @classmethod
    def for_ledger(cls, ledger: _Ledger):
        model = cls()
        model._ledger = ledger
        return model

    def get_commission(self, order, fill_qty, fill_px, inst):
        if self._ledger.transfer:
            return Money(0, inst.quote_currency)
        notional = float(fill_qty) * float(fill_px)
        fee = max(MIN_COMMISSION, notional * COMMISSION)
        if order.side == OrderSide.SELL:
            fee += notional * STAMP_TAX
        return Money(round(fee, 2), inst.quote_currency)


class AShareTargetStrategy(Strategy):
    @classmethod
    def for_run(cls, inst_id, lot, market: _Market, ledger: _Ledger, targets, *,
                buy_hold, curve, snapshots, order_indices):
        # The native constructor accepts only StrategyConfig.
        self = cls(StrategyConfig())
        self._inst_id = inst_id
        self._lot = lot
        self._market = market
        self._ledger = ledger
        self._targets = targets
        self._buy_hold = buy_hold
        self._curve = curve
        self._snapshots = snapshots
        self._order_indices = order_indices
        return self

    def on_start(self):
        self.subscribe_quotes(self._inst_id)

    def on_order_filled(self, event):
        state, market = self._ledger, self._market
        qty = int(event.last_qty)
        px = float(event.last_px)
        fee = float(event.commission.as_double()) if event.commission is not None else 0.0
        amount = qty * px
        if state.transfer:
            signed = qty if event.order_side == OrderSide.BUY else -qty
            if signed != state.transfer or px != float(market.transfer_price) or fee:
                raise ValueError("公司行动股数入账异常")
            state.transfer = 0
            state.transfer_count += 1
            return
        day_i = market.dates[state.current_day]
        if event.order_side == OrderSide.BUY:
            state.cash -= amount + fee
            state.fees_paid += fee
            state.lots.append([day_i, qty])
            state.trades += 1
            state.day_fill = {"side": 1, "shares": qty, "price": px, "fee": fee}
            state.day_events.append(f"买入 {qty}股 @ {px:.2f} (佣金 {fee:.2f}元)")
        else:
            state.cash += amount - fee
            state.fees_paid += fee
            remain = qty
            for batch in state.lots:
                if remain == 0:
                    break
                if batch[0] < day_i:
                    take = min(batch[1], remain)
                    batch[1] -= take
                    remain -= take
            state.lots = [b for b in state.lots if b[1] > 0]
            state.trades += 1
            state.day_fill = {"side": -1, "shares": qty, "price": px, "fee": fee}
            state.day_events.append(f"卖出 {qty}股 @ {px:.2f} (佣金+印花税 {fee:.2f}元)")

    def on_quote(self, tick):
        state, market = self._ledger, self._market
        i, is_close = market.meta_by_ts[tick.ts_event]
        if state.transfer:
            raise ValueError("公司行动股数未完成入账")
        if is_close is None or (i not in market.schedule and (not is_close or not market.tradable[i])):
            state.begin_bar(i)
        if is_close is None:
            self._settle(i)
            return
        can_order = self._order_indices is None or i in self._order_indices
        if not market.tradable[i]:
            state.day_events.append("停牌或无有效成交量，仅估值")
            if can_order and (self._targets[i] > 0) != bool(state.total_shares()):
                state.block("no_volume", "当日不可成交")
        if is_close:
            self._mark(i)
        elif can_order and not (self._buy_hold and state.trades):
            self._rebalance(i)

    def _settle(self, i):
        state, market = self._ledger, self._market
        held = state.total_shares()
        entries = corporate_actions.settle(held, state.cash, market.schedule[i])
        for item in entries:
            state.cash += item["dividend"] - item["cost"]
            state.day_events.append(
                f"公司行动 · 分红 {item['dividend']:.2f} 元，送转 {item['bonus']} 股，"
                f"配股 {item['rights']} 股，支出 {item['cost']:.2f} 元")
        if entries:
            state.day_actions = entries
            state.journal.extend(entries)
            new = entries[-1]["after"]
            # All entitlements derive from the previous close's holdings.
            state.lots = [[market.dates[i] - 1, new]] if new else []
            if new != held:
                state.transfer = new - held
                self.submit_order(self.order_factory.market(
                    self._inst_id, OrderSide.BUY if new > held else OrderSide.SELL,
                    Quantity.from_int(abs(new - held))))

    def _rebalance(self, i):
        state, market = self._ledger, self._market
        lot = self._lot
        open_px = market.opens[i]
        quote = market.quotes[i]
        if not quote.has_reference:
            if self._targets[i] > 0:
                state.block("no_previous", "缺少有效前收，暂停建仓")
            return
        held = state.total_shares()
        equity_open = state.cash + held * open_px
        diff = self._targets[i] * equity_open - held * open_px
        # Tolerance applies only to resizing an existing position.
        band = REBALANCE_BAND * equity_open if held and self._targets[i] > 0 else 0.0
        if diff > band:
            if quote.limit_up:
                state.block("limit_up", f"开盘 {open_px:.2f} 达到涨停价，按日线规则不买入")
            else:
                ask_px = quote.budget_ask
                budget = min(diff, max(0.0, state.cash - MIN_COMMISSION) / (1.0 + COMMISSION))
                n = int(budget // (ask_px * lot)) * lot
                if n > 0:
                    est_fee = round(max(MIN_COMMISSION, n * ask_px * COMMISSION), 2)
                    if n * ask_px + est_fee > state.cash:
                        n = max(0, n - lot)
                if n > 0:
                    self.submit_order(self.order_factory.market(
                        self._inst_id, OrderSide.BUY, Quantity.from_int(n),
                    ))
                else:
                    state.block("lot_or_cash", "目标金额或可用现金不足以买入一手")
        elif diff < -band:
            sellable = sum(s for d, s in state.lots if d < market.dates[i])
            want = int(np.ceil(-diff / open_px / lot)) * lot
            n = min(want, sellable, held)
            if n <= 0 and held > 0:
                state.block("t_plus_one", "⛔ T+1: 当日买入的股票今天不能卖, 明日再试")
            elif quote.limit_down:
                state.block("limit_down", f"开盘 {open_px:.2f} 达到跌停价，按日线规则不卖出")
            elif n > 0:
                self.submit_order(self.order_factory.market(
                    self._inst_id, OrderSide.SELL, Quantity.from_int(n),
                ))

    def _mark(self, i):
        state, market = self._ledger, self._market
        held = state.total_shares()
        equity = state.cash + held * market.closes[i]
        state.last_equity = equity
        state.peak_equity = max(state.peak_equity, equity)
        dd = (state.peak_equity - equity) / state.peak_equity * 100.0
        state.max_dd = max(state.max_dd, dd)
        if self._curve is not None:
            self._curve.append(equity)
        if self._snapshots is not None:
            self._snapshots.append({
                "gen": 0,
                "date": market.base_dates.iloc[i].strftime("%Y-%m-%d"),
                "bar": i + 1,
                "total": len(self._targets),
                "open": float(market.opens[i]),
                "high": float(market.highs[i]),
                "low": float(market.lows[i]),
                "close": float(market.closes[i]),
                "volume": float(market.volumes[i]),
                "target": float(self._targets[i]),
                "shares": held,
                "cash": state.cash,
                "equity": equity,
                "trades": state.trades,
                "blocked": state.blocked,
                "fees_paid": state.fees_paid,
                "max_dd": state.max_dd,
                "events": tuple(state.day_events),
                "actions": state.day_actions,
                "fill": state.day_fill,
            })


def _report(engine, venue, state: _Ledger, transfer_price, raw_code, targets, starting_cash):
    import nautilus_trader as nt

    # Cross-verify independent ledger against NautilusTrader's own account & fills report
    account_df = engine.generate_account_report(venue=venue)
    engine_cash = float(account_df.iloc[-1].total)
    journal = state.journal
    engine_cash += sum(a["dividend"] - a["cost"] + (a["after"] - a["before"]) * float(transfer_price)
                       for a in journal)
    if state.transfer or state.cash < -0.005:
        raise ValueError("公司行动未结清或策略现金透支")
    if abs(engine_cash - state.cash) > 0.10:
        raise ValueError(
            f"Nautilus 账本核对失败：引擎现金 {engine_cash:,.2f} != 逐笔重算 {state.cash:,.2f}"
        )
    fills_df = engine.generate_order_fills_report()
    if len(fills_df) != state.trades + state.transfer_count:
        raise ValueError(
            f"Nautilus 成交笔数核对失败：引擎 {len(fills_df)} 笔 != 记录 {state.trades} 笔"
        )

    return {
        "code": raw_code,
        "engine": f"NautilusTrader {nt.__version__}",
        "trades": state.trades,
        "actions": journal,
        "blocked": state.blocked,
        "blocked_reasons": state.blocked_reasons,
        "execution": "filled" if state.trades else "unfilled" if (targets > 0).any() else "cash",
        "final_equity": state.last_equity,
        "final_cash": state.cash,
        "fees_paid": state.fees_paid,
        "max_dd": state.max_dd,
        "return_pct": (state.last_equity / starting_cash - 1.0) * 100.0,
    }


def run_backtest(
    code: str,
    target_positions: pd.Series,
    df: pd.DataFrame,
    *,
    starting_cash: float = START_CASH,
    previous_close: float | None = None,
    actions=(),
    buy_hold: bool = False,
    curve: list[float] | None = None,
    snapshots: list[dict] | None = None,
    intraday_bars=(),
    order_indices=None,
) -> dict:
    """Execute a target-position series (0..1) through NautilusTrader BacktestEngine."""
    from nautilus_trader.backtest import BacktestEngine
    from nautilus_trader.common import LogLevel
    from nautilus_trader.config import BacktestEngineConfig, LoggerConfig
    from nautilus_trader.model import AccountType, Currency, Equity, InstrumentId, OmsType, Symbol, Venue

    raw_code = code[2:] if len(code) == 8 and code[:2].lower() in ("sh", "sz", "bj") else code
    target = pd.Series(np.asarray(target_positions, dtype=float), index=df.index).fillna(0.0).clip(0.0, 1.0)
    lim = limit_pct(raw_code)
    lot = lot_size_for(raw_code)
    cny = Currency.from_str("CNY")
    venue = Venue("SIM")
    instrument = Equity(
        instrument_id=InstrumentId.from_str(f"{raw_code}.SIM"),
        raw_symbol=Symbol(raw_code),
        currency=cny,
        price_precision=4,
        price_increment=Price.from_str("0.0001"),
        ts_event=0,
        ts_init=0,
        lot_size=Quantity.from_int(lot),
    )
    market = _prepare_market(instrument.id, df, lim, previous_close, actions, intraday_bars)
    targets = target.to_numpy(dtype=float)
    ledger = _Ledger(float(starting_cash))
    strategy = AShareTargetStrategy.for_run(
        instrument.id, lot, market, ledger, targets, buy_hold=buy_hold, curve=curve,
        snapshots=snapshots, order_indices=order_indices,
    )
    engine = BacktestEngine(config=BacktestEngineConfig(
        logging=LoggerConfig(stdout_level=LogLevel.ERROR),
    ))
    try:
        engine.add_venue(
            venue=venue,
            oms_type=OmsType.NETTING,
            account_type=AccountType.CASH,
            # The venue cannot post dividends directly. The strategy's cash
            # ledger alone caps order size, including the cash reserved for fees.
            allow_cash_borrowing=bool(market.schedule),
            starting_balances=[Money(starting_cash, cny)],
            base_currency=cny,
            default_leverage=Decimal(1),
            fee_model=AShareFeeModel.for_ledger(ledger),
        )
        engine.add_instrument(instrument)
        engine.add_data(market.ticks)
        engine.add_strategy(strategy)
        engine.run()
        return _report(engine, venue, ledger, market.transfer_price, raw_code, targets, starting_cash)
    finally:
        engine.dispose()
