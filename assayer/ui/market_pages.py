"""Data center, stock picker and market details rendered on the workbench."""
from .. import APP_NAME
from ..market.adjust import DESCRIPTIONS as ADJ_DESCRIPTIONS
from ..market.bulk import provider_name
from .charts import (
    ACTIVE, AXIS, BASE, BOLD, BUTTON, GOLD, GREEN, LINE, MUTED, WHITE, chart, fit, pair, price, samples, txt,
)
from ..market.global_market import global_candles, to_yf_symbol
from .screen import rule
from ..market.series import cn_candles
from ..market.stocks import FILTERS, is_global_stock, is_hk, is_stock, quantity


def bulk_page(view):
    d, s = view.d, view.store
    if d.busy:
        _bulk_progress(view)
        return
    if d.bulk_path is not None:
        _bulk_import(view)
        return
    view.title("全市场日线", f"近 10 年   沪 / 深 / 京   {s.adjust_label}")
    if not s.pack:
        _bulk_setup(view)
        return
    _bulk_coverage(view)
    if view.h >= 22:
        _bulk_adjustments(view)
    _bulk_actions(view)
    if view.h >= 27 and s.pack["missing"]:
        _missing_stocks(view)


def _bulk_progress(view):
    d, w = view.d, view.w
    view.title(d.busy, APP_NAME)
    label, n, total = d.progress
    caption = f"{n/total:.0%}" if total else "准备中"
    view.add(pair(txt((label, BOLD)), txt((caption, WHITE)), w))
    filled = min(w, round(w*n/total)) if total else 0
    view.add(txt(("━" * filled, GREEN), ("─" * (w-filled), LINE)))
    if total:
        status = (f"{n/1048576:.0f} / {total/1048576:.0f} MiB" if total > 1_000_000
                  else f"{n:,} / {total:,}")
        view.add(txt((status, MUTED)))
    view.add()
    view.add(txt(("仅处理行情，个人自选、策略和回放保留。", BASE)))


def _bulk_import(view):
    d, w = view.d, view.w
    view.title("从文件导入", "全市场日线")
    view.heading("本机文件路径", "Ctrl+U 清空")
    line = txt((d.bulk_path or "请粘贴完整文件路径", WHITE))
    while line.cell_len > w-4:
        line = line[1:]
    view.add(txt(" ", line, "_"), selected=True)
    view.add()
    view.add(txt((f"支持 {APP_NAME} 离线包 .qlpack", BASE)))
    view.add(txt(("支持通达信沪深京日线整包 hsjday.zip", BASE)))
    view.add(txt(("按整包最新交易日向前保留 10 年日线。", BASE)))
    view.add(txt(("原始 ZIP 缺少本地名录时需联网获取名录。", MUTED)))
    view.add()
    view.actions(("Enter 校验并导入", "enter"), ("Esc 返回", "escape"))


def _bulk_setup(view):
    view.heading("导入 A 股行情", "首次使用")
    view.add(txt(("一次导入，之后可以离线选择股票和回测。", WHITE)))
    view.add()
    view.actions(("H 同花顺", "h"), ("D 联网下载", "d"), ("I 本地导入", "i"))
    view.add()
    view.add(txt(("同花顺支持通过 API Key 同步十年日线。", BASE)))
    view.add(txt(("通达信和巨潮名录可在线下载，约 530 MiB。", BASE)))
    view.add(txt(("本地导入支持 .qlpack 和 hsjday.zip。", BASE)))
    view.add()
    view.add(txt(("含日、周、月、季、年线。分钟线按股下载。", MUTED)))
    view.add(txt((f"已有单股行情可按 {view.cap('s')} 查看。Esc 跳过。", MUTED)))


def _bulk_coverage(view):
    pack, w = view.store.pack, view.w
    count = len(pack["feeds"])
    total = count + len(pack["missing"])
    view.add(pair(txt((f"{count:,}", BOLD), (f" / {total:,} 只   已有日线", BASE)),
                  txt((f"{pack['total']:,} 根", WHITE)), w))
    n = min(w-int(count < total), round(w*count/total))
    view.add(txt(("━"*n, GREEN), ("─"*(w-n), GOLD)))
    view.add(pair(txt((provider_name(pack) + "日线", MUTED)), txt((pack["first"]+"  →  "+pack["latest"], WHITE)), w))
    if view.h >= 22:
        view.add()
    view.heading("市场覆盖", "日线股票数")
    peak = max(pack["exchanges"].values())
    for k, name in (("sh", "上海"), ("sz", "深圳"), ("bj", "北京")):
        value = pack["exchanges"].get(k, 0)
        width = w - 16
        size = round(width*value/peak)
        view.add(pair(txt((name+"   ", BASE), ("▪"*size, GREEN), ("·"*(width-size), LINE)),
                      txt((f"{value:,}", WHITE)), w))
    view.add()
    view.add(pair(txt((f"有 {pack['latest']} 日线", BASE)), txt((f"{pack['latest_count']:,} 只", WHITE)), w))
    view.add(pair(txt(("止于更早日期  /  无日线", BASE)),
                  txt((f"{len(pack['lagging'])} 只   /   {len(pack['missing'])} 只", GOLD)), w))


def _bulk_adjustments(view):
    s = view.store
    view.add()
    adj = s.adjust_info
    adj_line = (f"复权因子  已安装（{adj['stock_count']:,} 股 · {adj['event_count']:,} 条除权除息 · 当前 {s.adjust_label}）"
                if adj else f"复权因子  尚未安装（按 {view.cap('g')} 每日更新 或 {view.cap('h')} 同花顺同步自动获取）")
    view.add(txt((adj_line, GREEN if adj else GOLD)))
    view.add(txt((f"名录  巨潮资讯    日线  {provider_name(s.pack)}    分时  按需下载", MUTED)))
    view.add(txt(("逐股明细  workspace/market/ashares/coverage.csv", MUTED)))


def _bulk_actions(view):
    d, w = view.d, view.w
    view.add()
    view.actions(("G 每日更新", "g"), ("H 同花顺", "h"), ("D 通达信", "d"), ("I 导入", "i"), ("E 导出", "e"),
                 *([("S 股票池", "s")] if w >= 66 else []))
    if d.exported:
        view.add(txt(("已导出  workspace/exports/", GREEN)))
        view.add(txt((d.exported.name, WHITE)))
    else:
        view.add(txt(("导出包仅含名录和日线，不含个人实验。", MUTED)))


def _missing_stocks(view):
    s, w = view.store, view.w
    view.add()
    view.heading("未取得日线", "保留代码，不填补行情")
    columns = max(1, w // 24)
    missing = s.pack["missing"]
    for offset in range(0, len(missing), columns):
        if len(view.lines) >= view.h:
            break
        row = txt()
        for code in missing[offset:offset+columns]:
            row.append(fit(txt((code.upper()+"  ", MUTED), (s.name(code), BASE)), 24))
        view.add(row)


def picker(view):
    _picker_search(view)
    _picker_table(view)
    code = view.d.picker.selected
    _picker_preview(view, code)
    _picker_actions(view, code)


def _picker_search(view):
    s, p, w = view.store, view.d.picker, view.w
    stamp = "巨潮 " + s.directory_date if s.directory_date else "Ctrl+R 获取名录"
    view.title("A 股股票池", f"{len(s.stocks):,} 只   /   {stamp}")
    prompt = txt((" 搜索  ", BOLD))
    if p.query:
        prompt.append(p.query + "_", WHITE)
    else:
        prompt.append("代码、简称、拼音首字母", MUTED)
    position = f"{p.cursor+1:,} / {len(p.matches):,} " if p.matches else "无结果 "
    view.add(pair(prompt, txt((position, BASE)), w), selected=True)
    view.add()
    choices = txt()
    for i, name in enumerate(FILTERS):
        start = view.x + choices.cell_len
        choices.append(" " + name + " ", ACTIVE if p.tab == i else BUTTON)
        view.hits.append((start, 2+len(view.lines), view.x + choices.cell_len, "filter", i))
        choices.append(" ")
    view.add(choices)
    if view.h >= 22:
        view.add()


def _stock_row(w, fields, *, selected=False, heading=False):
    star, code, name, board, initials, last, status = fields
    style = MUTED if heading else BOLD if selected else BASE
    line = fit(txt((star, GOLD if star == " ●" else MUTED)), 4)
    line = fit(txt(line, (code, style)), 15)
    line = fit(txt(line, (name, style)), 29)
    line = fit(txt(line, (board, MUTED)), 38)
    if w >= 58:
        line = fit(txt(line, (initials, MUTED)), 49)
    if w >= 72:
        line.append(last, MUTED)
    return pair(line, txt((status + " ", WHITE if status == "使用中" else MUTED)), w)


def _picker_table(view):
    s, p, w = view.store, view.d.picker, view.w
    headings = (" 选", "代码", "简称", "板块", "拼音", "日线截至", "行情")
    view.add(_stock_row(w, headings, heading=True))
    view.add(rule(w))
    free = view.h - len(view.lines) - 4
    preview = min(9, free - 7) if free >= 14 and p.tab in (0, 1, 2) else 0
    p.page_size = max(1, free - preview)
    start = p.cursor // p.page_size * p.page_size
    for index in range(start, min(start + p.page_size, len(p.matches))):
        code = p.matches[index]
        stock = s.stocks[code]
        last = s.feeds.get(code, {}).get("1d", {}).get("end", "—")
        status = ("使用中" if code == s.market else "本地" if code in s.catalog else
                  "无日线" if code in s.pack.get("missing", ()) else "待下载")
        star = " ●" if code in s.favorites else " ·"
        selected = p.cursor == index
        fields = (star, code.upper(), stock.name, stock.board, stock.initials.upper(), last, status)
        view.add(_stock_row(w, fields, selected=selected), ("pick", code), selected)
        view.hits.append((view.x, 1+len(view.lines), view.x+4, "favorite", code))
    if not p.matches:
        msg = ("还没有自选股，切到全部后按空格添加。" if not p.query and p.tab == 1
               else "没有匹配的股票，试试切换分类或清空搜索。")
        view.add(txt((msg, MUTED)))
        view.add(txt(("可输入 300750、宁德时代 或 NDSD", BASE)))


def _picker_preview(view, code):
    s, w = view.store, view.w
    space = view.h - len(view.lines) - 4
    if space >= 7 and code in s.feeds:
        bars = s.recent_bars(code)
        last = bars[-1]
        view.add()
        view.add(pair(txt((s.name(code) + "  ", BOLD), (f"近 {len(bars)} 个交易日", MUTED)),
                      txt(("收盘  ", MUTED), (price(last.close, 100), WHITE)), w))
        values = [b.close for b in bars]
        for line in chart(samples(values, w - AXIS), min(space - 3, 10), prices=True, scale_by=100):
            view.add(line)
        view.add(pair(txt((f"{bars[0].time:%Y-%m-%d}", MUTED)),
                      txt((f"{last.time:%Y-%m-%d}" + " " * AXIS, MUTED)), w))
    elif space >= 5 and code and code not in s.feeds:
        view.add()
        view.heading("下载历史行情", "新浪财经")
        view.add(txt(("按 Enter 获取日线、5 分钟线和 1 分钟线。", BASE)))
        view.add(txt(("可用周期按校验结果显示。按空格可先加入自选。", MUTED)))


def _picker_actions(view, code):
    s, w = view.store, view.w
    while len(view.lines) < view.h - 4:
        view.add()
    view.add(rule(w))
    if code:
        stock = s.stocks[code]
        local = code in s.catalog
        desc = f"{stock.name}  {code.upper()}   {stock.board}"
        view.add(pair(txt((desc, BOLD)), txt((f"{quantity(code)} 股 / 手", MUTED)), w))
        if local:
            meta = s.feeds[code]["1d"]
            note = f"日线 {meta['count']:,} 根    {meta['start']} → {meta['end']}"
        else:
            note = ("整包中无日线，按 Enter 向新浪查询。" if code in s.pack.get("missing", ()) else
                    "首次从新浪财经下载历史行情，保存在本机。")
        view.add(txt((note, MUTED)))
        view.actions(("Enter 选用" if local else "Enter 下载并选用", "enter"),
                     ("Space 移出自选" if code in s.favorites else "Space 加入自选", "space"))
    else:
        view.actions(("Ctrl+U 清空", "ctrl+u"), ("Ctrl+R 更新名录", "ctrl+r"), ("Esc 返回", "escape"))


def data(view):
    _market_list(view)
    if not view.store.feeds or view.store.market not in view.store.feeds:
        _empty_market_details(view)
    elif view.store.global_equity:
        _global_market_details(view)
    else:
        _ashare_details(view)


def _market_list(view):
    s = view.store
    keys = list(s.catalog)
    selected = keys.index(s.market)
    if view.h >= 23:
        view.add()
    btn_g = txt((f" {view.cap('g')} 港美股 ", BUTTON))
    btn_s = txt((f" {view.cap('s')} A股池 ", ACTIVE))
    right = txt(btn_g, " ", btn_s)
    g_left = view.x + view.w - right.cell_len
    s_left = g_left + btn_g.cell_len + 1
    row_y = len(view.lines) + 2
    view.hits.append((g_left, row_y, g_left + btn_g.cell_len, "g", None))
    view.hits.append((s_left, row_y, view.x + view.w, "s", None))
    view.add(pair(txt(("行情数据  ", BOLD), (f"本地 {selected+1}/{len(keys)}", MUTED)), right, view.w))
    view.add()
    count = min(7, max(4, view.h - 18))
    start = max(0, min(selected-count//2, len(keys)-count))
    for key in keys[start:start+count]:
        current = s.market == key
        label = (s.name(key) + "   " + to_yf_symbol(key) if is_global_stock(key) else
                 s.name(key) + "   " + key.upper())
        view.add(pair(txt((("› " if current else "  ") + label, WHITE)),
                      txt(("已选用 " if current else "切换 ", BASE)), view.w),
                 ("market", key), current)
    view.add()


def _global_market_details(view):
    s = view.store
    feeds = s.feeds[s.market]
    daily = feeds["1d"]
    zone = "香港时间" if is_hk(s.market) else "美东时间"
    view.heading(view.symbol + "   " + view.interval, f"{zone}  /  前复权  /  yfinance")
    view.add(txt((s.span.label(s.market, s.root), WHITE)))
    intra = [f"{p} {feeds[p]['days']} 日" for p in ("1m", "5m", "15m", "1h") if p in feeds]
    summary = "    ".join(intra + [f"日线 {daily['count']:,} 根", f"币种 {view.cash}"])
    view.add(txt((summary, BASE)))
    view.add(txt((view.execution, MUTED)))
    view.add()
    view.actions(("T  时间线", "t"), ("K  看指标", "k"), ("R  运行", "r"),
                 ("M  财务·期权·实时", "m"), ("G  港美股", "g"))
    _daily_chart(view, daily, "前复权")


def _ashare_details(view):
    s = view.store
    view.heading(view.symbol + "   " + view.interval, f"北京时间  /  {s.adjust_label}")
    view.add(txt((s.span.label(s.market, s.root), WHITE)))
    feeds = s.feeds[s.market]
    daily = feeds["1d"]
    sources = [f"{p} {feeds[p]['days']} 日" if p in feeds else f"{p} 暂缺" for p in ("1m", "5m")]
    ev_count = s.adjust_events_count(s.market)
    adj_tag = f"除权事件 {ev_count} 次" if s.adjust_info else "未装复权因子"
    view.add(txt(("    ".join(sources + [f"日线 {daily['count']:,} 根", adj_tag]), BASE)))
    gaps = any(v.get("excluded_days") for v in feeds.values())
    if len(feeds) > 1:
        view.add(txt(("已排除不完整或价格不一致的分时日期。" if gaps else "盘中周期按上下午分别合成。", BASE)))
    if any(v.get("intraday_minus_daily_shares") for v in feeds.values()):
        view.add(txt(("部分日期的分钟成交量合计与日线有差异。", GOLD)))
    view.add(txt((view.execution, MUTED)))
    if s.adjust == "none" or not s.adjust_info:
        view.add(txt(("当前未复权：分红送转日会出现价格缺口，可在 7 设置切换前/后复权。", GOLD)))
    else:
        view.add(txt((ADJ_DESCRIPTIONS[s.adjust] + "，可在 7 设置切换。", MUTED)))
    view.add()
    view.actions(("T  时间线", "t"), ("K  看指标", "k"), ("R  运行", "r"), ("M  财务·板块·MCP", "m"))
    _daily_chart(view, daily, s.adjust_label)


def _daily_chart(view, daily, adjustment):
    if view.h - len(view.lines) < 6:
        return
    s = view.store
    view.add()
    view.add(txt((f"{adjustment}收盘价    {daily['start'][:7]} 至 {daily['end'][:7]}", MUTED)))
    bars = (global_candles(s.root, s.market, "1d") if s.global_equity
            else cn_candles(s.root, s.market, "1d", adjust=s.adjust))
    values = [b.close for b in bars]
    for line in chart(samples(values, view.w - AXIS), view.h - len(view.lines),
                      prices=True, scale_by=100):
        view.add(line)


def _empty_market_details(view):
    view.heading("尚未导入本地股票行情", "A 股 / 港美股")
    view.add(txt(("请先在数据中心导入 A 股近十年日线整包，或同步港美股行情。", WHITE)))
    view.add(txt(("导入完成后即可离线浏览 K 线、技术指标并执行 NautilusTrader 回测。", MUTED)))
    view.add()
    view.actions(("U  数据中心", "u"), ("G  港美股同步", "g"), ("S  A 股池", "s"))
