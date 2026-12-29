"""Cell-based layout for terminal dashboard and unified account-ledger playback."""
from rich.text import Text

from .. import APP_NAME
from .charts import (
    ACTIVE, AXIS, BASE, BOLD, GOLD, GREEN, LINE, MUTED, PANEL, RED, TAG, WHITE, chart, fit, indices, pair,
    price, sign, timescale, txt,
)
from ..market.global_market import global_currency, is_global_stock, is_hk, to_yf_symbol
from .player import Player
from ..market.series import CN
from ..core.shortcuts import event_key, key_name
from ..market.stocks import is_stock
from .studypage import catalog_rows, study_page
from ..strategy.tape import GLOBAL_ORDER_SHARES, StudyPreview


def rule(w):
    return txt(("─" * w, LINE))


def keycap(key, name):
    return txt((f" {key} ", f"bold {WHITE} on {TAG}"), (" " + name, BASE))


def money(value):
    return f"{value:+,.2f}" if value else "0.00"


def currency_prefix(cash: str) -> str:
    if cash == "CNY":
        return "¥"
    if cash == "HKD":
        return "HK$"
    return "$"


def signal_evidence(reading):
    left, right, matched = reading
    if left is None or right is None:
        return "指标尚无值"
    return f"{left:,.4f} 对 {right:,.4f} · {'满足' if matched else '未满足'}"


def signal_details(tape, index):
    previous = tape.previous_close(index)
    if not previous:
        return ["首日回放未包含前一交易日信号。"]
    stamp = previous.time.strftime("%Y-%m-%d %H:%M" if tape.template else "%Y-%m-%d")
    lines = [f"{stamp} 收盘信号"]
    for label, condition, reading in zip(("买入", "卖出"), (tape.plan.buy, tape.plan.sell),
                                         previous.signal, strict=True):
        lines.append(f"{label} {condition.describe()}  {signal_evidence(reading)}")
    return lines


class Screen:
    back_label = "工作台"
    event_label = "事件"

    def __init__(self, player: Player, width, height, market_name=None, *, shortcuts=None):
        self.p = player
        self.f = player.frame
        self.frames = player.tape.frames
        m = player.tape.market
        self.cn_stock = is_stock(m)
        self.global_stock = is_global_stock(m)
        self.stock = True
        self.stock_name = market_name or (to_yf_symbol(m) if self.global_stock else CN.get(m, m[2:]))
        self.cash = "CNY" if self.cn_stock else global_currency(m)
        self.ccy = currency_prefix(self.cash)
        self.zone = "北京" if self.cn_stock else ("香港" if is_hk(m) else "美东")
        self.symbol = to_yf_symbol(m) if self.global_stock else m[2:]
        self.period = player.tape.span.period
        self.units = 100
        self.width, self.height = width, height
        self.rows = height - 5
        self.preview = isinstance(player.tape, StudyPreview)
        self.side = min(30, max(22, width // 4)) if width >= 77 and not self.preview else 0
        self.left = self.side + 3 if self.side else 1
        self.w = width - self.left - 1
        self.hits = []
        self.shortcuts = shortcuts
        self.back_width = 17 if width >= 77 else 11
        self.quit_width = keycap(self.cap("q"), "退出").cell_len + 1

    def cap(self, key):
        return self.shortcuts.label("replay", key) if self.shortcuts else key_name(key)

    def click(self, x, y):
        for x0, x1, y0, y1, action in reversed(self.hits):
            if x0 <= x < x1 and y0 <= y < y1:
                return action(x - x0)

    def replay_click(self, x, y):
        if y == 0 and x < self.back_width:
            return "back"
        if y == self.height - 1 and x >= self.width - self.quit_width:
            return "quit"
        self.click(x, y)
        return "redraw"

    def replay_key(self, event):
        p = self.p
        if p.goto is not None:
            p.goto_key(event.key, (event.character or "").lower())
            return "redraw"
        pressed = event_key(event)
        key = self.shortcuts.resolve("replay", pressed) if self.shortcuts else pressed
        if key == "q":
            return "quit"
        if p.catalog_original is not None:
            self.catalog_key(key, key)
        elif key in ("b", "e") or (key == "escape" and (p.page == 1 or self.preview)):
            return "edit" if key == "e" else "back"
        elif key == "t":
            return "timeline"
        elif key == "g":
            self.goto()
        elif key in ("5", "i", "k"):
            p.show(6)
        elif key in ("6", "p"):
            p.show(7)
        elif p.page == 6 and key == "m":
            p.catalog()
        elif p.page == 6 and key in ("up", "down", "tab", "shift+tab"):
            p.study_step(-1 if key in ("up", "shift+tab") else 1, "tab" in key)
        elif key in ("1", "2", "3", "4"):
            p.show(int(key))
        elif key == "space":
            p.toggle()
        elif key in ("left", "right", "pageup", "pagedown"):
            p.seek(p.cursor + {"left": -1, "right": 1, "pageup": -60, "pagedown": 60}[key])
        elif key in ("home", "end"):
            p.seek(0 if key == "home" else p.last)
        elif key in ("[", "]"):
            p.jump(-1 if key == "[" else 1)
        elif key in ("-", "+", "="):
            p.speed_up(-1 if key == "-" else 1)
        elif key == "enter":
            p.show(1 if p.page == 2 else 2)
        elif key == "z":
            self.zoom()
            if p.page != 6:
                p.page = 1
        elif key == "c":
            p.show(3)
        elif key == "escape":
            p.show(1)
        elif key == "?":
            p.show(1 if p.page == 5 else 5)
        else:
            return None
        return "redraw"

    def catalog_key(self, key, char):
        p = self.p
        if key in ("escape", "enter") or char == "m":
            p.catalog(cancel=key == "escape")
        elif key in ("left", "right", "tab", "shift+tab"):
            p.study_step(-1 if key in ("left", "shift+tab") else 1, "tab" in key)
        elif key in ("up", "down"):
            rows = list(catalog_rows(p.studies.menu, self.w))
            i = next(i for i, row in enumerate(rows) if p.selected in row)
            row = rows[(i + (1 if key == "down" else -1)) % len(rows)]
            p.selected = row[min(len(row) - 1, rows[i].index(p.selected))]

    def scale(self, xs, full_day=False):
        return timescale(self.p.tape.bars, xs, True, closing=True)

    def header(self):
        p = self.p
        line = txt((f"  ‹ {self.cap('b')}  {self.back_label}      " if self.width >= 77 else
                    f" ‹ {self.back_label}   ", BOLD))
        self.back_width = line.cell_len
        if self.preview:
            line.append(f"{self.symbol} {self.period}  只读行情  ·  样本不足，未执行回测", GOLD)
            return fit(line, self.width)
        for i, name in enumerate(("回放", "成交", "成本", "检查", "指标", "统计"), 1):
            page = i if i < 5 else i + 1
            begin = line.cell_len
            caption = f" {i} {name} " if self.width >= 95 else f"{i} {name}"
            line.append(caption, ACTIVE if p.page == page else MUTED)
            self.hits.append((begin, line.cell_len, 0, 1, lambda _, n=page: p.show(n)))
            line.append(" ")
        state = "▶ 播放" if p.playing else ("■ 结束" if p.cursor == p.last else "‖ 暂停")
        right = txt()
        if self.width >= 109:
            right.append(self.stock_name + " SIM   ", MUTED)
        if self.width >= 83:
            right.append(f"{p.speed:>3} 根/s   ", BASE)
        right.append(f"{state}  ", GREEN if p.playing else GOLD if p.cursor < p.last else WHITE)
        line = pair(line, right, self.width)
        line.stylize_before("on " + PANEL)
        if p.catalog_original is None:
            self.hits.append((self.width - 9, self.width, 0, 1, lambda _: p.toggle()))
        return line

    def timeline_labels(self):
        p = self.p
        stamp = p.tape.bars[p.cursor].end
        date = stamp.strftime("%Y-%m-%d %H:%M")
        left = txt(("  " + date, BOLD), (" " + self.zone + "   ", MUTED))
        right = txt((f"   {p.cursor + 1:>6,}", WHITE), (f" / {p.last + 1:,}  ", MUTED))
        return left, right

    def timeline(self):
        p = self.p
        if p.goto is not None:
            return fit(txt(("  跳到 ", WHITE), (p.goto + "_  ", GOLD),
                           (p.jump_error or "YYYYMMDD 或 YYYYMMDDHHMM    Enter 确认  Esc 取消", MUTED)), self.width)
        left, right = self.timeline_labels()
        span = self.width - left.cell_len - right.cell_len
        at = round((span - 1) * p.cursor / p.last) if p.last else span - 1
        self.hits.append((left.cell_len, left.cell_len + span, self.height - 2,
                          self.height - 1, lambda x: p.seek(round(x * p.last / (span - 1)) if span > 1 else 0)))
        return txt(left, ("━" * at, BASE), ("●", WHITE), ("─" * (span - at - 1), LINE), right)

    def controls(self):
        p = self.p
        toggle = "暂停" if p.playing else "重播" if p.cursor == p.last else "播放"
        items = [(self.cap("space"), toggle, p.toggle), ("← →", "逐根", None),
                 ("[ ]", self.event_label, None)]
        if self.preview:
            items.pop()
        if p.catalog_original is not None:
            items = [("Enter", "选用", p.catalog), ("Tab", "分组", lambda: p.study_step(1, True)),
                     ("Esc", "取消", lambda: p.catalog(cancel=True))]
        elif p.page == 6:
            items += [(self.cap("m"), "目录", p.catalog), ("Tab", "分组", lambda: p.study_step(1, True)),
                      ("↑ ↓", "指标", lambda: p.study_step(1)), (self.cap("g"), "定位", self.goto)]
        elif p.page == 3:
            items.append(("End", "看全程", lambda: p.seek(p.last)))
        elif p.page == 1:
            items += [("Enter", "拆解", lambda: p.show(2)), ("- +", "变速", None),
                      (self.cap("z"), "缩放", self.zoom)]
        else:
            items += [("Esc", "回放", lambda: p.show(1)),
                      ("End", "看全程", lambda: p.seek(p.last))]
        items += [(self.cap("g"), "定位", self.goto)] if p.page != 6 else []
        if p.catalog_original is None and not self.preview:
            items += [("?", "帮助", lambda: p.show(5))]
        line = txt(" ")
        for key, name, action in items:
            item = keycap(key, name)
            if line.cell_len + item.cell_len + self.quit_width + 1 > self.width:
                break
            start = line.cell_len
            line.append(item)
            if action:
                self.hits.append((start, line.cell_len, self.height - 1, self.height,
                                  lambda _, fn=action: fn()))
            else:
                adjust = {"[ ]": p.jump, "- +": p.speed_up,
                          "← →": lambda d: p.seek(p.cursor + d)}[key]
                self.hits.append((start, line.cell_len, self.height - 1, self.height,
                                  lambda x, fn=adjust: fn(-1 if x < 2 else 1)))
            line.append("  ")
        result = pair(line, txt(keycap(self.cap("q"), "退出"), " "), self.width)
        result.stylize_before("on " + PANEL)
        return result

    def goto(self):
        self.p.playing = False
        self.p.goto = self.p.jump_error = ""

    def zoom(self):
        self.p.zoom = self.p.zoom * 2 if self.p.zoom < 4 else 1

    @property
    def overlay(self):
        return self.p.averages[-1] if self.p.averages else None

    def price_label(self):
        overlay = self.overlay
        return overlay[0] if overlay else ""

    def price_overlay(self, xs):
        overlay = self.overlay
        if overlay is None:
            return None
        values = overlay[1]
        return [values[i] * self.units if values[i] is not None else None for i in xs]

    def pnl_basis(self):
        return "含模拟费用与滑点" if self.cn_stock else f"T+0 现金账户 · 每笔 {GLOBAL_ORDER_SHARES} 股"

    def overview_context(self):
        f = self.f
        plan = self.p.tape.spec
        caption = txt(("策略回放  ", BOLD), ((self.stock_name or self.symbol) + "  ", BASE), (plan.name, WHITE))
        if self.side:
            return [caption]
        return [caption, txt((f"目标 {f.target:.0%}   持有 {f.shares:,} 股   权益 {self.ccy}{f.equity:,.2f}", WHITE))]

    def no_fills_hint(self):
        if self.f.messages:
            return self.event_text(self.f.messages[-1])
        if self.p.tape.template and self.f.signal[0][1] is None:
            return f"慢线预热中，需要 {self.p.tape.template.slow} 根。"
        return "截至当前交易日尚无成交。按 ] 查看下一个事件。"

    @staticmethod
    def event_text(message):
        return txt((message, GOLD if message.startswith("⛔") else BASE))

    def sidebar(self):
        f, t = self.f, self.p.tape
        width = self.side - 4
        sections = [
            ("策略回放", (("引擎", "Nautilus"), ("标的", self.symbol + "  " + self.period),
                        ("目标仓位", f"{f.target:.0%}"), ("持有股数", f"{f.shares:,}"))),
            ("模拟账户", (("权益", f"{f.equity:,.2f}"), ("现金", f"{f.cash:,.2f}"),
                        ("累计收益", f"{f.pnl / t.starting_cash:+.2%}"), ("最大回撤", f"{f.max_drawdown:.2f}%"))),
            ("成交与费用", (("成交", f"{f.count:,} 笔"), ("拒单", f"{f.blocked:,} 次"),
                          ("费用", f"{f.fees:,.2f}"))),
        ]
        lines = []
        for heading, rows in sections:
            if lines:
                lines.append(rule(width))
            lines.append(txt((heading, BOLD)))
            lines.extend(pair(txt((label, MUTED)), txt((value, WHITE)), width) for label, value in rows)
        return [txt("  ", fit(row, width), "  ") for row in lines]

    def render(self):
        self.hits.clear()
        w, h = self.width, self.height
        if w < 68 or h < 23:
            self.p.playing = False
            small = [txt((f" {APP_NAME}", BOLD)), txt(" 请扩大终端至 68 × 23 以上"),
                     txt(f" 当前 {w} × {h}  /  {self.cap('space')} 继续  {self.cap('q')} 退出")]
            return Text("\n").join(fit(line, w) for line in small[:h])
        pages = (self.overview, self.detail, self.cost, self.checks, self.help_page,
                 lambda: study_page(self), self.stats)
        content = pages[self.p.page - 1]()
        side = self.sidebar() if self.side else []
        lines = [self.header(), rule(w)]
        for i in range(self.rows):
            row = txt()
            if self.side:
                row.append(fit(side[i] if i < len(side) else txt(), self.side))
                row.append("│", LINE)
            row.append("  " if self.side else " ")
            row.append(fit(content[i] if i < len(content) else txt(), self.w))
            lines.append(fit(row, w))
        lines += [rule(w), self.timeline(), self.controls()]
        return Text("\n").join(lines)

    def chart_area(self, lines, xs, height, *, prices=False):
        """Keep the x-axis and seek targets aligned for price and P&L."""
        p = self.p
        columns = self.w - AXIS
        sampled = [self.frames[i] for i in xs]
        marks, secondary = {}, None
        targets = xs.copy()
        if prices:
            series = [f.close for f in sampled]
            secondary = self.price_overlay(xs)
            for i in p.tape.events[:p.event_count]:
                if i >= xs[0] and self.frames[i].fills:
                    x = round((i - xs[0]) * (columns - 1) / max(1, p.cursor - xs[0]))
                    marks[x] = self.frames[i].fills[-1].side
                    targets[x] = i
                    series[x] = self.frames[i].close
        else:
            series = [f.pnl for f in sampled]
        y = 2 + len(lines)
        self.hits.append((self.left, self.left + columns, y, y + height,
                          lambda x: p.seek(targets[x])))
        lines += chart(series, height, secondary=secondary, prices=prices, marks=marks, scale_by=self.units)

    def overview(self):
        w, p, f = self.w, self.p, self.f
        cols = w - AXIS
        xs = indices(max(0, p.cursor - (cols - 1) * p.zoom), p.cursor, cols)
        gap = int(self.rows >= 27)
        fills = min(7, max(2, (self.rows - 8) // 4))
        context = self.overview_context()
        plot_space = self.rows - gap - fills - 7 - len(context)
        pnl_h = max(3, plot_space // 3)
        price_h = plot_space - pnl_h
        title = txt((self.symbol, BOLD), (f"  {self.period}   ", MUTED), (price(f.close, self.units), WHITE))
        legend = txt()
        overlay_label = self.price_label()
        if w >= 50 and overlay_label:
            legend.append(overlay_label + "   ", MUTED)
        legend.append("▲ 买", GREEN).append("   ").append("▼ 卖", RED)
        if w >= 59:
            legend.append(f"   {p.cursor - xs[0] + 1} 根", MUTED)
        lines = [txt()] * gap + context + [pair(title, legend, w)]
        self.chart_area(lines, xs, price_h, prices=True)
        cross_day = self.frames[xs[0]].time.date() != f.time.date()
        lines += [self.scale(xs, cross_day), rule(w)]
        lines += [pair(txt(("累计盈亏", BOLD), ("  " + self.cash + "   ", MUTED),
                           (money(f.pnl), "bold " + sign(f.pnl))),
                       txt((self.pnl_basis(), MUTED)), w)]
        self.chart_area(lines, xs, pnl_h)
        lines += [rule(w), pair(txt(("最近成交", BOLD), (f"   累计 {f.count} 笔", MUTED)),
                                txt(("选择一行查看原因  ↵", MUTED)), w)]
        lines.append(self.fill_row())
        remaining = fills
        for i in reversed(p.tape.events[:p.event_count]):
            for fill in self.frames[i].fills:
                if not remaining:
                    return lines
                self.trade_link(lines, i)
                lines.append(self.fill_row(i, fill, highlight=i == p.cursor))
                remaining -= 1
        if not f.count:
            hints = self.no_fills_hint()
            lines.append(hints if isinstance(hints, Text) else txt((hints, MUTED)))
        return lines

    def trade_link(self, lines, index):
        def open_trade(_):
            self.p.seek(index)
            self.p.show(2)
        y = 2 + len(lines)
        self.hits.append((self.left, self.left + self.w, y, y + 1, open_trade))

    def fill_row(self, index=None, fill=None, highlight=False):
        w = self.w
        body = MUTED if fill is None else BASE
        when = f"时间（{self.zone}）" if fill is None else self.p.tape.bars[index].time.strftime(
            "%Y-%m-%d" if self.period == "1d" else "%m-%d %H:%M")
        side = "方向" if fill is None else "买入" if fill.side > 0 else "卖出"
        shares = "数量（股）" if fill is None else f"{fill.shares:,}"
        px = "成交价" if fill is None else f"{fill.price:,.4f}"
        fee = f"费用（{self.cash}）" if fill is None else f"{fill.fee:,.2f}"
        row = fit(txt((when, body)), 15)
        row.append(side, body if fill is None else GREEN if fill.side > 0 else RED)
        row = pair(row, txt((shares, body)), w - 25)
        row = pair(row, txt((px, body)), w - 12)
        row = pair(row, txt((fee, body)), w)
        if highlight:
            row.stylize_before("on " + TAG)
        return row

    def detail(self):
        p, w = self.p, self.w
        focused = p.focus_index == p.cursor
        if not p.event_count and not focused:
            return [txt(), txt(("尚无成交或拒单", BOLD)), txt("按 ] 或点击时间线，定位后续事件。")]
        index = p.cursor if focused else p.tape.events[p.event_count - 1]
        frame = self.frames[index]
        bar = p.tape.bars[index]
        plan = p.tape.spec
        heading = ("成交明细" if frame.fills else "公司行动" if frame.actions else
                   "拒单明细" if frame.messages else "当日无成交")
        day = "当前交易日" if p.cursor == index else f"{p.cursor - index} 根前"
        lines = [txt(), pair(txt((heading, BOLD), ("   " + day, MUTED)),
                             txt((f"{bar.time:%Y-%m-%d %H:%M} {self.zone}", WHITE)), w),
                 txt((f"策略  {plan.name}", WHITE)),
                 txt((f"开盘价 {self.ccy}{price(bar.open, self.units)}   目标仓位 {frame.target:.0%}   "
                      f"收盘持有 {frame.shares:,} 股", WHITE))]
        lines.extend(txt((evidence, BASE)) for evidence in signal_details(p.tape, index))
        if frame.fills:
            lines.extend(self.event_text(m) for m in frame.messages if m.startswith("公司行动"))
            lines += [rule(w), self.fill_row(), *(self.fill_row(index, f, True) for f in frame.fills)]
        else:
            lines += [self.event_text(message) for message in frame.messages]
        lines += [txt(), rule(w), txt(("历史事件    [ 上一笔    ] 下一笔", BOLD))]
        for prev_index in reversed(p.tape.events[:p.event_count]):
            if prev_index >= index:
                continue
            if len(lines) >= self.rows:
                break
            previous = self.frames[prev_index]
            self.trade_link(lines, prev_index)
            lines.append(txt((f"{previous.time:%Y-%m-%d}    ", MUTED),
                             (" / ".join(previous.messages), BASE)))
        return lines

    def cost(self):
        p, w, f = self.p, self.w, self.f
        note = ("成交价含模拟滑点，费用包括佣金和卖出印花税。" if self.cn_stock
                else f"港美股 T+0 现金账户模拟（每笔 {GLOBAL_ORDER_SHARES} 股），零佣金。")
        lines = [txt(), pair(txt(("本次回测成本", BOLD)), txt(("按已记录成交统计", MUTED)), w),
                 rule(w), pair(txt(("累计成交", BASE)), txt((f"{f.count:,} 笔", WHITE)), w),
                 pair(txt(("累计费用", BASE)), txt((f"{self.ccy}{f.fees:,.2f}", WHITE)), w),
                 pair(txt(("净盈亏", BASE)), txt((money(f.pnl), sign(f.pnl))), w),
                 txt((note, MUTED)),
                 txt(), txt(("已扣费用后的累计盈亏", BOLD))]
        xs = indices(0, p.cursor, w - AXIS)
        self.chart_area(lines, xs, self.rows - len(lines) - 1)
        return lines + [self.scale(xs, True)]

    def checks(self):
        p, w = self.p, self.w
        lines = [txt(), pair(txt(("本次回测检查", BOLD)), txt(("已完成", GREEN)), w), rule(w)]
        for label, reason in p.tape.checks:
            lines += [pair(txt((label, WHITE)), txt(("通过", GREEN)), w),
                      txt((reason, MUTED)), txt()]
        if self.cn_stock:
            lines += [txt(("由 NautilusTrader 引擎按开盘滑点撮合、收盘按市价估值。", BASE)),
                      txt(("目标仓位按上根收盘信号计算，执行 T+1 与涨跌停限制。", MUTED))]
        else:
            lines += [txt(("由 NautilusTrader 现金账户按次根开盘撮合、收盘按市价估值。", BASE)),
                      txt((f"目标仓位按上根收盘信号计算，执行 T+0 固定 {GLOBAL_ORDER_SHARES} 股撮合。", MUTED))]
        return lines

    def stats(self):
        f, t, w = self.f, self.p.tape, self.w
        exposure = sum(frame.shares > 0 for frame in self.frames[:self.p.cursor + 1]) / (self.p.cursor + 1)
        stats = (("当前权益", f"{f.equity:,.2f}"), ("现金", f"{f.cash:,.2f}"),
                 ("累计盈亏", money(f.pnl)), ("累计收益率", f"{f.pnl / t.starting_cash:+.2%}"),
                 ("最大回撤率", f"{f.max_drawdown:.2f}%"), ("持仓占比", f"{exposure:.1%}"),
                 ("成交", f"{f.count:,} 笔"), ("拒单", f"{f.blocked:,} 笔"),
                 ("累计费用", f"{f.fees:,.2f}"))
        lines = [pair(txt(("截至当前交易日", BOLD)), txt((self.cash, MUTED)), w), rule(w)]
        lines += [pair(txt((label, MUTED)), txt((value, WHITE)), w) for label, value in stats]
        if f.benchmark_equity is not None:
            base = f.benchmark_equity / t.starting_cash - 1
            excess = (f.equity - f.benchmark_equity) / t.starting_cash
            lines += [pair(txt(("买入持有", MUTED)), txt(f"{base:+.2%}"), w),
                      pair(txt(("超额收益", MUTED)), txt(f"{excess:+.2%}"), w)]
        if self.p.cursor == len(t.frames) - 1 and t.analysis:
            from ..strategy.diagnostics import describe
            lines += [txt((s, BASE)) for s in describe(t.analysis).splitlines()]
        return lines + [txt(("按 End 查看完整回测。", MUTED))]

    def help_page(self):
        lines = [txt(), txt(("键盘与鼠标", BOLD)), rule(self.w)]
        for key, action in [
            ("1 至 6", "回放、成交、成本、检查、指标、统计"),
            (f"{self.cap('m')} / Tab", "指标页打开目录 / 切换分组"),
            (f"{self.cap('g')} / {self.cap('t')}",
             "跳到日期 / 返回工作台改周期" if self.back_label == "工作台" else "跳到日期"),
            (self.cap("space"), "播放 / 暂停，结束后从头重播"),
            ("←  →", "前后移动一根 K 线"),
            ("[  ]", f"跳到上一次 / 下一次{self.event_label}"),
            ("Home  End", "前往开头 / 结尾"),
            ("PgUp  PgDn", "前后移动 60 根 K 线"),
            ("-  +", "改变回放速度"),
            (self.cap("z"), "切换图表跨度，1 / 2 / 4 倍"),
            ("Enter", "拆解最近一次交易"),
            (self.cap("c"), "查看本次回测成本"),
            (f"{self.cap('b')} / {self.cap('e')}",
             "回工作台 / 修改本次策略参数" if self.back_label == "工作台" else "返回策略助手"),
            (self.cap("q"), "退出"),
        ]:
            lines.append(txt((key.ljust(15), WHITE), (action, BASE)))
        lines += [txt(), txt(("可点顶部页签、曲线、成交行或底部进度条。", MUTED))]
        return lines
