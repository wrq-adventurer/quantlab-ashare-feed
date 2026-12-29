"""Read-only financial, market and MCP result views for the HiThink workbench."""
from decimal import InvalidOperation
import json

from rich.text import Text

from ..market import hithink
from .charts import (
    C_ACCENT, C_ICE, C_WHITE, C_BASE, C_MUTED, C_RULE, C_POS, C_NEG, C_WARN, pad_cells as _pad,
)

_STATEMENT_ROWS = (
    ("利润表", "income", (
        ("operating_income", "营业收入", "yi"),
        ("operating_profit", "营业利润", "yi"),
        ("parent_holder_net_profit", "归母净利润", "yi"),
        ("research_and_development_expenses", "研发费用", "yi"),
        ("basic_eps", "基本每股收益", "yuan"),
    )),
    ("资产负债表", "balance", (
        ("assets_total", "资产总计", "yi"),
        ("total_debt", "负债合计", "yi"),
        ("holder_equity_total", "所有者权益", "yi"),
        ("cash", "货币资金", "yi"),
        ("accounts_receivable", "应收账款", "yi"),
    )),
    ("现金流量表", "cashflow", (
        ("act_cash_flow_net", "经营现流净额", "yi"),
        ("invest_cash_flow_net", "投资现流净额", "yi"),
        ("financing_cash_flow_net", "筹资现流净额", "yi"),
        ("pay_dividends_profits_interest_cash", "分红付息现金", "yi"),
        ("cash_equivalents_net_addition", "现金净增加额", "yi"),
    )),
)

def _to_float(val):
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (ValueError, TypeError, InvalidOperation):
        return None


def _fmt_yi(val):
    num = _to_float(val)
    if num is None:
        return "—"
    yi = num / 1e8
    if abs(yi) >= 100:
        return f"{yi:,.1f}亿"
    if abs(yi) >= 1:
        return f"{yi:,.2f}亿"
    wan = num / 1e4
    return f"{wan:,.1f}万"


def _fmt_val(val, mode):
    num = _to_float(val)
    if num is None:
        return "—"
    if mode == "yi":
        return _fmt_yi(num)
    if mode == "yuan":
        return f"{num:,.2f}元"
    if mode == "%":
        return f"{num:,.2f}%"
    if mode == "x":
        return f"{num:,.2f}x"
    return f"{num:,.2f}"


def _rule(width=86):
    return Text("─" * width + "\n", style=C_RULE)


def render_financials(profile, stock_label="", stmt_filter="all"):
    """Render 5-dimension indicators + 3-statement aligned Rich Text."""
    out = Text()
    symbol = profile.get("thscode", "—")
    period_cn = "年报" if profile.get("period") == "annual" else "季报"
    title = f"{stock_label}  {symbol}" if stock_label and stock_label != symbol else symbol
    out.append(f"  {title}", style=f"bold {C_WHITE}")
    out.append(f"    {period_cn}序列   ·   同花顺合并报表\n", style=C_MUTED)
    out.append(_rule())

    # 1. 5-Dimension Indicator Summary
    inds = profile.get("indicators") or {}
    abilities = inds.get("abilities") or []
    rep = inds.get("report") or "—"
    out.append("  五维财务体检", style=f"bold {C_ACCENT}")
    out.append(f"    报告期 {rep}\n", style=C_MUTED)
    if abilities:
        for ab in abilities:
            ab_key = ab.get("ability", "")
            ab_name = hithink.ABILITY_LABELS.get(ab_key, ab_key)
            items = ab.get("indicators") or []
            if not items:
                continue
            out.append(f"  {_pad(ab_name, 10)}", style=f"bold {C_ICE}")
            shown = 0
            for item in items:
                idx_id = item.get("index_id", "")
                if idx_id not in hithink.INDICATOR_LABELS:
                    continue
                label, unit = hithink.INDICATOR_LABELS[idx_id]
                num = _to_float(item.get("value"))
                if num is None:
                    continue
                if shown and shown % 3 == 0:
                    out.append("\n" + " " * 12)
                val_str = _fmt_val(num, unit)
                style = C_WHITE
                if ab_key == "growth":
                    style = C_POS if num > 0 else C_NEG if num < 0 else C_WHITE
                elif idx_id == "assets_debt_ratio" and num >= 70:
                    style = C_WARN
                elif idx_id in ("sale_gross_margin", "index_weighted_avg_roe") and num >= 15:
                    style = C_POS
                out.append(_pad(label, 14), style=C_MUTED)
                out.append(_pad(val_str, 10, right=True) + "  ", style=style)
                shown += 1
                if shown >= 3:
                    break
            out.append("\n")
    else:
        out.append("  暂无已披露五维指标数据。\n", style=C_MUTED)
    out.append("\n")

    # 2. Three Financial Statements
    for sec_title, key, rows in _STATEMENT_ROWS:
        if stmt_filter != "all" and stmt_filter != key:
            continue
        series = profile.get(key) or []
        out.append(f"  {sec_title}", style=f"bold {C_ACCENT}")
        out.append(f"    近 {len(series)} 期\n", style=C_MUTED)
        if not series:
            out.append("  暂无报表数据。\n\n", style=C_MUTED)
            continue
        # Sort chronological newest -> oldest for compact scan
        cols = series[:4]
        out.append("  " + _pad("科目", 18), style=C_MUTED)
        for c in cols:
            fp = c.get("fiscal_period") or ""
            fy = c.get("fiscal_year") or ""
            head = f"{fy} {fp}".strip()
            out.append(_pad(head, 16, right=True), style=f"bold {C_ICE}")
        out.append("\n")
        out.append(_rule())
        for field, label, mode in rows:
            out.append("  " + _pad(label, 18), style=C_BASE)
            for c in cols:
                raw = c.get(field)
                num = _to_float(raw)
                txt_val = _fmt_val(raw, mode)
                style = C_WHITE
                if field in ("act_cash_flow_net", "parent_holder_net_profit", "operating_profit") and num is not None:
                    style = C_POS if num > 0 else C_NEG if num < 0 else C_WHITE
                out.append(_pad(txt_val, 16, right=True), style=style)
            out.append("\n")
        out.append("\n")
    return out


def _sector_header(title, summary):
    out = Text()
    out.append("  " + title, style=f"bold {C_ACCENT}")
    out.append("    " + summary + "\n", style=C_MUTED)
    out.append(_rule())
    return out


def _stock_sectors(payload):
    symbol = payload.get("thscode", "—")
    sectors = payload.get("sectors") or []
    out = _sector_header(f"个股所属板块归因    {symbol}", f"共 {len(sectors)} 个板块")
    if not sectors:
        out.append("  未查询到该标的关联的同花顺行业或概念板块。\n", style=C_MUTED)
        return out
    out.append("  " + _pad("板块代码", 14) + _pad("板块名称", 24) + _pad("分类", 12)
               + _pad("最新点位", 12, True) + _pad("涨跌幅", 11, True) + _pad("成交额", 12, True) + "\n", style=C_MUTED)
    out.append(_rule())
    tag_map = dict(hithink.INDEX_TAGS)
    for sec in sectors[:40]:
        code = sec.get("thscode", "")
        name = sec.get("name", "")
        kind = tag_map.get(sec.get("type", ""), sec.get("type", "—"))
        last = _to_float(sec.get("last_price"))
        pct = _to_float(sec.get("pct"))
        turn = _to_float(sec.get("turnover"))
        pct_str = f"{pct:+.2f}%" if pct is not None else "—"
        pct_style = C_POS if (pct or 0) > 0 else C_NEG if (pct or 0) < 0 else C_MUTED
        out.append("  " + _pad(code, 14), style=C_ICE)
        out.append(_pad(name, 24), style=C_WHITE)
        out.append(_pad(kind, 12), style=C_MUTED)
        out.append(_pad(f"{last:,.2f}" if last is not None else "—", 12, True), style=C_BASE)
        out.append(_pad(pct_str, 11, True), style=pct_style)
        out.append(_pad(_fmt_yi(turn) if turn is not None else "—", 12, True) + "\n", style=C_MUTED)
    out.append("\n  提示：将任意板块代码（如 881101.TI 或 000300.SH）填入上方后点「查成分股」可展开成分列表。\n", style=C_MUTED)
    return out


def _sector_catalog(payload):
    tag_label = payload.get("tag_label", "板块目录")
    items = payload.get("items") or []
    kw = payload.get("filter") or ""
    summary = f"共 {len(items)} 项" + (f"（筛选：{kw}）" if kw else "")
    out = _sector_header(f"同花顺{tag_label}目录", summary)
    if not items:
        out.append("  没有匹配的板块。\n", style=C_MUTED)
        return out
    shown = items[:60]
    half = (len(shown) + 1) // 2
    for i in range(half):
        for j in (i, i + half):
            if j >= len(shown):
                break
            if j != i:
                out.append(" │  ", style=C_RULE)
            item = shown[j]
            out.append(("  " if j == i else "") + _pad(item.get("thscode", ""), 12), style=C_ICE)
            out.append(_pad(item.get("name", ""), 28), style=C_WHITE)
        out.append("\n")
    if len(items) > 60:
        out.append(f"\n  仅展示前 60 项，可在输入框输入关键词再点目录按钮过滤。\n", style=C_MUTED)
    return out


def _sector_constituents(payload):
    symbol = payload.get("thscode", "—")
    items = payload.get("items") or []
    out = _sector_header(f"指数 / 板块成分股    {symbol}", f"共 {len(items)} 只成分股")
    if not items:
        out.append("  未查询到成分股，请确认代码（如 000300.SH、881101.TI）。\n", style=C_MUTED)
        return out
    shown = items[:80]
    cols = 3
    for r in range(0, len(shown), cols):
        out.append("  ")
        for idx, it in enumerate(shown[r:r + cols]):
            out.append(_pad(it.get("thscode", ""), 11), style=C_ICE)
            out.append(_pad(it.get("name", ""), 16), style=C_WHITE)
            if idx < cols - 1:
                out.append("│ ", style=C_RULE)
        out.append("\n")
    if len(items) > 80:
        out.append(f"\n  已展示前 80 / {len(items)} 只成分股。\n", style=C_MUTED)
    return out


def _meta_search(payload):
    q = payload.get("query", "")
    items = payload.get("items") or []
    out = _sector_header(f"跨市场标的消歧检索    「{q}」", f"命中 {len(items)} 条")
    if not items:
        out.append("  未找到匹配标的，请尝试输入股票简称、6位代码或 ETF/指数代码。\n", style=C_MUTED)
        return out
    out.append("  " + _pad("标准代码", 14) + _pad("标的名称", 24) + _pad("资产类型", 16)
               + _pad("交易所", 9) + _pad("上市日期", 14) + "\n", style=C_MUTED)
    out.append(_rule())
    for it in items[:30]:
        out.append("  " + _pad(it.get("thscode", ""), 14), style=C_ICE)
        out.append(_pad(it.get("name", ""), 24), style=C_WHITE)
        out.append(_pad(it.get("asset_type", "—"), 16), style=C_ACCENT)
        out.append(_pad(it.get("exchange") or "—", 9), style=C_MUTED)
        out.append(_pad(it.get("list_date") or "—", 14) + "\n", style=C_MUTED)
    return out


_SECTOR_VIEWS = {
    "stock_sectors": _stock_sectors,
    "catalog": _sector_catalog,
    "constituents": _sector_constituents,
    "meta_search": _meta_search,
}


def render_sectors(mode, payload):
    """Render stock sector attribution, index catalog, constituents, or meta search."""
    render = _SECTOR_VIEWS.get(mode)
    return render(payload) if render else Text()


def render_mcp_status(results, call_result=None, exported_path=None):
    """Render official native MCP service status, tool catalog and live call output."""
    out = Text()
    out.append("  同花顺官方原生 MCP 服务矩阵", style=f"bold {C_ACCENT}")
    out.append("    Streamable HTTP · JSON-RPC 2.0\n", style=C_MUTED)
    out.append(_rule())
    desc_map = {name: (title, desc) for name, title, desc in hithink.MCP_SERVICES}
    if not results:
        for name, title, desc in hithink.MCP_SERVICES:
            out.append("  ○ ", style=C_MUTED)
            out.append(_pad(f"fuyao-{name}", 21), style=f"bold {C_WHITE}")
            out.append(_pad(title, 18), style=C_ICE)
            out.append(f"{hithink.MCP_BASE}{name}\n", style=C_MUTED)
            out.append("    " + desc + "\n", style=C_MUTED)
        out.append("\n  点击「探测 MCP 服务」可实时握手校验 4 个端点并枚举全部官方工具。\n", style=C_BASE)
    else:
        total_tools = sum(len(r.get("tools") or []) for r in results)
        online = sum(1 for r in results if r.get("ok"))
        out.append(f"  状态总览    {online}/{len(results)} 在线    共发现 {total_tools} 个官方 MCP 工具\n\n",
                   style=C_POS if online == len(results) else C_WARN)
        for r in results:
            name = r["service"]
            title, _ = desc_map.get(name, (name, ""))
            ok = r.get("ok")
            tools = r.get("tools") or []
            out.append("  ● " if ok else "  × ", style=C_POS if ok else C_NEG)
            out.append(_pad(f"fuyao-{name}", 20), style=f"bold {C_WHITE}")
            out.append(_pad(title, 17), style=C_ICE)
            if ok:
                out.append(_pad(f"{len(tools)} tools", 11), style=C_POS)
                out.append(f"{r.get('latency_ms', 0)} ms    ", style=C_MUTED)
                out.append(f"{r['url']}\n", style=C_MUTED)
                preview = " · ".join(t["name"] for t in tools[:5])
                if len(tools) > 5:
                    preview += f" … (+{len(tools) - 5})"
                out.append("    " + preview + "\n", style=C_BASE)
            else:
                out.append(f"异常：{r.get('error', '未知错误')}\n", style=C_NEG)

    if exported_path:
        out.append("\n")
        out.append(_rule())
        out.append("  已导出安全 MCP 客户端配置（无明文密钥）：\n", style=f"bold {C_POS}")
        out.append(f"  {exported_path}\n", style=C_ICE)
        out.append("  可直接复制到 Claude Desktop / Cursor / Codex 配置，设置环境变量 HITHINK_FINANCE_API_KEY 即可。\n",
                   style=C_MUTED)

    if call_result:
        out.append("\n")
        out.append(_rule())
        srv = call_result.get("service", "")
        tool = call_result.get("tool", "")
        out.append(f"  MCP 实时试调结果    fuyao-{srv}  →  {tool}\n", style=f"bold {C_ICE}")
        body = (call_result.get("text") or "").strip()
        try:
            parsed = json.loads(body)
            body = json.dumps(parsed, ensure_ascii=False, indent=2)
        except (ValueError, TypeError):
            pass
        lines = body.splitlines()[:28]
        for ln in lines:
            out.append("  " + ln[:92] + "\n", style=C_NEG if call_result.get("is_error") else C_BASE)
        if len(body.splitlines()) > 28:
            out.append("  …（结果已截断，完整内容可通过 MCP 客户端获取）\n", style=C_MUTED)
    return out


def _number(value):
    n = _to_float(value)
    return "—" if n is None else f"{n:,.4f}".rstrip("0").rstrip(".")


def _append_bars(out, data):
    bars = data.get("bars") or []
    if not bars:
        out.append("  暂无日线\n", style=C_MUTED)
        return
    out.append("  最近交易日          开盘          最高          最低          收盘          成交量\n", style=C_MUTED)
    for bar in reversed(bars[-10:]):
        values = "".join(f"{_number(bar.get(key)):>14}" for key in ("open", "high", "low", "close", "volume"))
        out.append(f"  {bar['date']}{values}\n", style=C_BASE)


def render_funds(mode, data):
    out = Text()
    if mode == "search":
        title = f"ETF 检索  {data['keyword']}" if data["keyword"] else "ETF 目录  ·  最多显示 50 只"
        out.append(f"  {title}\n", style=C_ACCENT)
        for row in data["items"]:
            out.append(f"  {row['thscode']:<14} {row.get('name') or '—'}\n", style=C_BASE)
        if not data["items"]:
            out.append("  未找到匹配的 ETF。", style=C_MUTED)
    elif mode == "index":
        out.append(f"  指数日线  {data['thscode']}\n", style=C_ACCENT)
        _append_bars(out, data)
    elif mode == "quotes":
        for code in data["symbols"]:
            quote = data["quotes"].get(code, {})
            out.append(f"  {code}    最新价 {_number(quote.get('last_price'))}    "
                       f"涨跌幅 {_fmt_val(quote.get('price_change_ratio_pct'), '%')}\n", style=C_ACCENT)
            _append_bars(out, data["history"].get(code, {}))
    elif mode == "nav":
        for code in data["symbols"]:
            nav = data["latest"].get(code, {})
            ret = data["returns"].get(code, {}).get("return_year")
            dd = data["drawdowns"].get(code, {}).get("year")
            out.append(f"  {code}    {nav.get('date', '—')}    单位净值 {_number(nav.get('unit_nav'))}    "
                       f"复权净值 {_number(nav.get('adj_nav'))}\n", style=C_ACCENT)
            out.append(f"  年度收益 {_fmt_val(ret, '%')}    年度最大回撤 {_fmt_val(dd, '%')}\n", style=C_BASE)
        if data["history"]:
            out.append("\n  近一月净值            单位          复权\n", style=C_MUTED)
            for row in reversed(data["history"]):
                out.append(f"  {row.get('date', '—')}  {_number(row.get('unit_nav')):>14}"
                           f"{_number(row.get('adj_nav')):>14}\n", style=C_BASE)
    elif mode == "profile":
        profile, portfolio, dividends = data["profile"], data["holdings"], data["dividends"]
        out.append(f"  {data['symbol']}  {profile.get('fund_name') or '—'}    "
                   f"成立日期 {profile.get('estab_date_str') or '—'}\n", style=C_ACCENT)
        out.append(f"  主要行业 {portfolio.get('main_industry') or '—'}    "
                   f"股票占比 {_fmt_val(portfolio.get('stock_ratio_pct'), '%')}\n", style=C_BASE)
        out.append("\n  披露持仓\n" if portfolio["items"] else "\n  暂无持仓数据\n", style=C_MUTED)
        for row in portfolio["items"]:
            out.append(f"  {row.get('thscode', '—')}   {row.get('stock_name', '—')}   "
                       f"{_fmt_val(row.get('hold_ratio'), '%')}\n", style=C_BASE)
        out.append(f"\n  分红 {dividends['dividend_count']} 次    每十份税后现金\n", style=C_MUTED)
        for row in dividends["items"]:
            out.append(f"  {row.get('ex_dividend_date', '—')}    "
                       f"{_number(row.get('per_ten_cash_after_tax'))}\n", style=C_BASE)
    return out
