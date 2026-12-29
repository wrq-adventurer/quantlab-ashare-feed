"""Render global research data without a modal, worker or network connection."""
from rich.text import Text

from .charts import (
    C_ACCENT, C_ICE, C_WHITE, C_BASE, C_MUTED, C_RULE, C_POS, C_NEG, C_WARN,
    pad_cells as _pad,
)

_FIN_PERIODS = (("annual", "年报"), ("quarterly", "季报"), ("ttm", "滚动TTM"))
_CCY_UNIT = {"USD": "$", "HKD": "HK$", "CNY": "¥", "EUR": "€", "GBP": "£"}


def _rule(width=88):
    return Text("─" * width + "\n", style=C_RULE)


def _fmt_money(val, ccy="USD"):
    if val is None:
        return "—"
    sym = _CCY_UNIT.get(ccy, "")
    av = abs(val)
    if av >= 1e12:
        return f"{sym}{val / 1e12:,.2f}T"
    if av >= 1e9:
        return f"{sym}{val / 1e9:,.2f}B"
    if av >= 1e6:
        return f"{sym}{val / 1e6:,.1f}M"
    if av >= 1e3:
        return f"{sym}{val / 1e3:,.1f}K"
    return f"{sym}{val:,.2f}"


def _fmt_shares(val):
    if val is None:
        return "—"
    av = abs(val)
    if av >= 1e9:
        return f"{val / 1e9:,.2f}B"
    if av >= 1e6:
        return f"{val / 1e6:,.2f}M"
    if av >= 1e3:
        return f"{val / 1e3:,.1f}K"
    return f"{int(round(val)):,}"


def _fmt_metric(val, mode, ccy="USD"):
    if val is None:
        return "—"
    if mode == "money":
        return _fmt_money(val, ccy)
    if mode == "eps":
        return f"{_CCY_UNIT.get(ccy, '')}{val:,.2f}"
    if mode == "price":
        return f"{_CCY_UNIT.get(ccy, '')}{val:,.2f}"
    if mode == "ratio_pct":
        return f"{val * 100:,.2f}%"
    if mode == "raw_pct":
        return f"{val:,.2f}%"
    if mode == "x":
        return f"{val:,.2f}x"
    if mode == "int":
        return f"{int(round(val)):,}"
    return f"{val:,.2f}"


def render_global_financials(data, stmt_filter="all"):
    """Render aligned valuation/quality grid + 3 financial statements."""
    out = Text()
    sym = data.get("yf_symbol", "—")
    name = data.get("name", sym)
    period_cn = dict(_FIN_PERIODS).get(data.get("period", "annual"), "年报")
    trade_ccy = data.get("currency", "USD")
    fin_ccy = data.get("financial_currency", trade_ccy)
    price = data.get("price")
    price_str = f"   最新价 {_fmt_metric(price, 'price', trade_ccy)}" if price is not None else ""

    title = f"{name}  {sym}" if name != sym else sym
    out.append(f"  {title}", style=f"bold {C_WHITE}")
    out.append(f"    {period_cn}   ·   财报币种 {fin_ccy}{price_str}\n", style=C_MUTED)
    out.append(_rule())

    # 1. Valuation & Quality Aligned Grid
    out.append("  估值与盈利体检", style=f"bold {C_ACCENT}")
    out.append("    Yahoo Finance 实时指标\n", style=C_MUTED)
    for grp in data.get("valuation", ()):
        items = grp.get("items") or []
        out.append(f"  {_pad(grp.get('group', ''), 10)}", style=f"bold {C_ICE}")
        for idx, it in enumerate(items):
            if idx and idx % 3 == 0:
                out.append("\n" + " " * 12)
            val = it.get("value")
            mode = it.get("mode", "num")
            ccy_use = fin_ccy if it.get("key") == "freeCashflow" else trade_ccy
            val_str = _fmt_metric(val, mode, ccy_use)
            style = C_WHITE
            if val is not None:
                if it.get("key") in ("returnOnEquity", "grossMargins", "profitMargins") and val >= 0.15:
                    style = C_POS
                elif it.get("key") == "shortPercentOfFloat" and val >= 0.08:
                    style = C_WARN
                elif it.get("key") == "freeCashflow":
                    style = C_POS if val > 0 else C_NEG
            out.append(_pad(it.get("label", ""), 13), style=C_MUTED)
            sep = "" if (idx % 3 == 2) else "  "
            out.append(_pad(val_str, 11, right=True) + sep, style=style)
        out.append("\n")
    out.append("\n")

    # 2. Three Financial Statements
    sections = (("利润表", "income"), ("资产负债表", "balance"), ("现金流量表", "cashflow"))
    for sec_title, key in sections:
        if stmt_filter != "all" and stmt_filter != key:
            continue
        stmt = data.get(key) or {}
        cols = stmt.get("columns") or []
        rows = stmt.get("rows") or []
        out.append(f"  {sec_title}", style=f"bold {C_ACCENT}")
        out.append(f"    近 {len(cols)} 期（单位：{fin_ccy}）\n", style=C_MUTED)
        if not cols:
            out.append("  暂无该周期报表数据。\n\n", style=C_MUTED)
            continue
        out.append("  " + _pad("科目", 18), style=C_MUTED)
        for col in cols:
            out.append(_pad(col, 17, right=True), style=f"bold {C_ICE}")
        out.append("\n")
        out.append(_rule())
        for r in rows:
            out.append("  " + _pad(r["label"], 18), style=C_BASE)
            for v in r["values"]:
                txt_val = _fmt_metric(v, r["mode"], fin_ccy)
                style = C_WHITE
                if r["label"] in ("净利润", "营业利润", "经营现流净额", "自由现金流") and v is not None:
                    style = C_POS if v > 0 else C_NEG if v < 0 else C_WHITE
                out.append(_pad(txt_val, 17, right=True), style=style)
            out.append("\n")
        out.append("\n")
    return out


def render_global_options(data):
    """Render US/ETF options analytics summary + aligned ATM Call/Put tables."""
    out = Text()
    sym = data.get("yf_symbol", "—")
    name = data.get("name", sym)
    ccy = data.get("currency", "USD")
    spot = data.get("spot")
    exp = data.get("selected_expiry") or "—"
    expiries = data.get("expiries") or []

    out.append(f"  {name}  {sym}", style=f"bold {C_WHITE}")
    out.append(f"    到期日 {exp}（共 {len(expiries)} 个到期日）", style=C_MUTED)
    if spot is not None:
        out.append(f"   参考现价 {_fmt_metric(spot, 'price', ccy)}", style=f"bold {C_ACCENT}")
    out.append("\n")
    out.append(_rule())

    note = data.get("note")
    if note:
        out.append(f"  {note}\n", style=C_WARN)
        return out

    s = data.get("summary") or {}
    out.append("  期权情绪与隐含波动率概览", style=f"bold {C_ACCENT}")
    out.append(f"    有效合约 {s.get('total_contracts', 0)} 个\n", style=C_MUTED)

    pcr_vol = s.get("pcr_vol")
    pcr_oi = s.get("pcr_oi")
    call_iv = s.get("atm_call_iv")
    put_iv = s.get("atm_put_iv")
    skew = s.get("iv_skew")
    max_pain = s.get("max_pain")

    grid = (
        ("成交持仓", (
            ("Call 成交量", f"{s.get('call_vol', 0):,}", C_POS),
            ("Put 成交量", f"{s.get('put_vol', 0):,}", C_NEG),
            ("P/C Vol 比", f"{pcr_vol:.2f}" if pcr_vol is not None else "—",
             C_NEG if (pcr_vol or 0) > 1.0 else C_POS if pcr_vol is not None else C_WHITE),
            ("Call 未平仓", f"{s.get('call_oi', 0):,}", C_BASE),
            ("Put 未平仓", f"{s.get('put_oi', 0):,}", C_BASE),
            ("P/C OI 比", f"{pcr_oi:.2f}" if pcr_oi is not None else "—",
             C_NEG if (pcr_oi or 0) > 1.0 else C_POS if pcr_oi is not None else C_WHITE),
        )),
        ("波动定价", (
            ("ATM Call IV", _fmt_metric(call_iv, "ratio_pct"), C_ICE),
            ("ATM Put IV", _fmt_metric(put_iv, "ratio_pct"), C_ICE),
            ("IV Skew(P-C)", f"{skew * 100:+.2f}%" if skew is not None else "—",
             C_WARN if (skew or 0) > 0.03 else C_WHITE),
            ("ATM 行权价", _fmt_metric(s.get("atm_strike"), "price", ccy), C_WHITE),
            ("最大痛点", _fmt_metric(max_pain, "price", ccy), C_ACCENT),
            ("到期日序号", f"{expiries.index(exp) + 1}/{len(expiries)}" if exp in expiries else "—", C_MUTED),
        )),
    )
    for grp_name, cells in grid:
        out.append(f"  {_pad(grp_name, 10)}", style=f"bold {C_ICE}")
        for idx, (lbl, val_str, st) in enumerate(cells):
            if idx and idx % 3 == 0:
                out.append("\n" + " " * 12)
            out.append(_pad(lbl, 13), style=C_MUTED)
            sep = "" if (idx % 3 == 2) else "  "
            out.append(_pad(val_str, 11, right=True) + sep, style=st)
        out.append("\n")
    out.append("\n")

    def _draw_side(title, rows, side_color):
        out.append(f"  {title}", style=f"bold {side_color}")
        out.append("    平值附近 ±7 档\n", style=C_MUTED)
        out.append("  " + _pad("状态", 6) + _pad("行权价", 11, True) + _pad("最新价", 10, True)
                   + _pad("买一", 10, True) + _pad("卖一", 10, True) + _pad("成交量", 11, True)
                   + _pad("未平仓OI", 11, True) + _pad("隐含波动IV", 12, True) + "\n", style=C_MUTED)
        out.append(_rule())
        if not rows:
            out.append("  暂无合约数据。\n\n", style=C_MUTED)
            return
        for r in rows:
            tag = "ITM" if r["itm"] else "OTM"
            tag_style = C_ACCENT if r["itm"] else C_MUTED
            iv_s = _fmt_metric(r["iv"], "ratio_pct")
            out.append("  " + _pad(tag, 6), style=tag_style)
            out.append(_pad(f"{r['strike']:,.2f}", 11, True), style=f"bold {C_WHITE}")
            out.append(_pad(f"{r['last']:,.2f}" if r["last"] is not None else "—", 10, True), style=C_BASE)
            out.append(_pad(f"{r['bid']:,.2f}" if r["bid"] is not None else "—", 10, True), style=C_MUTED)
            out.append(_pad(f"{r['ask']:,.2f}" if r["ask"] is not None else "—", 10, True), style=C_MUTED)
            out.append(_pad(f"{r['volume']:,}", 11, True), style=C_BASE)
            out.append(_pad(f"{r['oi']:,}", 11, True), style=C_ICE)
            out.append(_pad(iv_s, 12, True) + "\n", style=C_WARN if (r["iv"] or 0) >= 0.6 else C_WHITE)
        out.append("\n")

    _draw_side("看涨期权 Calls", data.get("calls") or [], C_POS)
    _draw_side("看跌期权 Puts", data.get("puts") or [], C_NEG)
    return out


def render_global_holders(data):
    """Render major holders, 6m insider summary, top 10 institutions, and Form 4 trades."""
    out = Text()
    sym = data.get("yf_symbol", "—")
    name = data.get("name", sym)
    ccy = data.get("currency", "USD")

    out.append(f"  {name}  {sym}", style=f"bold {C_WHITE}")
    out.append("    持股结构 · 机构重仓 · 内部人交易 (Form 4)\n", style=C_MUTED)
    out.append(_rule())

    # 1. Major holders breakdown
    major = data.get("major") or []
    out.append("  持股结构概览", style=f"bold {C_ACCENT}")
    out.append("\n")
    if major:
        out.append("  ")
        for idx, m in enumerate(major):
            if idx and idx % 2 == 0:
                out.append("\n  ")
            out.append(_pad(m["label"], 18), style=C_MUTED)
            out.append(_pad(_fmt_metric(m["value"], m["mode"], ccy), 14, right=True) + "    ", style=f"bold {C_WHITE}")
        out.append("\n\n")
    else:
        out.append("  暂无持股结构统计。\n\n", style=C_MUTED)

    # 2. Insider 6m summary
    summary = data.get("insider_summary") or []
    out.append("  近 6 个月内部人增减持汇总", style=f"bold {C_ACCENT}")
    out.append("\n")
    if summary:
        out.append("  " + _pad("统计项", 24) + _pad("股数 / 比例", 18, True) + _pad("交易笔数", 12, True) + "\n", style=C_MUTED)
        out.append(_rule())
        for s in summary:
            val_str = _fmt_metric(s["shares"], "ratio_pct") if s["is_pct"] else _fmt_shares(s["shares"])
            st = C_WHITE
            if "买入" in s["label"]:
                st = C_POS
            elif "卖出" in s["label"]:
                st = C_NEG
            elif "净增减持" in s["label"] and s["shares"] is not None:
                st = C_POS if s["shares"] > 0 else C_NEG if s["shares"] < 0 else C_WHITE
            trans_s = f"{s['trans']:,}" if s["trans"] is not None else "—"
            out.append("  " + _pad(s["label"], 24), style=C_BASE)
            out.append(_pad(val_str, 18, True), style=st)
            out.append(_pad(trans_s, 12, True) + "\n", style=C_MUTED)
        out.append("\n")
    else:
        out.append("  暂无近 6 个月内部人汇总。\n\n", style=C_MUTED)

    # 3. Top institutional holders
    insts = data.get("institutions") or []
    out.append("  Top 10 机构持仓", style=f"bold {C_ACCENT}")
    out.append(f"    共 {len(insts)} 家\n", style=C_MUTED)
    if insts:
        out.append("  " + _pad("机构名称", 28) + _pad("持股比例", 10, True) + _pad("持股数量", 12, True)
                   + _pad("持仓市值", 13, True) + _pad("季度变动", 11, True) + _pad("报告期", 12, True) + "\n",
                   style=C_MUTED)
        out.append(_rule())
        for r in insts:
            chg = r.get("pct_change")
            chg_s = f"{chg * 100:+.2f}%" if chg is not None else "—"
            chg_st = C_POS if (chg or 0) > 0 else C_NEG if (chg or 0) < 0 else C_MUTED
            out.append("  " + _pad(r["holder"], 28), style=C_WHITE)
            out.append(_pad(_fmt_metric(r["pct_held"], "ratio_pct"), 10, True), style=C_ICE)
            out.append(_pad(_fmt_shares(r["shares"]), 12, True), style=C_BASE)
            out.append(_pad(_fmt_money(r["value"], ccy), 13, True), style=C_BASE)
            out.append(_pad(chg_s, 11, True), style=chg_st)
            out.append(_pad(r["date"], 12, True) + "\n", style=C_MUTED)
        out.append("\n")
    else:
        out.append("  暂无机构持仓明细。\n\n", style=C_MUTED)

    # 4. Recent Form 4 Insider Transactions
    txs = data.get("transactions") or []
    out.append("  近期内部人交易明细", style=f"bold {C_ACCENT}")
    out.append(f"    最近 {len(txs)} 笔\n", style=C_MUTED)
    if txs:
        out.append("  " + _pad("日期", 12) + _pad("内部人", 19) + _pad("职务", 18)
                   + _pad("股数", 12, True) + _pad("金额", 13, True) + _pad("备注", 12, True) + "\n", style=C_MUTED)
        out.append(_rule())
        for tx in txs:
            act = tx["action"].lower()
            st = C_POS if ("purchase" in act or "buy" in act) else C_NEG if "sale" in act else C_BASE
            out.append("  " + _pad(tx["date"], 12), style=C_MUTED)
            out.append(_pad(tx["insider"], 19), style=C_WHITE)
            out.append(_pad(tx["position"], 18), style=C_MUTED)
            out.append(_pad(_fmt_shares(tx["shares"]), 12, True), style=st)
            out.append(_pad(_fmt_money(tx["value"], ccy), 13, True), style=st)
            out.append(_pad(tx["action"] or "—", 12, True) + "\n", style=C_MUTED)
    else:
        out.append("  暂无近期内部人交易记录。\n", style=C_MUTED)
    return out


def render_intraday_and_live(symbol_item, feeds, quotes, stream_running, stream_status):
    """Render local intraday feed coverage + real-time WebSocket streaming table."""
    out = Text()
    out.append(f"  {symbol_item.name}  {symbol_item.yf_symbol}", style=f"bold {C_WHITE}")
    out.append("    盘中分钟线本地缓存 & 实时 WebSocket 行情流\n", style=C_MUTED)
    out.append(_rule())

    # 1. Local Intraday Feeds Status
    out.append("  本地多周期行情状态", style=f"bold {C_ACCENT}")
    out.append("    自动同步至最新收盘 · 按 T 切周期 / K 看指标 / R 回测\n", style=C_MUTED)
    out.append("  " + _pad("周期", 10) + _pad("Yahoo窗口", 12) + _pad("本地状态", 14)
               + _pad("K线根数", 12, True) + _pad("日期区间", 26, True) + "\n", style=C_MUTED)
    out.append(_rule())
    rows_spec = (
        ("1m", "近 7 天"),
        ("5m", "近 60 天"),
        ("15m", "近 60 天"),
        ("1h", "近 60 天"),
        ("1d", "近 5 年"),
    )
    for iv, win in rows_spec:
        meta = feeds.get(iv)
        if meta:
            st_lbl, st_col = "已就绪", C_POS
            cnt_s = f"{meta.get('count', 0):,}"
            rng_s = f"{meta.get('start', '—')} → {meta.get('end', '—')}"
        else:
            st_lbl, st_col = "同步中…", C_WARN
            cnt_s, rng_s = "—", "正在自动拉取"
        out.append("  " + _pad(iv, 10), style=f"bold {C_ICE}")
        out.append(_pad(win, 12), style=C_MUTED)
        out.append(_pad(st_lbl, 14), style=st_col)
        out.append(_pad(cnt_s, 12, True), style=C_WHITE)
        out.append(_pad(rng_s, 26, True) + "\n", style=C_MUTED)
    out.append("\n")

    # 2. Real-time WebSocket Stream Board
    live_tag = "● LIVE 监听中" if stream_running else "○ 待机（点下方按钮连接）"
    out.append("  实时 WebSocket 行情板", style=f"bold {C_ACCENT}")
    out.append(f"    {live_tag}\n", style=C_POS if stream_running else C_MUTED)
    if stream_status:
        out.append(f"  {stream_status}\n", style=C_MUTED)
    out.append("  " + _pad("代码", 12) + _pad("最新价", 12, True) + _pad("涨跌额", 11, True)
               + _pad("涨跌幅", 11, True) + _pad("成交量", 14, True) + _pad("状态", 12, True)
               + _pad("更新时间", 12, True) + "\n", style=C_MUTED)
    out.append(_rule())
    if not quotes:
        out.append("  正在加载初始行情快照…\n", style=C_MUTED)
        return out
    for sym, q in quotes.items():
        chg = q.get("change")
        pct = q.get("change_pct")
        st_color = C_POS if (chg or 0) > 0 else C_NEG if (chg or 0) < 0 else C_WHITE
        px_s = f"{q['price']:,.2f}" if q.get("price") is not None else "—"
        chg_s = f"{chg:+,.2f}" if chg is not None else "—"
        pct_s = f"{pct:+.2f}%" if pct is not None else "—"
        vol_s = _fmt_shares(q.get("volume"))
        state_s = ("LIVE" if q.get("live") else str(q.get("state") or "CLOSE"))[:10]
        out.append("  " + _pad(sym, 12), style=f"bold {C_ICE}" if q.get("live") else C_ICE)
        out.append(_pad(px_s, 12, True), style=f"bold {C_WHITE}")
        out.append(_pad(chg_s, 11, True), style=st_color)
        out.append(_pad(pct_s, 11, True), style=st_color)
        out.append(_pad(vol_s, 14, True), style=C_BASE)
        out.append(_pad(state_s, 12, True), style=C_POS if q.get("live") else C_MUTED)
        out.append(_pad(q.get("updated", "—"), 12, True) + "\n", style=C_MUTED)
    return out
