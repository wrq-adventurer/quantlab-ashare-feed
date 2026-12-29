"""Extended yfinance research data: Financials & Valuation, Options/IV, Holders/Insiders, and Live WebSocket Quotes.

Deliberately excludes analyst consensus / earnings surprise endpoints per user specification.
"""
from __future__ import annotations

from datetime import datetime
import math
import re
import threading

from . import global_market as gm

# Statement row definitions: (display_label, unit_mode, candidate_yfinance_row_names)
INCOME_ROWS = (
    ("营业总收入", "money", ("Total Revenue", "Operating Revenue")),
    ("毛利润", "money", ("Gross Profit",)),
    ("营业利润", "money", ("Operating Income", "Total Operating Income As Reported", "EBIT")),
    ("净利润", "money", ("Net Income", "Net Income Common Stockholders",
                      "Net Income From Continuing Operation Net Minority Interest")),
    ("研发费用", "money", ("Research And Development",)),
    ("基本每股收益", "eps", ("Basic EPS", "Diluted EPS")),
)

BALANCE_ROWS = (
    ("资产总计", "money", ("Total Assets",)),
    ("负债合计", "money", ("Total Liabilities Net Minority Interest", "Total Liabilities")),
    ("股东权益", "money", ("Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest")),
    ("现金及等价物", "money", ("Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments")),
    ("总有息债务", "money", ("Total Debt",)),
)

CASHFLOW_ROWS = (
    ("经营现流净额", "money", ("Operating Cash Flow", "Cash Flow From Continuing Operating Activities")),
    ("投资现流净额", "money", ("Investing Cash Flow", "Cash Flow From Continuing Investing Activities")),
    ("筹资现流净额", "money", ("Financing Cash Flow", "Cash Flow From Continuing Financing Activities")),
    ("资本开支", "money", ("Capital Expenditure",)),
    ("自由现金流", "money", ("Free Cash Flow",)),
)

VALUATION_GROUPS = (
    ("估值规模", (
        ("总市值", "marketCap", "money"),
        ("滚动 PE", "trailingPE", "x"),
        ("远期 PE", "forwardPE", "x"),
        ("市净率 PB", "priceToBook", "x"),
        ("股息率", "dividendYield", "raw_pct"),
        ("Beta 系数", "beta", "num"),
    )),
    ("盈利现金", (
        ("ROE", "returnOnEquity", "ratio_pct"),
        ("毛利率", "grossMargins", "ratio_pct"),
        ("营业利润率", "operatingMargins", "ratio_pct"),
        ("净利率", "profitMargins", "ratio_pct"),
        ("自由现金流", "freeCashflow", "money"),
        ("负债权益比", "debtToEquity", "raw_pct"),
    )),
    ("区间筹码", (
        ("52周最高", "fiftyTwoWeekHigh", "price"),
        ("52周最低", "fiftyTwoWeekLow", "price"),
        ("空头占流通", "shortPercentOfFloat", "ratio_pct"),
    )),
)

MAJOR_HOLDER_LABELS = {
    "insidersPercentHeld": ("内部人持股占比", "ratio_pct"),
    "institutionsPercentHeld": ("机构持股占比", "ratio_pct"),
    "institutionsFloatPercentHeld": ("机构占流通股比", "ratio_pct"),
    "institutionsCount": ("持股机构家数", "int"),
}

INSIDER_PURCHASE_LABELS = {
    "Purchases": "近6月买入",
    "Sales": "近6月卖出",
    "Net Shares Purchased (Sold)": "近6月净增减持",
    "Total Insider Shares Held": "内部人总持股",
    "% Net Shares Purchased (Sold)": "净增减持比例",
    "% Buy Shares": "买入占内部人持股",
    "% Sell Shares": "卖出占内部人持股",
}

DEFAULT_STREAM_WATCHLIST = ("NVDA", "AAPL", "MSFT", "TSLA", "0700.HK", "9988.HK")


def _default_ticker_factory(yf_symbol):
    try:
        import yfinance as yf
    except ImportError as exc:
        raise ValueError("缺少 yfinance 依赖，请先安装。") from exc
    return yf.Ticker(yf_symbol)


def _safe_float(val):
    if val is None:
        return None
    if isinstance(val, str) and not val.strip():
        return None
    try:
        num = float(val)
        return None if (math.isnan(num) or math.isinf(num)) else num
    except (ValueError, TypeError):
        return None


def _safe_int(val):
    num = _safe_float(val)
    return None if num is None else int(round(num))


def _col_label(col):
    if hasattr(col, "strftime"):
        return col.strftime("%Y-%m-%d")
    text = str(col)
    return text[:10] if len(text) >= 10 else text


def _extract_statement(df, row_specs, max_cols=4):
    if df is None or getattr(df, "empty", True):
        return {"columns": [], "rows": []}
    cols = list(df.columns)[:max_cols]
    col_labels = [_col_label(c) for c in cols]
    index_map = {str(idx): idx for idx in df.index}
    rows = []
    for label, mode, candidates in row_specs:
        matched_idx = next((index_map[c] for c in candidates if c in index_map), None)
        vals = []
        if matched_idx is not None:
            for c in cols:
                vals.append(_safe_float(df.loc[matched_idx, c]))
        else:
            vals = [None] * len(cols)
        rows.append({"label": label, "mode": mode, "values": vals})
    return {"columns": col_labels, "rows": rows}


def _research_source(raw_symbol, ticker_factory):
    item = gm.normalize_global(raw_symbol)
    ticker = (ticker_factory or _default_ticker_factory)(item.yf_symbol)
    return item, ticker, gm.ticker_info(ticker, item.yf_symbol)


def _checked_frame(ticker, field, symbol):
    frame = getattr(ticker, field, None)
    if frame is not None:
        gm.check_yf_frame(symbol, frame)
        identity = [k for k in frame.columns if str(k).casefold() in ("symbol", "ticker")]
        frame = frame.drop(columns=identity).dropna(how="all")
    return frame


def fetch_global_financials(raw_symbol, *, period="annual", ticker_factory=None):
    """Fetch valuation metrics + 3 financial statements (annual / quarterly / ttm)."""
    item, ticker, info = _research_source(raw_symbol, ticker_factory)

    if period not in ("annual", "quarterly", "ttm"):
        period = "annual"
    prefix = "" if period == "annual" else period + "_"
    inc_df = _checked_frame(ticker, prefix + "income_stmt", item.yf_symbol)
    cf_df = _checked_frame(ticker, prefix + "cash_flow", item.yf_symbol)
    bal_df = _checked_frame(ticker, ("quarterly_" if prefix else "") + "balance_sheet", item.yf_symbol)
    if period == "ttm" and (bal_df is None or bal_df.empty):
        bal_df = _checked_frame(ticker, "balance_sheet", item.yf_symbol)

    valuation = []
    for grp_name, specs in VALUATION_GROUPS:
        entries = []
        for label, key, mode in specs:
            entries.append({"label": label, "key": key, "mode": mode, "value": _safe_float(info.get(key))})
        valuation.append({"group": grp_name, "items": entries})

    statements = {
        "income": _extract_statement(inc_df, INCOME_ROWS),
        "balance": _extract_statement(bal_df, BALANCE_ROWS),
        "cashflow": _extract_statement(cf_df, CASHFLOW_ROWS),
    }
    has_financials = any(value is not None for stmt in statements.values()
                         for row in stmt["rows"] for value in row["values"])
    if not has_financials and not any(x["value"] is not None for group in valuation for x in group["items"]):
        raise ValueError(f"{item.yf_symbol} 暂无有效的财务或估值数据。")
    fin_ccy = str(info.get("financialCurrency") or info.get("currency") or item.currency)
    trade_ccy = str(info.get("currency") or item.currency)
    display_name = item.name if item.name != item.yf_symbol else str(info.get("shortName") or item.yf_symbol)

    return {
        "code": item.code,
        "yf_symbol": item.yf_symbol,
        "name": display_name,
        "region": item.region,
        "currency": trade_ccy,
        "financial_currency": fin_ccy,
        "period": period,
        "price": _safe_float(info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose")),
        "valuation": valuation,
        **statements,
    }


def _compute_max_pain(calls_rows, puts_rows):
    strikes = sorted({r["strike"] for r in calls_rows + puts_rows if r.get("strike") is not None})
    if not strikes:
        return None
    best_strike = None
    min_pain = None
    for s in strikes:
        pain = 0.0
        for c in calls_rows:
            oi = c.get("oi") or 0
            if oi > 0 and s > c["strike"]:
                pain += (s - c["strike"]) * oi
        for p in puts_rows:
            oi = p.get("oi") or 0
            if oi > 0 and p["strike"] > s:
                pain += (p["strike"] - s) * oi
        if min_pain is None or pain < min_pain:
            min_pain = pain
            best_strike = s
    return best_strike


def _extract_option_side(df):
    if df is None or getattr(df, "empty", True):
        return []
    rows = []
    for _, row in df.iterrows():
        strike = _safe_float(row.get("strike"))
        if strike is None:
            continue
        rows.append({
            "contract": str(row.get("contractSymbol") or ""),
            "strike": strike,
            "last": _safe_float(row.get("lastPrice")),
            "bid": _safe_float(row.get("bid")),
            "ask": _safe_float(row.get("ask")),
            "volume": _safe_int(row.get("volume")) or 0,
            "oi": _safe_int(row.get("openInterest")) or 0,
            "iv": _safe_float(row.get("impliedVolatility")),
            "itm": bool(row.get("inTheMoney")),
        })
    rows.sort(key=lambda r: r["strike"])
    return rows


def _window_around_spot(rows, spot, half_window=7):
    if not rows:
        return []
    if spot is None:
        mid = len(rows) // 2
    else:
        mid = min(range(len(rows)), key=lambda i: abs(rows[i]["strike"] - spot))
    lo = max(0, mid - half_window)
    hi = min(len(rows), lo + half_window * 2 + 1)
    lo = max(0, hi - (half_window * 2 + 1))
    return rows[lo:hi]


def fetch_global_options(raw_symbol, *, expiry=None, window=7, ticker_factory=None):
    """Fetch US equity/ETF options chain, IV metrics, Put/Call ratio, and Max Pain."""
    item, ticker, info = _research_source(raw_symbol, ticker_factory)
    spot = _safe_float(info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose"))
    expiries = tuple(getattr(ticker, "options", ()) or ())
    if not expiries:
        return {
            "code": item.code,
            "yf_symbol": item.yf_symbol,
            "name": item.name,
            "currency": item.currency,
            "spot": spot,
            "expiries": [],
            "selected_expiry": "",
            "summary": {},
            "calls": [],
            "puts": [],
            "note": "Yahoo Finance 仅提供美股期权链（港股暂不支持）；可切换 NVDA、AAPL、MSFT 或 TSLA 查看。",
        }

    chosen = expiry if expiry in expiries else expiries[0]
    chain = ticker.option_chain(chosen)
    gm.check_yf_symbol(item.yf_symbol, getattr(chain, "underlying", None))
    calls_all = _extract_option_side(_checked_frame(chain, "calls", item.yf_symbol))
    puts_all = _extract_option_side(_checked_frame(chain, "puts", item.yf_symbol))
    if not calls_all and not puts_all:
        raise ValueError(f"{item.yf_symbol} 暂无有效期权合约。")
    for row in (*calls_all, *puts_all):
        match = re.fullmatch(r"([A-Z.-]+)\d*?\d{6}[CP]\d+", row["contract"].upper())
        if match and match[1].replace(".", "").replace("-", "") != item.yf_symbol.replace("-", ""):
            raise ValueError(f"期权合约与 {item.yf_symbol} 不匹配。")

    call_vol = sum(r["volume"] for r in calls_all)
    put_vol = sum(r["volume"] for r in puts_all)
    call_oi = sum(r["oi"] for r in calls_all)
    put_oi = sum(r["oi"] for r in puts_all)
    pcr_vol = (put_vol / call_vol) if call_vol > 0 else None
    pcr_oi = (put_oi / call_oi) if call_oi > 0 else None

    if spot is None and calls_all:
        itm_calls = [r["strike"] for r in calls_all if r["itm"]]
        spot = itm_calls[-1] if itm_calls else calls_all[len(calls_all) // 2]["strike"]

    atm_call = min(calls_all, key=lambda r: abs(r["strike"] - spot)) if (calls_all and spot is not None) else None
    atm_put = min(puts_all, key=lambda r: abs(r["strike"] - spot)) if (puts_all and spot is not None) else None
    atm_call_iv = atm_call["iv"] if atm_call else None
    atm_put_iv = atm_put["iv"] if atm_put else None
    iv_skew = (atm_put_iv - atm_call_iv) if (atm_put_iv is not None and atm_call_iv is not None) else None
    max_pain = _compute_max_pain(calls_all, puts_all)

    return {
        "code": item.code,
        "yf_symbol": item.yf_symbol,
        "name": item.name,
        "currency": str(info.get("currency") or item.currency),
        "spot": spot,
        "expiries": list(expiries),
        "selected_expiry": chosen,
        "summary": {
            "call_vol": call_vol,
            "put_vol": put_vol,
            "call_oi": call_oi,
            "put_oi": put_oi,
            "pcr_vol": pcr_vol,
            "pcr_oi": pcr_oi,
            "atm_strike": atm_call["strike"] if atm_call else None,
            "atm_call_iv": atm_call_iv,
            "atm_put_iv": atm_put_iv,
            "iv_skew": iv_skew,
            "max_pain": max_pain,
            "total_contracts": len(calls_all) + len(puts_all),
        },
        "calls": _window_around_spot(calls_all, spot, half_window=window),
        "puts": _window_around_spot(puts_all, spot, half_window=window),
        "note": "",
    }


def fetch_global_holders(raw_symbol, *, ticker_factory=None):
    """Fetch major holders breakdown, 6m insider purchase summary, top institutions, and Form 4 trades."""
    item, ticker, _ = _research_source(raw_symbol, ticker_factory)

    # 1. Major holders
    major_rows = []
    mh = _checked_frame(ticker, "major_holders", item.yf_symbol)
    if mh is not None and not getattr(mh, "empty", True):
        for idx, row in mh.iterrows():
            key = str(idx)
            val = _safe_float(row.iloc[0]) if len(row) > 0 else None
            label, mode = MAJOR_HOLDER_LABELS.get(key, (key, "num"))
            if val is None:
                continue
            major_rows.append({"key": key, "label": label, "mode": mode, "value": val})

    # 2. Insider 6m purchase summary
    purchase_rows = []
    ip = _checked_frame(ticker, "insider_purchases", item.yf_symbol)
    if ip is not None and not getattr(ip, "empty", True):
        for _, row in ip.iterrows():
            raw_cat = str(row.iloc[0]) if len(row) > 0 else ""
            shares = _safe_float(row.get("Shares")) if "Shares" in ip.columns else None
            trans = _safe_int(row.get("Trans")) if "Trans" in ip.columns else None
            if shares is None and trans is None:
                continue
            purchase_rows.append({
                "raw": raw_cat,
                "label": INSIDER_PURCHASE_LABELS.get(raw_cat, raw_cat),
                "shares": shares,
                "trans": trans,
                "is_pct": raw_cat.startswith("%"),
            })

    # 3. Top institutional holders
    inst_rows = []
    ih = _checked_frame(ticker, "institutional_holders", item.yf_symbol)
    if ih is not None and not getattr(ih, "empty", True):
        for _, row in ih.head(10).iterrows():
            if all(_safe_float(row.get(k)) is None for k in ("Shares", "Value", "pctHeld", "pctChange")):
                continue
            inst_rows.append({
                "holder": str(row.get("Holder") or ""),
                "pct_held": _safe_float(row.get("pctHeld")),
                "shares": _safe_int(row.get("Shares")),
                "value": _safe_float(row.get("Value")),
                "pct_change": _safe_float(row.get("pctChange")),
                "date": _col_label(row.get("Date Reported")) if row.get("Date Reported") is not None else "—",
            })

    # 4. Recent insider transactions (Form 4)
    tx_rows = []
    itx = _checked_frame(ticker, "insider_transactions", item.yf_symbol)
    if itx is not None and not getattr(itx, "empty", True):
        for _, row in itx.head(15).iterrows():
            if _safe_int(row.get("Shares")) is None and _safe_float(row.get("Value")) is None:
                continue
            raw_tx = str(row.get("Transaction") or row.get("Text") or "").strip()
            tx_rows.append({
                "date": _col_label(row.get("Start Date")) if row.get("Start Date") is not None else "—",
                "insider": str(row.get("Insider") or ""),
                "position": str(row.get("Position") or ""),
                "action": raw_tx[:28],
                "shares": _safe_int(row.get("Shares")),
                "value": _safe_float(row.get("Value")),
            })

    if not (major_rows or purchase_rows or inst_rows or tx_rows):
        raise ValueError(f"{item.yf_symbol} 暂无持仓或内部人交易数据。")
    return {
        "code": item.code,
        "yf_symbol": item.yf_symbol,
        "name": item.name,
        "currency": item.currency,
        "major": major_rows,
        "insider_summary": purchase_rows,
        "institutions": inst_rows,
        "transactions": tx_rows,
    }


def _quote_time(symbol):
    region = "HK" if symbol.upper().endswith(".HK") else "US"
    return datetime.now(gm.exchange_zone(region)).strftime("%H:%M:%S") + (" HK" if region == "HK" else " ET")


def fetch_live_snapshot(yf_symbols, *, ticker_factory=None):
    """Fetch baseline quote snapshot for the live streaming watchlist."""
    factory = ticker_factory or _default_ticker_factory
    quotes = {}
    for sym in yf_symbols:
        try:
            info = gm.ticker_info(factory(sym), sym)
            price = _safe_float(info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose"))
            if price is None or price <= 0:
                continue
            prev = _safe_float(info.get("regularMarketPreviousClose") or info.get("previousClose"))
            chg = _safe_float(info.get("regularMarketChange"))
            pct = _safe_float(info.get("regularMarketChangePercent"))
            if chg is None and price is not None and prev:
                chg = price - prev
            if pct is None and chg is not None and prev:
                pct = (chg / prev) * 100.0
            quotes[sym] = {
                "symbol": sym,
                "name": str(info.get("shortName") or sym),
                "price": price,
                "change": chg,
                "change_pct": pct,
                "volume": _safe_int(info.get("regularMarketVolume") or info.get("volume")),
                "currency": str(info.get("currency") or ""),
                "state": str(info.get("marketState") or "SNAPSHOT"),
                "updated": _quote_time(sym),
                "live": False,
            }
        except Exception:
            continue
    return quotes


class GlobalQuoteStream:
    """Thin lifecycle wrapper around yfinance.WebSocket for live tick streaming."""

    def __init__(self, symbols, on_tick, on_status=None):
        self.symbols = list(dict.fromkeys(symbols))
        self.on_tick = on_tick
        self.on_status = on_status
        self._stop = threading.Event()
        self._ws = None
        self._thread = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        self._ws = None

    def _run(self):
        try:
            import yfinance as yf
        except ImportError:
            if self.on_status:
                self.on_status("缺少 yfinance 依赖")
            return
        try:
            ws = yf.WebSocket(verbose=False)
            self._ws = ws
            ws.subscribe(self.symbols)
            if self.on_status:
                self.on_status(f"WebSocket 已连接，监听 {len(self.symbols)} 只标的实时推送（盘中自动刷新）")

            def _handle(msg):
                if self._stop.is_set() or not isinstance(msg, dict):
                    return
                sym = str(msg.get("id") or "")
                price = _safe_float(msg.get("price"))
                if sym not in self.symbols or price is None or price <= 0:
                    return
                try:
                    gm.check_yf_symbol(sym, msg)
                except ValueError:
                    return
                tick = {
                    "symbol": sym,
                    "price": price,
                    "change": _safe_float(msg.get("change")),
                    "change_pct": _safe_float(msg.get("change_percent")),
                    "volume": _safe_int(msg.get("day_volume")),
                    "currency": str(msg.get("currency") or ""),
                    "state": str(msg.get("market_hours") or "LIVE"),
                    "updated": _quote_time(sym),
                    "live": True,
                }
                self.on_tick(tick)

            ws.listen(_handle)
        except Exception:
            if not self._stop.is_set() and self.on_status:
                self.on_status("WebSocket 连接已断开（可能当前休市或网络受限），已保留最新收盘快照")
        finally:
            self._ws = None
