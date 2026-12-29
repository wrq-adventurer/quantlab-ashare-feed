"""Two saved strategy tapes with one playback clock and one trading-day cursor."""
from bisect import bisect_left, bisect_right
from dataclasses import replace

from rich.text import Text
from textual import events
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from .. import APP_NAME
from .assistant_replay import AssistantReplay, different_fill_indices, signal_evidence
from .charts import AXIS, BASE, BOLD, GOLD, GREEN, LINE, MUTED, PANEL, RED, WHITE
from .charts import chart, fit, indices, pair, sign, txt
from .screen import Screen, keycap, money, rule
from ..core.shortcuts import event_key


def trade_summary(frame):
    if not frame.fills:
        return txt(("无成交", MUTED))
    fill = frame.fills[0]
    side, color = ("买入", GREEN) if fill.side > 0 else ("卖出", RED)
    return txt((f"{side} {fill.shares:,} 股", color))


class DifferenceList(ModalScreen):
    """Browse all differing trading days without crowding the playback track."""

    CSS = """
    DifferenceList { align: center middle; background: #07090b 80%; }
    DifferenceList #days-panel {
        width: 66; max-width: 96%; height: 78%; max-height: 30;
        border: solid #42505e; background: #10151b; padding: 0 1;
    }
    DifferenceList Static { height: 1; padding: 0 1; color: #9eabb8; }
    DifferenceList #days-title { height: 3; padding: 1; color: #eef2f5; text-style: bold; }
    DifferenceList #days-list { height: 1fr; padding: 0 1; background: #10151b; border: none; }
    DifferenceList #days-list > .option-list--option-highlighted { background: #263b48; }
    DifferenceList #days-hint { height: 2; padding-top: 1; }
    """

    def __init__(self, tapes, days, cursor):
        super().__init__()
        self.tapes = tapes
        self.days = days
        self.cursor = cursor

    @staticmethod
    def columns(date, a, b):
        return txt(fit(date, 16), fit(a, 20), b)

    def compose(self):
        with Vertical(id="days-panel"):
            yield Static(f"成交差异  ·  {len(self.days)} 个交易日", id="days-title")
            yield Static(self.columns(txt("交易日"), txt("A 成交"), txt("B 成交")))
            yield OptionList(id="days-list")
            yield Static("↑ ↓ 选择     Enter 跳转     Esc 返回", id="days-hint")

    def on_mount(self):
        listing = self.query_one(OptionList)
        options = []
        for day in self.days:
            a, b = (tape.frames[day] for tape in self.tapes)
            date = txt((f"{a.time:%Y-%m-%d}", WHITE))
            options.append(Option(self.columns(date, trade_summary(a), trade_summary(b))))
        listing.set_options(options)
        listing.highlighted = min(bisect_left(self.days, self.cursor), len(self.days) - 1)
        listing.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected):
        event.stop()
        self.dismiss(self.days[event.option_index])

    def on_key(self, event: events.Key):
        if event.key == "escape":
            event.stop()
            event.prevent_default()
            self.dismiss()


class ParallelReplay(AssistantReplay):
    def __init__(self, tapes, difference, market_name, shortcuts, speed_index):
        self.tapes = tapes
        self.difference = difference
        left, right = tapes
        self.differences = tuple(different_fill_indices(left, right))
        timeline = replace(left, events=tuple(sorted(set(left.events) | set(right.events))))
        super().__init__(timeline, market_name, shortcuts, speed_index)
        self.player.seek(difference if difference is not None else 0)

    def redraw(self):
        self.view = ParallelView(self.player, self.tapes, self.differences,
                                 self.size.width, self.size.height, self.market_name, self.shortcuts)
        self.board.update(self.view.render())

    def _act(self, action):
        if action == "difference_list":
            self.player.playing = False
            self.redraw()
            self.app.push_screen(DifferenceList(self.tapes, self.differences, self.player.cursor),
                                 self.select_day)
        else:
            super()._act(action)

    def select_day(self, day):
        if day is not None:
            self.player.seek(day)
        self.reset_clock()


class ParallelView(Screen):
    def __init__(self, player, tapes, differences, width, height, market_name, shortcuts):
        super().__init__(player, width, height, market_name, shortcuts=shortcuts)
        self.tapes = tapes
        self.differences = differences
        self.anchor = differences[0] if differences else 0
        self.column_width = (width - 5) // 2

    def toggle(self):
        if not self.p.playing and self.p.cursor == self.p.last:
            self.p.seek(self.anchor)
            if self.p.cursor == self.p.last:
                return
        self.p.toggle()

    def jump_difference(self, direction):
        p, days = self.p, self.differences
        p.playing = False
        position = bisect_left(days, p.cursor) - 1 if direction < 0 else bisect_right(days, p.cursor)
        if 0 <= position < len(days):
            p.seek(days[position])

    def replay_key(self, event):
        if self.p.goto is not None:
            return super().replay_key(event)
        key = event_key(event)
        if self.shortcuts:
            key = self.shortcuts.resolve("replay", key)
        if key in ("escape", "b"):
            return "back"
        if key == "enter" and self.differences:
            return "difference_list"
        if key == "home":
            self.p.seek(self.anchor)
        elif key == "space":
            self.toggle()
        elif key in ("up", "down"):
            self.jump_difference(-1 if key == "up" else 1)
        elif key in ("g", "t"):
            self.goto()
        elif key in ("left", "right", "pageup", "pagedown", "end", "[", "]", "-", "+", "=", "q"):
            return super().replay_key(event)
        else:
            return None
        return "redraw"

    def replay_click(self, x, y):
        if y == 0 and x < self.back_width:
            return "back"
        return self.click(x, y) or "redraw"

    def header(self):
        left = txt((" ‹ 返回 ", BOLD))
        self.back_width = left.cell_len
        left.append(f"  {self.stock_name}  ·  A/B 同步回放", WHITE)
        state = "播放中" if self.p.playing else "结束" if self.p.cursor == self.p.last else "已暂停"
        right = txt((f"{self.f.time:%Y-%m-%d}   ", BOLD))
        if self.width >= 82:
            right.append(f"{self.p.speed} 日/秒   ", MUTED)
        right.append(f"{state}  ", GREEN if self.p.playing else BASE)
        if self.p.goto is None:
            start = self.width - right.cell_len
            self.hits.append((start, start + 10, 0, 1, lambda _: self.goto()))
            self.hits.append((self.width - 8, self.width, 0, 1, lambda _: self.toggle()))
        line = pair(left, right, self.width)
        line.stylize_before("on " + PANEL)
        return line

    def controls(self):
        p = self.p
        if p.goto is not None:
            return fit(txt(), self.width)
        toggle = "暂停" if p.playing else "重播" if p.cursor == p.last else "播放"
        items = [(self.cap("space"), toggle, self.toggle)]
        if self.differences:
            first, last = self.differences[0], self.differences[-1]
            items.extend([
                ("↑", "上一处", (lambda: self.jump_difference(-1)) if p.cursor > first else None),
                ("↓", "下一处", (lambda: self.jump_difference(1)) if p.cursor < last else None),
                ("Enter", "差异清单", lambda: "difference_list"),
            ])
        line = txt("  ")
        for key, label, action in items:
            item = keycap(key, label) if action else txt((f" {key}  {label}", MUTED))
            start = line.cell_len
            if start + item.cell_len > self.width:
                break
            line.append(item)
            if action:
                self.hits.append((start, line.cell_len, self.height - 1, self.height, lambda _, fn=action: fn()))
            line.append("   ")
        line = fit(line, self.width)
        line.stylize_before("on " + PANEL)
        return line

    def timeline(self):
        p, days = self.p, self.differences
        if p.goto is not None:
            return super().timeline()
        before, after = bisect_left(days, p.cursor), bisect_right(days, p.cursor)
        label = f"共 {len(days)} 处差异" if days else "成交一致"
        if before != after:
            label = f"差异 {after}/{len(days)}"
        line = fit(txt(("  " + label, WHITE)), 18)

        # Leave a cell between consecutive sessions, even on narrow terminals.
        span = self.width - line.cell_len - len("MM-DD    MM-DD  ")
        distance = min(p.last, (span - 1) // 2)
        first = max(0, min(p.cursor - distance // 2, p.last - distance))
        last = first + distance
        line.append(f"{self.frames[first].time:%m-%d}  ", MUTED)
        x0 = line.cell_len
        self.hits.append((x0, x0 + span, self.height - 2, self.height - 1,
                          lambda x: p.seek(first + round(x * distance / (span - 1)))))

        neighbors = (days[i] for i in (before - 1, after) if 0 <= i < len(days))
        ticks = {day for day in neighbors if first <= day <= last}
        for day in sorted(ticks | {p.cursor}):
            column = round((day - first) * (span - 1) / distance) if distance else 0
            line.append("─" * (x0 + column - line.cell_len), LINE)
            line.append("●" if day == p.cursor else "│", WHITE if day == p.cursor else GOLD)
        line.append("─" * (x0 + span - line.cell_len), LINE)
        line.append(f"  {self.frames[last].time:%m-%d}  ", MUTED)
        return line

    @staticmethod
    def plot_data(tape, xs):
        overlays = tape.averages(xs, scale=100)
        closes = [tape.frames[i].close for i in xs]
        last_column = {i: x for x, i in enumerate(xs)}
        marks = {x: tape.frames[i].fills[-1].side for i, x in last_column.items()
                 if tape.frames[i].fills}
        return closes, overlays, marks

    def signal_rows(self, plan, previous, overlays):
        if not previous:
            return [txt(("首日未提供前一日信号", MUTED))] + [txt() for _ in range(4)]
        rows = [txt((f"{previous.time:%Y-%m-%d} 收盘信号", BOLD))]
        buy, sell = plan.buy, plan.sell
        same_lines = (len(overlays) == 2 and buy.indicator == sell.indicator
                      and buy.params == sell.params and buy.line == sell.line and buy.target == sell.target)
        if same_lines:
            # Both rules read the same pair of averages. Display the values just once.
            values = txt()
            for (name, _), value in zip(overlays, previous.signal[0][:2], strict=True):
                if values:
                    values.append("  ")
                values.append(f"{name} ", MUTED)
                values.append("–" if value is None else f"{value:,.4f}", WHITE)
            rows.append(values)
        for label, condition, reading in zip(("买入", "卖出"), (buy, sell), previous.signal, strict=True):
            condition_text = txt(f"{label}  {condition.describe()}")
            if same_lines:
                status = "满足" if reading[2] else "未满足"
                if None in reading[:2]:
                    status = "预热中"
                badge = txt((status, GREEN if reading[2] else MUTED))
                rows.append(pair(condition_text, badge, min(38, self.column_width)))
            else:
                rows.extend((condition_text, txt((signal_evidence(reading), GREEN if reading[2] else MUTED))))
        if same_lines:
            rows.append(txt())
        return rows

    def panel(self, label, tape, xs, plot, bounds):
        index = self.p.cursor
        frame = tape.frames[index]
        closes, overlays, marks = plot
        averages = [values for _, values in overlays] + [None] * (2 - len(overlays))
        legend = txt(("收盘价", WHITE))
        for (name, _), color in zip(overlays, (MUTED, GOLD)):
            legend.append(f"   {name}", color)
        lines = [txt((f"{label}   {tape.plan.name}", BOLD)), legend]
        lines.extend(chart(closes, self.rows - 13, secondary=averages[0], third=averages[1],
                           marks=marks, prices=True, scale_by=100, value_range=bounds))
        start, end = tape.frames[xs[0]].time, frame.time
        fmt = "%Y-%m-%d" if len(xs) >= 24 else "%m-%d"
        left = txt((start.strftime(fmt), MUTED)) if start != end else txt()
        lines.extend((pair(left, txt((end.strftime(fmt), MUTED)), len(xs)), rule(self.column_width)))

        previous = tape.frames[index - 1] if index else None
        lines.extend(self.signal_rows(tape.plan, tape.previous_close(index), overlays))
        opening = txt((f"{frame.time:%m-%d} 开盘   ", WHITE))
        opening.append(trade_summary(frame))
        lines.append(opening)
        if frame.fills:
            fill = frame.fills[0]
            lines.append(txt((f"¥{fill.price:,.4f}  ·  费用 ¥{fill.fee:,.2f}", BASE)))
        elif frame.messages:
            lines.append(txt((frame.messages[-1], GOLD)))
        elif previous and not previous.shares and not frame.target and previous.signal[1][2]:
            lines.append(txt(("此前空仓，无股可卖", MUTED)))
        elif previous and previous.shares and previous.target == frame.target and previous.signal[0][2]:
            lines.append(txt(("已有持仓，目标仓位未变", MUTED)))
        else:
            lines.append(txt())
        lines.append(txt((f"目标 {frame.target:.0%}   持有 {frame.shares:,} 股", WHITE)))
        lines.append(txt(("累计盈亏  ", MUTED), (money(frame.pnl), sign(frame.pnl))))
        return lines

    def render(self):
        self.hits.clear()
        if self.width < 68 or self.height < 23:
            self.p.playing = False
            return Text("\n").join(fit(line, self.width) for line in (
                txt((f" {APP_NAME} · A/B 同步回放", BOLD)),
                txt(" 请扩大终端至 68 × 23 以上"), txt(" Esc 返回"),
            )[:self.height])
        columns = self.column_width - AXIS
        xs = indices(max(0, self.p.cursor - columns + 1), self.p.cursor, columns)
        plots = [self.plot_data(tape, xs) for tape in self.tapes]
        series = [closes for closes, _, _ in plots]
        series.extend(values for _, overlays, _ in plots for _, values in overlays)
        plotted_values = [value for line in series for value in line if value is not None]
        bounds = min(plotted_values), max(plotted_values)
        a, b = (self.panel(label, tape, xs, plot, bounds)
                for label, tape, plot in zip(("A", "B"), self.tapes, plots, strict=True))
        lines = [self.header(), rule(self.width)]
        for left, right in zip(a, b, strict=True):
            row = txt(" ", fit(left, self.column_width), (" │ ", LINE), fit(right, self.column_width))
            lines.append(fit(row, self.width))
        return Text("\n").join((*lines, rule(self.width), self.timeline(), self.controls()))
