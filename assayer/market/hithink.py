"""HiThink Financial API. Keep authentication and signed download URLs out of packs."""
import json
import os
import re
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .. import APP_NAME, HTTP_USER_AGENT
from ..core import ths_vault
from . import bulk
from ..core.file_io import write_text
from .series import CST
from .stocks import DIRECTORY_URL, fetch, is_stock, parse_directory

ADMIN_URL = "https://fuyao.aicubes.cn/admin/"
API_BASE = "https://fuyao.aicubes.cn/api/"
MCP_BASE = "https://fuyao.aicubes.cn/mcp/"
SNAPSHOT_URL = API_BASE + "a-share/prices/snapshot?thscodes="

# Financials endpoints
INCOME_URL = API_BASE + "a-share/financials/income-statements"
BALANCE_URL = API_BASE + "a-share/financials/balance-sheets"
CASHFLOW_URL = API_BASE + "a-share/financials/cash-flow-statements"
INDICATORS_URL = API_BASE + "a-share/financials/indicators"

# Index / sector / meta endpoints
INDEX_LIST_URL = API_BASE + "a-share-index/catalog/ths-index-list"
INDEX_BY_STOCK_URL = API_BASE + "a-share-index/constituents/ths-index-list-by-stock"
INDEX_CONSTITUENTS_URL = API_BASE + "a-share-index/constituents/ths-stock-list"
INDEX_SNAPSHOT_URL = API_BASE + "a-share-index/prices/snapshot"
INDEX_HIST_URL = API_BASE + "a-share-index/prices/historical"
META_SEARCH_URL = API_BASE + "meta/tickers/search"
META_LIST_URL = API_BASE + "meta/tickers/list"
ADJ_DUMP_URL = API_BASE + "dump/market-dumps/adjustment-factors/download-url"

# Fund / ETF endpoints
FUND_MARKET_SNAPSHOT_URL = API_BASE + "fund/market/snapshot"
FUND_MARKET_HIST_URL = API_BASE + "fund/market/historical"
FUND_MARKET_HIST_BATCH_URL = API_BASE + "fund/market/historical-batch"
FUND_NAV_URL = API_BASE + "fund/performance/nav"
FUND_NAV_SNAPSHOT_URL = API_BASE + "fund/performance/nav-snapshot"
FUND_RETURNS_URL = API_BASE + "fund/performance/returns"
FUND_DRAWDOWNS_URL = API_BASE + "fund/performance/drawdowns"
FUND_DIVIDENDS_URL = API_BASE + "fund/corporate-actions/dividends"
FUND_PROFILE_URL = API_BASE + "fund/profile/detail"
FUND_HOLDINGS_URL = API_BASE + "fund/portfolio/holdings"

_ALLOWED_API_PREFIXES = (
    SNAPSHOT_URL,
    INCOME_URL,
    BALANCE_URL,
    CASHFLOW_URL,
    INDICATORS_URL,
    INDEX_LIST_URL,
    INDEX_BY_STOCK_URL,
    INDEX_CONSTITUENTS_URL,
    INDEX_SNAPSHOT_URL,
    INDEX_HIST_URL,
    META_SEARCH_URL,
    META_LIST_URL,
    ADJ_DUMP_URL,
    FUND_MARKET_SNAPSHOT_URL,
    FUND_MARKET_HIST_URL,
    FUND_MARKET_HIST_BATCH_URL,
    FUND_NAV_URL,
    FUND_NAV_SNAPSHOT_URL,
    FUND_RETURNS_URL,
    FUND_DRAWDOWNS_URL,
    FUND_DIVIDENDS_URL,
    FUND_PROFILE_URL,
    FUND_HOLDINGS_URL,
)

INDEX_TAGS = (
    ("industry", "行业板块"),
    ("cn_concept", "概念板块"),
    ("region", "区域指数"),
    ("tszs", "特色指数"),
)

MCP_SERVICES = (
    ("a-share", "A 股行情与财务", "行情快照、历史K线、除复权、财务三表与五维指标"),
    ("a-share-index", "指数与板块成分", "同花顺行业/概念目录、板块成分股与实时涨跌"),
    ("fund", "基金与 ETF 生态", "ETF/公募净值、持仓透视、经理业绩与回测指标"),
    ("meta", "跨市场标的检索", "按名称/代码跨市场消歧解析标准 thscode"),
)

ABILITY_LABELS = {
    "growth": "成长能力",
    "profitability": "盈利能力",
    "solvency": "偿债能力",
    "operation": "营运效率",
    "cash-flow": "现金质量",
}

INDICATOR_LABELS = {
    "calculate_operating_income_yoy_growth_ratio": ("营收同比", "%"),
    "calculate_parent_holder_net_profit_yoy_growth_ratio": ("归母净利同比", "%"),
    "calculate_operating_profit_yoy_growth_ratio": ("营业利润同比", "%"),
    "total_assets_growth_ratio": ("总资产增速", "%"),
    "fixed_asset_invest_expansion_ratio": ("固投扩张率", "%"),
    "sale_gross_margin": ("销售毛利率", "%"),
    "sale_net_interest_ratio": ("销售净利率", "%"),
    "index_weighted_avg_roe": ("加权 ROE", "%"),
    "index_deduct_weighted_avg_roe": ("扣非 ROE", "%"),
    "total_assets_net_ratio": ("总资产净利率", "%"),
    "assets_debt_ratio": ("资产负债率", "%"),
    "current_ratio": ("流动比率", "x"),
    "quick_ratio": ("速动比率", "x"),
    "cash_ratio": ("现金比率", "%"),
    "earned_interest_multiple": ("利息保障倍数", "x"),
    "total_assets_turnover_ratio": ("总资产周转率", "x"),
    "inventory_turnover_ratio": ("存货周转率", "x"),
    "receive_account_turnover_ratio": ("应收账款周转", "x"),
    "current_assets_turnover_ratio": ("流动资产周转", "x"),
    "long_term_debt_equity_ratio": ("长期负债权益比", "%"),
    "net_profit_cash_content": ("净利现金含量", "%"),
    "operating_cash_flow_net_divide_income": ("经营现流/营收", "%"),
    "cash_operating_index": ("现金营运指数", "x"),
    "cash_meet_invest_ratio": ("现金满足投资比", "x"),
}

_THSCODE_RE = re.compile(r"^[0-9A-Za-z]{4,10}\.(?:SH|SZ|BJ|TI|HK|US|OF)$")
_LOCAL_CODE_RE = re.compile(r"^(sh|sz|bj)(\d{6})$")

ENV_KEY = "HITHINK_FINANCE_API_KEY"
ERRORS = {
    1001: "请求缺少必填参数",
    1002: "请求参数格式无效",
    1003: "请求参数值不在允许范围内",
    1004: "请求参数存在冲突",
    2001: "请检查 API Key 是否完整",
    2002: "密钥认证失败，请检查 API Key",
    2003: "密钥无效或没有该接口权限",
    2004: "当前密钥未获此接口授权",
    3001: "未找到该证券，请检查股票代码",
    3002: "行情尚未就绪，请稍后重试",
    3004: "该标的不是场内 ETF，暂不支持此日线接口",
    4001: "请求频率过高，请稍后重试",
    4040: "日线整包尚未就绪，请稍后重试",
}


class ServiceError(ValueError):
    """Only messages authored locally are safe to display."""


def validate_key(key):
    key = key.strip()
    if not key:
        raise ServiceError("请先输入 API Key，或配置 HITHINK_FINANCE_API_KEY。")
    if len(key) > 1280 or not key.isascii() or not key.isprintable() or " " in key:
        raise ServiceError("API Key 格式异常，请只粘贴密钥本身。")
    return key


def credentials():
    try:
        saved = ths_vault.read()
    except (ValueError, OSError):
        saved = None
    if saved:
        return saved, "Windows 凭据", True
    env = os.environ.get(ENV_KEY, "").strip()
    if env:
        return env, "环境变量", False
    return "", "未配置" if saved is not None else "凭据不可用，可临时输入", False


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open(request):
    return build_opener(NoRedirect()).open(request, timeout=35)


def _api(endpoint, key, *, max_bytes=8_000_000):
    key = validate_key(key)
    allowed = endpoint == bulk.THS_URL or any(
        endpoint == prefix or endpoint.startswith(prefix + "?") or endpoint.startswith(SNAPSHOT_URL)
        for prefix in _ALLOWED_API_PREFIXES
    )
    if not allowed:
        raise ServiceError("未知的同花顺接口")
    req = Request(endpoint, headers={"X-api-key": key, "Accept": "application/json",
                                     "User-Agent": HTTP_USER_AGENT})
    try:
        with _open(req) as response:
            if response.status != 200:
                raise ServiceError("同花顺服务暂时不可用")
            data = response.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ServiceError("同花顺响应过大")
        result = json.loads(data, parse_float=Decimal)
    except HTTPError as exc:
        status = exc.code
        exc.close()
        if status in (401, 403):
            raise ServiceError("认证失败，请核对密钥和接口权限") from None
        if status == 429:
            raise ServiceError(ERRORS[4001]) from None
        raise ServiceError(f"同花顺请求失败（HTTP {status}）") from None
    except ServiceError:
        raise
    except (ValueError, OSError, HTTPException, RecursionError):
        raise ServiceError("同花顺连接失败，请检查网络和服务状态。") from None
    if not isinstance(result, dict) or type(result.get("code")) is not int:
        raise ServiceError("同花顺响应格式异常")
    code = result["code"]
    if code:
        raise ServiceError(ERRORS.get(code, "同花顺服务返回错误，请稍后重试") + f"（{code}）")
    if not isinstance(result.get("data"), dict):
        raise ServiceError("同花顺未返回有效数据")
    return result["data"]


def to_thscode(code):
    """Normalize local code (sh600519 / 510300 / 159915 / 600519.SH / 881101.TI) to thscode."""
    raw = (code or "").strip().upper()
    if not raw:
        raise ServiceError("请输入股票、ETF 或指数代码（如 600519.SH、510300.SH、000300.SH）。")
    if _THSCODE_RE.fullmatch(raw):
        return raw
    low = raw.lower()
    if is_stock(low):
        return low[2:] + "." + low[:2].upper()
    match = _LOCAL_CODE_RE.fullmatch(low)
    if match:
        return match.group(2) + "." + match.group(1).upper()
    if raw.isdigit() and len(raw) == 6:
        if raw.startswith(("5", "6", "900")):
            return raw + ".SH"
        if raw.startswith(("0", "15", "16", "18", "200", "3")):
            return raw + ".SZ"
        if raw.startswith(("4", "8", "92")):
            return raw + ".BJ"
    raise ServiceError("代码格式无效，请使用如 600519.SH、510300.SH、159915.SZ、881101.TI。")


def from_thscode(thscode):
    """Convert A-share thscode (600519.SH) back to local stock code (sh600519) if applicable."""
    raw = (thscode or "").strip().upper()
    if "." not in raw:
        return None
    ticker, ex = raw.split(".", 1)
    if ex in ("SH", "SZ", "BJ") and ticker.isdigit() and len(ticker) == 6:
        code = ex.lower() + ticker
        return code if is_stock(code) else None
    return None


def _api_query(base, key, params, *, max_bytes=8_000_000):
    query = urlencode({k: v for k, v in params.items() if v is not None and v != ""})
    return _api(f"{base}?{query}" if query else base, key, max_bytes=max_bytes)


class _IdentityError(ServiceError):
    """A conflicting identifier must not be handled as an unavailable optional report."""


def subject_items(data, symbol, *, constituents=False):
    """A single security may have many rows. Holdings identify their own securities."""
    rows = data.get("item") or []
    if data.get("thscode", symbol) != symbol or (not constituents and any(
            not isinstance(row, dict) or row.get("thscode", symbol) != symbol for row in rows)):
        raise _IdentityError("返回数据与查询标的不匹配")
    return rows


def requested_items(data, batch, *, implicit_single=False):
    """Match a batch by identifier, never by row order or an unrelated fallback."""
    if "thscode" in data and data["thscode"] not in batch:
        raise ServiceError("返回数据与查询标的不匹配")
    rows = data.get("item") or []
    default = batch[0] if implicit_single and len(batch) == len(rows) == 1 else None
    matched = {}
    for row in rows:
        code = row.get("thscode", default) if isinstance(row, dict) else None
        if code not in batch:
            continue
        if code in matched or data.get("thscode", code) != code:
            raise ServiceError("返回数据的标的重复或不一致")
        matched[code] = row
    if rows and not matched:
        raise ServiceError("返回数据与查询标的不匹配")
    return matched


def _recent_reports(now=None):
    """Candidate quarterly report identifiers ordered from most recent to older."""
    dt = now or datetime.now(CST)
    year = dt.year
    candidates = []
    for y in (year, year - 1, year - 2):
        for q in (4, 3, 2, 1):
            if y == year and q > (dt.month - 1) // 3 + 1:
                continue
            candidates.append(f"{y}-{q}")
    return candidates[:6]


def financial_statements(key, code, *, period="annual", limit=4):
    """Fetch income, balance-sheet and cash-flow statements for one A-share."""
    symbol = to_thscode(code)
    period = "quarterly" if period == "quarterly" else "annual"
    limit = max(1, min(20, int(limit)))
    params = {"thscode": symbol, "period": period, "limit": limit}
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_inc = pool.submit(_api_query, INCOME_URL, key, params)
        f_bal = pool.submit(_api_query, BALANCE_URL, key, params)
        f_cf = pool.submit(_api_query, CASHFLOW_URL, key, params)
        income = subject_items(f_inc.result(), symbol)
        balance = subject_items(f_bal.result(), symbol)
        cashflow = subject_items(f_cf.result(), symbol)
    return {
        "thscode": symbol,
        "period": period,
        "income": income,
        "balance": balance,
        "cashflow": cashflow,
    }


def financial_indicators(key, code, report=""):
    """Fetch 5-dimension financial indicators; auto-fallback to latest published report."""
    symbol = to_thscode(code)
    reports = [report.strip()] if report and report.strip() else _recent_reports()
    last_error = None
    for rep in reports:
        try:
            data = _api_query(INDICATORS_URL, key, {"thscode": symbol, "report": rep})
            if data.get("thscode", symbol) != symbol:
                raise _IdentityError("财务指标与查询标的不匹配")
            abilities = data.get("abilities") or []
            if any(a.get("indicators") for a in abilities if isinstance(a, dict)):
                return {
                    "thscode": symbol,
                    "report": data.get("report") or rep,
                    "abilities": abilities,
                }
        except _IdentityError:
            raise
        except ServiceError as exc:
            last_error = exc
            if "认证" in str(exc) or "权限" in str(exc) or "授权" in str(exc) or "完整" in str(exc):
                raise
    if last_error is not None:
        raise last_error
    return {"thscode": symbol, "report": reports[0], "abilities": []}


def financial_profile(key, code, *, period="annual", limit=4, report=""):
    """Combined 3-statement + 5-dimension indicators view for one A-share."""
    symbol = to_thscode(code)
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_stmt = pool.submit(financial_statements, key, symbol, period=period, limit=limit)
        f_ind = pool.submit(financial_indicators, key, symbol, report=report)
        stmts = f_stmt.result()
        try:
            inds = f_ind.result()
        except _IdentityError:
            raise
        except ServiceError:
            inds = {"thscode": symbol, "report": report or "—", "abilities": []}
    if not any(stmts[k] for k in ("income", "balance", "cashflow")) and not inds["abilities"]:
        raise ServiceError(f"{symbol} 暂无有效财务数据")
    return {**stmts, "indicators": inds}


def index_catalog(key, tag="industry"):
    """Fetch Tonghuashun index catalog by tag (industry / cn_concept / region / tszs)."""
    valid = {t for t, _ in INDEX_TAGS}
    tag = tag if tag in valid else "industry"
    data = _api_query(INDEX_LIST_URL, key, {"tag": tag})
    items = data.get("item") or []
    return [x for x in items if isinstance(x, dict) and x.get("thscode")]


def index_snapshot(key, thscodes):
    """Fetch live snapshot for a batch of indices/sectors."""
    codes = [to_thscode(c) for c in thscodes if str(c).strip()]
    if not codes:
        return {}
    out = {}
    for start in range(0, len(codes), 40):
        batch = codes[start:start + 40]
        data = _api_query(INDEX_SNAPSHOT_URL, key, {"thscodes": ",".join(batch)})
        out.update(requested_items(data, batch))
    return out


def stock_sectors(key, code, *, with_snapshot=True, max_snapshot=24):
    """Fetch industries/concepts that an A-share belongs to, enriched with live changes."""
    symbol = to_thscode(code)
    data = _api_query(INDEX_BY_STOCK_URL, key, {"thscode": symbol})
    items = subject_items(data, symbol)
    raw_list = items[0].get("index_list") if items else []
    sectors = [dict(x) for x in (raw_list or []) if isinstance(x, dict) and x.get("thscode")]
    if with_snapshot and sectors:
        try:
            snaps = index_snapshot(key, [s["thscode"] for s in sectors[:max_snapshot]])
            for sec in sectors:
                snap = snaps.get(sec["thscode"])
                if snap:
                    sec["last_price"] = snap.get("last_price")
                    sec["pct"] = snap.get("price_change_ratio_pct")
                    sec["turnover"] = snap.get("turnover")
        except ServiceError:
            pass
    return {"thscode": symbol, "sectors": sectors}


def index_constituents(key, index_code):
    """Fetch constituent stocks of a standard index or Tonghuashun sector."""
    symbol = to_thscode(index_code)
    data = _api_query(INDEX_CONSTITUENTS_URL, key, {"thscode": symbol})
    items = subject_items(data, symbol, constituents=True)
    return {"thscode": symbol, "items": [x for x in items if isinstance(x, dict) and x.get("thscode")]}


def search_tickers(key, query, *, asset_type="", limit=20):
    """Cross-market ticker search and disambiguation via /api/meta/tickers/search."""
    q = (query or "").strip()
    if not q:
        raise ServiceError("请输入搜索关键词（如 贵州茅台、000300、510300）。")
    limit = max(1, min(50, int(limit)))
    data = _api_query(META_SEARCH_URL, key, {"q": q, "asset_type": asset_type or None, "limit": limit})
    items = data.get("item") or []
    return [x for x in items if isinstance(x, dict) and x.get("thscode")]


def list_tickers(key, *, asset_type="a-share-index", limit=30, offset=0):
    """Paginated ticker list via /api/meta/tickers/list."""
    data = _api_query(META_LIST_URL, key, {"asset_type": asset_type, "limit": limit, "offset": offset})
    items = data.get("item") or []
    return [x for x in items if isinstance(x, dict) and x.get("thscode")]


def _parse_mcp_body(raw_bytes):
    text = raw_bytes.decode("utf-8", "replace").strip()
    if not text:
        raise ServiceError("MCP 服务返回空响应")
    if text.startswith("{"):
        return json.loads(text)
    for line in text.splitlines():
        if line.startswith("data:"):
            chunk = line[5:].strip()
            if chunk.startswith("{"):
                return json.loads(chunk)
    raise ServiceError("MCP 响应格式无法解析")


def _mcp_post(service, key, payload, session_id=None):
    valid = {s for s, _, _ in MCP_SERVICES}
    if service not in valid:
        raise ServiceError("未知的同花顺 MCP 服务")
    key = validate_key(key)
    url = MCP_BASE + service
    headers = {
        "X-api-key": key,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": HTTP_USER_AGENT,
    }
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    req = Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    try:
        with _open(req) as response:
            if response.status != 200:
                raise ServiceError(f"MCP 服务暂时不可用（HTTP {response.status}）")
            sid = response.headers.get("Mcp-Session-Id") or response.headers.get("mcp-session-id")
            raw = response.read(4_000_001)
        if len(raw) > 4_000_000:
            raise ServiceError("MCP 响应过大")
        obj = _parse_mcp_body(raw)
    except HTTPError as exc:
        status = exc.code
        exc.close()
        if status in (401, 403):
            raise ServiceError("MCP 认证失败，请核对密钥和权限") from None
        if status == 429:
            raise ServiceError(ERRORS[4001]) from None
        raise ServiceError(f"MCP 请求失败（HTTP {status}）") from None
    except ServiceError:
        raise
    except (ValueError, OSError, HTTPException, RecursionError):
        raise ServiceError("MCP 连接失败，请检查网络和服务状态。") from None
    if isinstance(obj, dict) and obj.get("error"):
        err = obj["error"]
        msg = err.get("message", "MCP 调用错误") if isinstance(err, dict) else "MCP 调用错误"
        if key in msg:
            msg = "MCP 调用失败"
        raise ServiceError(msg[:120])
    return obj, sid


def _mcp_session(service, key):
    init_req = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": APP_NAME, "version": "1.0"},
        },
    }
    _, sid = _mcp_post(service, key, init_req)
    return sid


def mcp_probe(key, service):
    """Initialize MCP session and enumerate tools for one official HiThink MCP service."""
    t0 = time.monotonic()
    sid = _mcp_session(service, key)
    resp, _ = _mcp_post(service, key, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}, sid)
    ms = int((time.monotonic() - t0) * 1000)
    tools = resp.get("result", {}).get("tools", []) if isinstance(resp, dict) else []
    cleaned = [
        {"name": t.get("name", ""), "description": (t.get("description") or "").splitlines()[0][:90]}
        for t in tools if isinstance(t, dict) and t.get("name")
    ]
    return {"service": service, "url": MCP_BASE + service, "ok": True, "latency_ms": ms, "tools": cleaned, "error": ""}


def mcp_probe_all(key):
    """Probe all four official HiThink MCP services concurrently."""
    validate_key(key)

    def _one(name):
        try:
            return mcp_probe(key, name)
        except ServiceError as exc:
            return {"service": name, "url": MCP_BASE + name, "ok": False, "latency_ms": 0, "tools": [], "error": str(exc)}

    with ThreadPoolExecutor(max_workers=len(MCP_SERVICES)) as pool:
        return list(pool.map(_one, [s for s, _, _ in MCP_SERVICES]))


def mcp_call_tool(key, service, tool_name, arguments=None):
    """Execute one MCP tool call over Streamable HTTP JSON-RPC 2.0."""
    sid = _mcp_session(service, key)
    req = {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments or {}},
    }
    resp, _ = _mcp_post(service, key, req, sid)
    result = resp.get("result", {}) if isinstance(resp, dict) else {}
    content = result.get("content", [])
    texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
    return {
        "service": service,
        "tool": tool_name,
        "is_error": bool(result.get("isError")),
        "text": "\n".join(texts) if texts else json.dumps(result, ensure_ascii=False, indent=2),
    }


def mcp_client_config():
    """Generate a secret-free MCP config JSON ready for Claude Desktop / Cursor / Codex."""
    return {
        "mcpServers": {
            f"fuyao-{name}": {
                "type": "http",
                "url": MCP_BASE + name,
                "headers": {"X-api-key": "${HITHINK_FINANCE_API_KEY}"},
            }
            for name, _, _ in MCP_SERVICES
        }
    }


def export_mcp_config(root):
    """Write secret-free MCP client config to workspace/exports/fuyao_mcp_config.json."""
    dest = Path(root) / "exports" / "fuyao_mcp_config.json"
    write_text(dest, json.dumps(mcp_client_config(), ensure_ascii=False, indent=2) + "\n")
    return dest


def snapshot(key, market):
    code = market if is_stock(market) else "sh600519"
    symbol = code[2:] + "." + code[:2].upper()
    data = _api(SNAPSHOT_URL + symbol, key)
    try:
        item, = data["item"]
        stamp = data["timestamp"]
        if item["thscode"] != symbol or type(stamp) is not int or not 0 < stamp < 4133980800000:
            raise ValueError
        price = item["last_price"]
        if type(price) not in (int, Decimal) or not 0 < price < 10000000:
            raise ValueError
        time = datetime.fromtimestamp(stamp / 1000, CST)
    except (TypeError, KeyError, ValueError, OSError, OverflowError, ArithmeticError):
        raise ServiceError("未取得该股有效快照，请检查标的或稍后重试。") from None
    return f"快照正常   {symbol}   ¥{price:.2f}   {time:%Y-%m-%d %H:%M} 北京时间"


def _download_dump(path, endpoint, label, key, progress, stop, *, retries=2, retry_network=False):
    import time as _time
    for attempt in range(retries):
        bulk.check_cancel(stop)
        progress(label, 0, 0)
        signed = _api(endpoint, key).get("presigned_url")
        try:
            if not isinstance(signed, str) or len(signed) > 16384:
                raise ValueError
            parts = urlsplit(signed)
            if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                    or parts.port not in (None, 443) or parts.fragment):
                raise ValueError
            # The storage service authenticates with its own signature, never our API key.
            bulk.check_cancel(stop)
            with _open(Request(signed)) as response:
                if response.status != 200:
                    raise ServiceError("同花顺文件下载失败")
                expected = int(response.headers.get("Content-Length", 0))
                with path.open("wb") as dest:
                    bulk.stream(response, dest, expected, progress, stop)
            return
        except HTTPError as exc:
            exc.close()
            if exc.code == 403 and attempt < retries - 1:
                continue
            raise ServiceError("同花顺整包下载失败，请稍后重试。") from None
        except ServiceError:
            raise
        except (OSError, HTTPException):
            bulk.check_cancel(stop)
            if retry_network and attempt < retries - 1:
                _time.sleep(3 * (attempt + 1))
                continue
            raise ServiceError("同花顺下载异常，请检查网络、磁盘空间及整包权限。") from None
        except (ValueError, OverflowError):
            bulk.check_cancel(stop)
            raise ServiceError("同花顺下载异常，请检查网络、磁盘空间及整包权限。") from None


def _download(path, key, progress, stop, *, retries=2, retry_network=False):
    _download_dump(path, bulk.THS_URL, "请求同花顺近 10 年全市场日线", key, progress, stop,
                   retries=retries, retry_network=retry_network)


def download_adjustments(path, key, progress=bulk.silent, stop=None, *, retries=3, retry_network=True):
    """Download HiThink full-market corporate-action adjustment factors Parquet (~300 KB)."""
    _download_dump(path, ADJ_DUMP_URL, "请求同花顺全市场复权因子", key, progress, stop,
                   retries=retries, retry_network=retry_network)


def _directory(root):
    """Prefer today's list. When CNINFO is unavailable use a verified local copy."""
    try:
        directory = fetch(DIRECTORY_URL)
        parse_directory(directory)
        return directory, datetime.now(CST).date().isoformat()
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        pass
    if (root / bulk.PACK).exists():
        with zipfile.ZipFile(root / bulk.PACK) as archive:
            _, index = bulk.header(archive)
            return bulk.get_member(archive, "directory.json", 4_000_000), index["date"]
    path = root / "market/cn/directory.json"
    if path.exists():
        local = json.loads(path.read_bytes())
        data = local["data"].encode("utf8")
        if sha256(data).hexdigest() == local["sha256"]:
            return data, local["date"]
    raise ServiceError("巨潮名录暂时不可用，请先在股票池按 Ctrl+R 更新名录。")
