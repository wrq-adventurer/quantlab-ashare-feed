"""ETF and fund data plus normalized historical index bars from HiThink."""
from datetime import date, datetime, timedelta

from .hithink import (
    FUND_DIVIDENDS_URL, FUND_DRAWDOWNS_URL, FUND_HOLDINGS_URL, FUND_MARKET_HIST_BATCH_URL,
    FUND_MARKET_HIST_URL, FUND_MARKET_SNAPSHOT_URL, FUND_NAV_SNAPSHOT_URL, FUND_NAV_URL,
    FUND_PROFILE_URL, FUND_RETURNS_URL, INDEX_HIST_URL, ServiceError, _api_query,
    list_tickers, requested_items, search_tickers, subject_items, to_thscode,
)
from .series import CST

FUND_NAV_RANGES = ("week", "month", "tmonth", "hyear", "year", "twoyear", "tyear", "fyear")
FUND_NAV_TYPES = ("unit", "adj", "unit,adj")
INDEX_HIST_INTERVALS = ("1d", "1w", "1mo")


def _ms_to_date(ms):
    """Convert Unix millisecond timestamp to YYYY-MM-DD in CST, or None."""
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(int(ms) / 1000, CST).date().isoformat()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _to_ms(value, *, end_of_day=False):
    """Convert YYYY-MM-DD / date / datetime / int ms into Unix ms (CST)."""
    if isinstance(value, bool):
        raise ServiceError("时间参数格式无效。")
    if isinstance(value, int):
        if value < 0:
            raise ServiceError("时间戳不能为负数。")
        return value
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=CST)
        return int(dt.timestamp() * 1000)
    if isinstance(value, date):
        dt = datetime(value.year, value.month, value.day, 23, 59, 59, tzinfo=CST) if end_of_day else datetime(
            value.year, value.month, value.day, tzinfo=CST
        )
        return int(dt.timestamp() * 1000)
    if isinstance(value, str):
        text = value.strip()
        try:
            d = date.fromisoformat(text[:10])
        except ValueError:
            raise ServiceError("日期格式无效，请使用 YYYY-MM-DD。") from None
        return _to_ms(d, end_of_day=end_of_day)
    raise ServiceError("时间参数格式无效，请传入 YYYY-MM-DD、date/datetime 或毫秒时间戳。")


def _resolve_window(start=None, end=None, *, default_years=5, now=None):
    """Resolve [start_ms, end_ms], defaulting to recent `default_years` calendar years."""
    current = now or datetime.now(CST)
    if end is None:
        end_date = current.date()
        end_ms = _to_ms(end_date, end_of_day=True)
    else:
        end_ms = _to_ms(end, end_of_day=isinstance(end, (str, date)) and not isinstance(end, datetime))
        end_date = datetime.fromtimestamp(end_ms / 1000, CST).date()
    if start is None:
        try:
            start_date = end_date.replace(year=end_date.year - default_years) + timedelta(days=1)
        except ValueError:
            # Handle Feb 29 -> Mar 1 five years earlier
            start_date = date(end_date.year - default_years, 3, 1)
        start_ms = _to_ms(start_date)
    else:
        start_ms = _to_ms(start)
    if start_ms > end_ms:
        raise ServiceError("起始时间不能晚于结束时间。")
    return start_ms, end_ms


def _dedupe_codes(codes):
    """Normalize and stably deduplicate one or more security codes."""
    if isinstance(codes, str):
        raw_items = [c.strip() for c in codes.split(",") if c.strip()]
    else:
        raw_items = [str(c).strip() for c in codes if str(c).strip()]
    seen = set()
    ordered = []
    for item in raw_items:
        symbol = to_thscode(item)
        if symbol not in seen:
            seen.add(symbol)
            ordered.append(symbol)
    return ordered


def _parse_bars(raw_items):
    """Normalize HiThink OHLCV bar items into sorted dicts with CST YYYY-MM-DD date."""
    by_ms = {}
    for row in raw_items or []:
        if not isinstance(row, dict) or row.get("date_ms") is None:
            continue
        ms = int(row["date_ms"])
        day = _ms_to_date(ms)
        if not day:
            continue
        by_ms[ms] = {
            "date": day,
            "date_ms": ms,
            "open": float(row["open_price"]) if row.get("open_price") is not None else None,
            "high": float(row["high_price"]) if row.get("high_price") is not None else None,
            "low": float(row["low_price"]) if row.get("low_price") is not None else None,
            "close": float(row["close_price"]) if row.get("close_price") is not None else None,
            "volume": float(row["volume"]) if row.get("volume") is not None else None,
            "turnover": float(row["turnover"]) if row.get("turnover") is not None else None,
        }
    return [by_ms[k] for k in sorted(by_ms)]


def etf_catalog(key, *, page_size=500, max_items=None):
    """Fetch full A-share ETF directory via paginated /api/meta/tickers/list."""
    page_size = max(1, min(500, int(page_size)))
    all_items = []
    offset = 0
    while True:
        batch = list_tickers(key, asset_type="fund-etf", limit=page_size, offset=offset)
        if not batch:
            break
        all_items.extend(batch)
        if max_items is not None and len(all_items) >= max_items:
            return all_items[:max_items]
        if len(batch) < page_size:
            break
        offset += len(batch)
    return all_items


def search_etfs(key, query, *, limit=20):
    """Search A-share ETFs by code or name."""
    return search_tickers(key, query, asset_type="fund-etf", limit=limit)


def etf_snapshot(key, codes):
    """Fetch latest quotes for up to N ETFs/LOFs (chunked by 100 per API limit)."""
    symbols = _dedupe_codes(codes)
    if not symbols:
        return {}
    out = {}
    for i in range(0, len(symbols), 100):
        batch = symbols[i:i + 100]
        data = _api_query(FUND_MARKET_SNAPSHOT_URL, key, {"thscode": ",".join(batch)})
        out.update(requested_items(data, batch))
    return out


def _history(data, symbol, interval):
    if data.get("interval", interval) != interval:
        raise ServiceError("历史行情与查询周期不匹配")
    bars = _parse_bars(subject_items(data, symbol))
    if not any(bar["close"] is not None for bar in bars):
        raise ServiceError(f"{symbol} 暂无有效历史行情")
    return {"thscode": symbol, "interval": interval, "bars": bars}


def etf_history(key, code, *, start=None, end=None, interval="1d"):
    """Fetch single ETF daily OHLCV bars (up to recent 5 calendar years)."""
    if interval != "1d":
        raise ServiceError("ETF 历史行情仅支持 1d 日线。")
    symbol = to_thscode(code)
    start_ms, end_ms = _resolve_window(start, end, default_years=5)
    data = _api_query(FUND_MARKET_HIST_URL, key, {
        "thscode": symbol,
        "start": start_ms,
        "end": end_ms,
        "interval": interval,
    })
    return dict(_history(data, symbol, interval), adjust=data.get("adjust"))


def etf_history_batch(key, codes, *, start=None, end=None, interval="1d"):
    """Batch-fetch ETF daily OHLCV bars (chunked by 10 per API limit, up to recent 5 years)."""
    if interval != "1d":
        raise ServiceError("ETF 批量历史行情仅支持 1d 日线。")
    symbols = _dedupe_codes(codes)
    if not symbols:
        return {}
    start_ms, end_ms = _resolve_window(start, end, default_years=5)
    out = {}
    for i in range(0, len(symbols), 10):
        batch = symbols[i:i + 10]
        data = _api_query(FUND_MARKET_HIST_BATCH_URL, key, {
            "thscodes": ",".join(batch),
            "start": start_ms,
            "end": end_ms,
            "interval": interval,
        })
        if data.get("interval", interval) != interval:
            raise ServiceError("历史行情与查询周期不匹配")
        for sym, entry in requested_items(data, batch).items():
            out[sym] = dict(_history(entry, sym, interval), adjust=data.get("adjust"))
    return out


def fund_nav(key, code, *, range_key="", nav_type="unit,adj"):
    """Fetch ETF/fund unit NAV and/or adjusted NAV (latest or historical range)."""
    symbol = to_thscode(code)
    if range_key and range_key not in FUND_NAV_RANGES:
        raise ServiceError(f"净值区间无效，可选：{', '.join(FUND_NAV_RANGES)}。")
    if nav_type not in FUND_NAV_TYPES:
        raise ServiceError(f"净值口径无效，可选：{', '.join(FUND_NAV_TYPES)}。")
    params = {"thscode": symbol, "nav_type": nav_type}
    if range_key:
        params["range"] = range_key
    data = _api_query(FUND_NAV_URL, key, params)
    items = []
    for row in subject_items(data, symbol):
        item = dict(row)
        if row.get("nav_date") is not None:
            item["date"] = _ms_to_date(row["nav_date"])
        items.append(item)
    items.sort(key=lambda x: x.get("nav_date") or 0)
    return {
        "thscode": symbol,
        "range": range_key or "latest",
        "nav_type": nav_type,
        "items": items,
    }


def fund_nav_snapshot(key, codes):
    """Batch-fetch latest unit & adjusted NAV for funds/ETFs (chunked by 20)."""
    symbols = _dedupe_codes(codes)
    if not symbols:
        return {}
    out = {}
    for i in range(0, len(symbols), 20):
        batch = symbols[i:i + 20]
        data = _api_query(FUND_NAV_SNAPSHOT_URL, key, {"thscodes": ",".join(batch)})
        for sym, row in requested_items(data, batch).items():
            item = dict(row)
            if row.get("nav_date") is not None:
                item["date"] = _ms_to_date(row["nav_date"])
            out[sym] = item
    return out


def fund_dividends(key, code):
    """Fetch ETF/fund dividend corporate action history."""
    symbol = to_thscode(code)
    data = _api_query(FUND_DIVIDENDS_URL, key, {"thscode": symbol})
    items = []
    for row in subject_items(data, symbol):
        item = dict(row)
        for field, key_name in (
            ("publish_date_ms", "publish_date"),
            ("registration_date_ms", "registration_date"),
            ("ex_dividend_date_ms", "ex_dividend_date"),
            ("payment_date_ms", "payment_date"),
        ):
            if row.get(field) is not None:
                item[key_name] = _ms_to_date(row[field])
        items.append(item)
    return {
        "thscode": symbol,
        "dividend_count": data.get("dividend_count", len(items)),
        "dividend_total": float(data["dividend_total"]) if data.get("dividend_total") is not None else None,
        "items": items,
    }


def _performance(endpoint, key, codes):
    """The single-symbol response may omit its code. Batch results must identify each row."""
    symbols = _dedupe_codes(codes)
    out = {}
    for i in range(0, len(symbols), 20):
        batch = symbols[i:i + 20]
        params = {"thscode": batch[0]} if len(batch) == 1 else {"thscodes": ",".join(batch)}
        data = _api_query(endpoint, key, params)
        out.update(requested_items(data, batch, implicit_single=True))
    return out


def fund_returns(key, codes):
    return _performance(FUND_RETURNS_URL, key, codes)


def fund_drawdowns(key, codes):
    return _performance(FUND_DRAWDOWNS_URL, key, codes)


def fund_profile(key, code):
    """Fetch basic profile metadata (name, inception date, manager, company) for one ETF/fund."""
    symbol = to_thscode(code)
    data = _api_query(FUND_PROFILE_URL, key, {"thscode": symbol})
    items = subject_items(data, symbol)
    if not items:
        raise ServiceError(f"{symbol} 暂无基金资料")
    profile = dict(items[0])
    if profile.get("estab_date") is not None:
        profile["estab_date_str"] = _ms_to_date(profile["estab_date"])
    profile.setdefault("thscode", symbol)
    return profile


def fund_holdings(key, code):
    """Fetch periodic top portfolio holdings for one ETF/fund."""
    symbol = to_thscode(code)
    data = _api_query(FUND_HOLDINGS_URL, key, {"thscode": symbol})
    return {
        "thscode": symbol,
        "total_stock_ratio_pct": data.get("total_stock_ratio_pct"),
        "stock_ratio_pct": data.get("stock_ratio_pct"),
        "main_industry": data.get("main_industry"),
        "concentration_ratio": data.get("concentration_ratio"),
        "items": [x for x in subject_items(data, symbol, constituents=True) if isinstance(x, dict)],
    }


def index_history(key, code, *, start=None, end=None, interval="1d"):
    """Fetch A-share / THS index historical bars (up to recent 5 calendar years)."""
    if interval not in INDEX_HIST_INTERVALS:
        raise ServiceError(f"指数 K 线周期无效，可选：{', '.join(INDEX_HIST_INTERVALS)}。")
    symbol = to_thscode(code)
    start_ms, end_ms = _resolve_window(start, end, default_years=5)
    data = _api_query(INDEX_HIST_URL, key, {
        "thscode": symbol,
        "start": start_ms,
        "end": end_ms,
        "interval": interval,
    })
    return _history(data, symbol, interval)


def query(key, mode, raw):
    """Translate the selected workbench action into bounded, read-only requests."""
    raw = raw.strip()
    if mode == "search":
        items = search_etfs(key, raw, limit=50) if raw else etf_catalog(key, page_size=50, max_items=50)
        return dict(items=items, keyword=raw)
    if mode == "index":
        if not raw.upper().endswith((".SH", ".SZ", ".TI", ".BJ")):
            raise ServiceError("请输入带市场后缀的指数代码，如 000300.SH 或 881101.TI。")
        return index_history(key, raw)
    symbols = _dedupe_codes(raw.replace("，", ","))
    if not symbols or len(symbols) > 10:
        raise ServiceError("请输入 1 至 10 个代码，多个代码用逗号分隔。")
    code = symbols[0]
    if mode == "quotes":
        quotes = etf_snapshot(key, symbols)
        history = ({code: etf_history(key, code)} if len(symbols) == 1 else etf_history_batch(key, symbols))
        if not quotes and not history:
            raise ServiceError("所选 ETF 暂无有效行情")
        return dict(symbols=symbols, quotes=quotes, history=history)
    if mode == "nav":
        result = dict(latest=fund_nav_snapshot(key, symbols), returns=fund_returns(key, symbols),
                      drawdowns=fund_drawdowns(key, symbols),
                      history=fund_nav(key, code, range_key="month")["items"] if len(symbols) == 1 else [])
        if not any(result.values()):
            raise ServiceError("所选基金暂无有效净值或业绩数据")
        return dict(symbols=symbols, **result)
    if mode == "profile":
        if len(symbols) != 1:
            raise ServiceError("资料持仓查询需要一个基金代码。")
        return dict(symbol=code, profile=fund_profile(key, code), holdings=fund_holdings(key, code),
                    dividends=fund_dividends(key, code))
    raise ServiceError("未知的基金查询类型。")
