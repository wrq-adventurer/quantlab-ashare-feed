"""Textual workbench presentation. Click regions share keyboard commands."""
from rich.text import Text

from .. import APP_NAME
from . import market_pages
from ..market.adjust import DESCRIPTIONS as ADJ_DESCRIPTIONS
from ..market.bulk import provider_name
from .charts import (
    BUTTON, GREEN, samples, ACTIVE, AXIS, BASE, BOLD, GOLD, LINE, MUTED, PANEL, TAG, WHITE, chart, fit,
    pair, sign, txt,
)
from ..strategy.rules import Plan
from ..strategy.diagnostics import spark
from .desk import AGENT, COMPARE, DATA, HISTORY, HOME, NAV, SETTINGS
from ..market.global_market import is_hk, to_yf_symbol
from .player import SPEEDS
from ..market.series import limits, native
from ..market.stocks import is_stock
from .screen import keycap, money, rule
from ..core.shortcuts import DEFAULTS
from ..strategy.tape import GLOBAL_ORDER_SHARES
from ..strategy.results import Result, TEMPLATES


def highlight(line, width):
    row = fit(line, width)
    row.stylize_before("on " + TAG)
    return row


class Dashboard:
    def __init__(self, desk, width, height):
        self.d, self.store = desk, desk.store
        self.width, self.height = width, height
        self.side = min(24, max(16, width // 5))
        self.pad = 3 if width >= 104 else 2
        self.x = self.side + self.pad + 1
        self.w, self.h = width - self.x - self.pad, height - 5
        self.hits = []
        self.lines = []

    @property
    def feed(self):
        return self.store.name(self.store.market)

    @property
    def symbol(self):
        if self.store.global_equity:
            return to_yf_symbol(self.store.market)
        return self.store.market[2:]

    @property
    def cash(self):
        return self.store.currency

    @property
    def interval(self):
        return self.store.span.period

    @property
    def dataset(self):
        return f"{self.symbol}  {self.store.span.label(self.store.market, self.store.root)}"

    @property
    def execution(self):
        if self.store.global_equity:
            return f"只做多  ·  T+0  ·  模拟每笔 {GLOBAL_ORDER_SHARES} 股  ·  前复权  ·  零费用"
        return f"只做多  ·  T+1  ·  {self.store.adjust_label}  ·  含税费与滑点"

    def click(self, x, y):
        for left, top, end, key, value in reversed(self.hits):
            if y == top and left <= x < end:
                return key, value
        return None

    def add(self, line=None, action=None, selected=False):
        if action:
            self.hits.append((self.x, len(self.lines) + 2, self.x + self.w, *action))
        line = line or txt()
        self.lines.append(highlight(line, self.w) if selected else fit(line, self.w))

    def title(self, title, note=""):
        if self.h >= 23:
            self.add()
        self.add(pair(txt((title, BOLD)), txt((note, MUTED)), self.w))
        self.add()

    def heading(self, title, note=""):
        self.add(pair(txt((title, BOLD)), txt((note, MUTED)), self.w))
        self.add(rule(self.w))

    def cap(self, key):
        group = "data" if self.d.bulk and f"data.{key}" in DEFAULTS else "desk"
        return self.d.shortcuts.label(group, key)

    def assistant_cap(self, key):
        return self.d.shortcuts.label("assistant", key)

    def actions(self, *buttons):
        line = txt()
        for i, (label, key) in enumerate(buttons):
            command = "r" if key == "demo" else key
            if label.startswith(command.upper() + " ") and len(command) == 1:
                label = self.cap(command) + label[1:]
            if i:
                line.append("  ")
            left = self.x + line.cell_len
            line.append(" " + label + " ", ACTIVE if not i else BUTTON)
            self.hits.append((left, len(self.lines) + 2, self.x + line.cell_len, key, None))
        self.add(line)

    def sidebar(self):
        rows = [txt() for _ in range(self.h)]
        w = self.side - 2
        top = 1 if self.h >= 23 else 0
        step = 2 if self.h >= 25 else 1
        rows[top] = txt(("  WORKSPACE", MUTED))
        slots = [top + 2 + step * i for i in range(5)]
        block = slots[-1] + 2
        rows[block] = txt(" ", rule(w))
        rows[block + 1] = txt(("  AGENT", MUTED))
        slots.extend((block + 2, self.h - 2))
        if self.h >= 26:
            rows[-5] = txt(" ", rule(w))
            rows[-4] = txt(("  " + self.feed, MUTED))
        for i, y in enumerate(slots):
            active = self.d.tab == i
            label = NAV[i]
            entry = txt((" › " if active else "   ", WHITE),
                        (label, BOLD if active else BASE))
            entry = pair(entry, txt((str(i+1) + " ", WHITE if active else MUTED)), w)
            rows[y] = txt(" ", highlight(entry, w) if active else entry)
            self.hits.append((0, y + 2, self.side, "go", i))
        return rows

    def footer(self):
        d = self.d
        keys = [("N", "新建", "n"), ("R", "运行", "r"), ("Enter", "打开", "enter"),
                ("Tab", "切页", "tab"), ("?", "帮助", "?"), ("Q", "退出", "q")]
        keys.insert(1, ("T", "周期", "t"))
        if d.bulk and d.busy:
            keys = [("Esc", "停止", "escape")]
        elif d.bulk and d.bulk_path is not None:
            keys = [("Enter", "导入", "enter"), ("Ctrl+U", "清空", "ctrl+u"), ("Esc", "返回", "escape")]
        elif d.bulk:
            keys = [("H", "同花顺", "h"), ("D", "通达信", "d"), ("I", "导入", "i"), ("E", "导出", "e"),
                    ("S", "股票池", "s"), ("Esc", "返回", "escape"), ("Q", "退出", "q")]
            if self.store.pack:
                keys.insert(0, ("G", "每日更新", "g"))
        elif d.busy:
            keys = []
        elif d.picker:
            keys = [("Enter", "选用", "enter"), ("Space", "自选", "space"), ("Tab", "分类", "tab"),
                    ("Ctrl+U", "清空", "ctrl+u"), ("Esc", "返回", "escape"), ("Ctrl+R", "更新名录", "ctrl+r")]
        elif d.timeline:
            keys = [("Enter", "应用", "enter"), ("R", "应用并运行", "r"),
                    ("X", "全时段", "x"), ("Esc", "取消", "escape")]
        elif d.help:
            keys = [("Esc", "返回", "escape")]
        elif d.path is not None:
            keys = [("Enter", "读取配置", "enter"), ("Esc", "取消", "escape")]
        elif d.form:
            keys = [("Enter", "保存并运行", "run"), ("Ctrl+S", "仅保存", "save"),
                    ("Esc", "取消", "escape")]
        elif d.tab == AGENT:
            keys = [("A", "策略助手", "a"), ("S", "选股", "s"), ("I", "导入 EMA", "i"),
                    ("Esc", "首页", "escape"), keys[-1]]
        elif d.tab == COMPARE:
            keys = [("← →", "选择列", "right"), ("↑ ↓", "更换实验", "down"),
                    ("Enter", "打开", "enter"), ("Esc", "首页", "escape"), keys[-1]]
            if d.difference_pair:
                keys.insert(0, ("X", "首笔差异", "plan_diff"))
        elif d.tab == HISTORY and d.difference_pair:
            keys = [("X", "首笔差异", "plan_diff"), ("↑ ↓", "选择战绩", "down"),
                    ("Enter", "打开回放", "enter"), ("Esc", "首页", "escape"), keys[-1]]
        elif d.tab == DATA:
            keys = [("G", "港美股", "g"), ("M", "财务·MCP", "m"), ("S", "股票池", "s"),
                    ("U", "全市场", "u"), ("T", "周期", "t"), ("R", "运行", "r"),
                    ("Esc", "首页", "escape"), keys[-1]]
        elif d.tab != HOME:
            keys.insert(0, ("Esc", "首页", "escape"))
            if d.tab == SETTINGS:
                keys = [("J", "快捷键", "shortcuts"), ("↑ ↓", "选择", "down"),
                        ("← →", "调整", "right"), keys[0], keys[-1]]
        line = txt(" ")
        for key, name, command in keys:
            if len(command) == 1 and key == command.upper():
                key = self.cap(command)
            item = keycap(key, name)
            if line.cell_len + item.cell_len > self.width:
                break
            start = line.cell_len
            line.append(item)
            self.hits.append((start, self.height - 1, line.cell_len, command, None))
            line.append("  ")
        result = fit(line, self.width)
        result.stylize_before("on " + PANEL)
        return result

    def render(self):
        d = self.d
        self.lines.clear()
        self.hits.clear()
        if self.width < 68 or self.height < 23:
            msg = [txt((f" {APP_NAME}", BOLD)), txt(" 请扩大终端至 68 × 23 以上"),
                   txt(f" 当前 {self.width} × {self.height}")]
            return Text("\n").join(fit(row, self.width) for row in msg[:self.height])
        side = self.sidebar()
        head = txt((f"  ▂▄▆  {APP_NAME}", BOLD))
        if self.width >= 84:
            head.append("    /    " + ("数据中心" if d.bulk else "股票池" if d.picker else NAV[d.tab]), MUTED)
        head = pair(head, txt(("● 本地   ", BASE), (" SIM ", ACTIVE),
                             ("  " + self.feed + "  " + self.interval + "  ", MUTED)), self.width)
        head.stylize_before("on " + PANEL)
        self.hits.append((0, 0, self.side, "go", HOME))
        if d.bulk:
            market_pages.bulk_page(self)
        elif d.busy:
            self.add()
            self.title(d.busy, "SIM")
            self.add(txt(("正在获取和校验行情数据…" if d.picker else "正在准备完整的回放记录…", BASE)))
        elif d.picker:
            market_pages.picker(self)
        elif d.timeline:
            self.timeline()
        elif d.help:
            self.help_page()
        elif d.form:
            self.edit()
        elif d.path is not None:
            self.import_file()
        else:
            (self.home, self.strategies, lambda: market_pages.data(self), self.compare,
             self.history, self.agent, self.settings)[d.tab]()
        result = [head, rule(self.width)]
        for i in range(self.h):
            content = self.lines[i] if i < len(self.lines) else txt()
            row = txt(fit(side[i], self.side), ("│", LINE), " " * self.pad, content)
            result.append(fit(row, self.width))
        hint = d.message or self.hint()
        status = txt(("  " + hint, GOLD if d.error else MUTED))
        result += [rule(self.width), fit(status, self.width), self.footer()]
        return Text("\n").join(result)

    def hint(self):
        d = self.d
        if d.bulk:
            if d.busy:
                return "校验完成后自动启用，原有个人记录保留"
            if d.bulk_path is not None:
                return "粘贴 .qlpack 或 hsjday.zip 完整路径，按 Enter 导入"
            return f"{self.cap('h')} 同花顺同步    {self.cap('a')} 策略助手    {self.cap('s')} 股票池    Esc 返回"
        if d.busy:
            return "正在连接公开数据源，原有行情会保留" if d.picker else "NautilusTrader   /   本地计算中"
        if d.picker:
            return "↑ ↓ 选择   PgUp PgDn 翻页   Ctrl+G 全市场   Ctrl+R 更新名录"
        if d.timeline:
            return "↑ ↓ 换字段   ← → 调整   日期输入 8 位数字   X 全时段"
        if d.form:
            return "↑ ↓ 选择字段    ← → 调周期    直接输入替换    名称可留空"
        if d.path is not None:
            return "粘贴本机 JSON 文件路径，按 Enter 预览。Ctrl+U 清空"
        if d.help:
            return "按 Esc 返回工作区"
        cap = self.cap
        return (f"{cap('u')} 全市场    {cap('s')} A股池    {cap('g')} 港美股    {cap('m')} 财务·MCP    {cap('k')} 指标",
                f"↑ ↓ 选择策略    {cap('r')} 回测    {cap('a')} 35指标搭建    {cap('e')} 调参    {cap('n')} 新建EMA",
                f"{cap('g')} 港美股(yfinance)    {cap('m')} 同花顺财务·板块·MCP    {cap('s')} A股池    {cap('k')} 指标",
                "← → 选 A 或 B    ↑ ↓ 更换实验    Enter 打开所选列",
                f"↑ ↓ 选择记录    Enter 回放    {cap('e')} 派生新配置    {cap('r')} 重新运行",
                f"Enter 打开策略助手    {cap('s')} 选股    {cap('t')} 调整回测日期",
                "J 管理快捷键    ← → 调整回放")[d.tab]

    def strategy_head(self):
        line = txt(("  策略名称", MUTED))
        line = fit(line, self.name_width())
        line.append("参数", MUTED)
        if self.w >= 64:
            line = fit(line, self.name_width() + 15)
            line.append("行情", MUTED)
        self.add(pair(line, txt(("撮合引擎 ", MUTED)), self.w))

    def name_width(self):
        return min(31, max(18, self.w // 3))

    def strategy_row(self, i, spec):
        selected = i == self.d.cursor
        if isinstance(spec, Plan):
            line = txt(("› " if selected else "  ", WHITE), (spec.name, BOLD if selected else BASE))
            line.truncate(self.name_width() - 1, overflow="ellipsis")
            line = fit(line, self.name_width())
            line.append(f"35指标·{spec.group}", BASE)
            if self.w >= 64:
                line = fit(line, self.name_width() + 15)
                line.append(f"{self.symbol}  1d", MUTED)
            self.add(pair(line, txt(("Nautilus ", GREEN)), self.w), ("row", i), selected)
            return
        line = txt(("› " if selected else "  ", WHITE), (spec.name, BOLD if selected else BASE))
        line.truncate(self.name_width() - 1, overflow="ellipsis")
        line = fit(line, self.name_width())
        line.append(spec.label, BASE)
        if self.w >= 64:
            line = fit(line, self.name_width() + 15)
            line.append(f"{self.symbol}  {self.interval}", MUTED)
        self.add(pair(line, txt(("Nautilus ", GREEN)), self.w), ("row", i), selected)

    def result_row(self, i, result, history=False):
        selected = i == self.d.cursor
        line = txt(("› " if selected else "  ", WHITE))
        if history and self.w >= 72:
            line.append(result.created[5:16] + "   ", MUTED)
        line.append((result.span.period + "  " if history else "") + result.spec.name, BOLD if selected else BASE)
        label = 19 + (14 if history and self.w >= 72 else 0)
        line.truncate(label - 1, overflow="ellipsis")
        line = fit(line, label)
        if self.w - label >= 44 and not result.is_plan:
            line.append(result.spec.label.ljust(14), MUTED)
        bars = min(32, self.w - line.cell_len - 14)
        line.append(spark(result.curve, bars), BASE)
        self.add(pair(line, txt((money(result.pnl) + " ", sign(result.pnl))), self.w),
                 ("row", i), selected)

    def home(self):
        s = self.store
        self.title("策略工作台", f"{len(s.specs)} 个策略   /   {len(s.runs)} 次实验")
        action = "R  运行示例" if self.d.spec == TEMPLATES[0] else "R  运行所选"
        if self.w >= 72:
            self.actions(("N  新建策略", "n"), ("I  导入配置", "i"), (action, "r"), ("S  股票池", "s"), ("U  全市场", "u"))
        elif self.w >= 57:
            self.actions(("N  新建策略", "n"), ("I  导入配置", "i"), (action, "r"), ("S  股票池", "s"))
        else:
            self.actions(("N 新建", "n"), ("I 导入", "i"), ("R 运行", "r"), ("S 股票池", "s"))
        if self.h >= 26:
            self.add()
        indicator = txt((f"{self.cap('k')} 指标", WHITE))
        self.add(pair(txt((f"{self.cap('t')} 时间线   ", WHITE), (s.span.label(s.market, s.root), MUTED)),
                      indicator, self.w))
        line_y = len(self.lines) + 1
        split = self.x + self.w - indicator.cell_len
        self.hits.extend([(self.x, line_y, split, "t", None),
                          (split, line_y, self.x + self.w, "k", None)])
        self.heading("最近策略", f"{self.symbol}   ·   {self.interval}" if self.w < 64 else
                     f"Enter 编辑    {self.cap('r')} 运行所选")
        self.strategy_head()
        for i, spec in enumerate(self.d.recent):
            self.strategy_row(i, spec)
        self.add()
        rows = (s.runs or s.examples)[:3]
        caption = "最近实验" if s.runs else "内置示例"
        self.heading(caption, "累计盈亏  /  " + self.cash)
        if not rows:
            self.add(txt((f"当前时间范围还没有实验。按 {self.cap('r')} 开始。", MUTED)))
            return
        for i, result in enumerate(rows):
            self.result_row(i + 3, result)
        available = self.h - len(self.lines)
        if available >= 6:
            focus = self.d.selection
            sample = focus if isinstance(focus, Result) else next(
                (r for r in s.results if r.spec == focus), None)
            self.add()
            if sample:
                self.curve(sample, available - 1)
            else:
                self.add(txt((focus.label, BOLD), ("   尚未运行", MUTED)))
                self.add()
                self.actions(("R  运行这组参数", "r"))
        elif available:
            self.add(txt((self.execution, MUTED)))

    def curve(self, result, height):
        note = f"{result.fills:,} 笔   最大回撤 {result.drawdown:,}"
        if result.benchmark_pct is not None:
            note = f"持有 {result.benchmark_pct:+.2f}%   超额 {result.excess_pct:+.2f} 个百分点   " + note
        self.add(pair(txt((result.spec.label, BOLD), ("  /  " + self.cash, MUTED)),
                      txt((note, MUTED)), self.w))
        for line in chart(samples(result.curve, self.w - AXIS), height - 1):
            self.add(line)

    def strategies(self):
        d = self.d
        self.title("我的策略", f"{d.cursor + 1} / {len(d.items)}")
        self.actions(("R  开始回测", "r"), ("A  35指标搭建", "a"), ("E  调整参数", "e"), ("N  新建双均线", "n"))
        self.add()
        self.strategy_head()
        self.add(rule(self.w))
        limit = max(3, self.h - len(self.lines) - 8)
        offset = max(0, d.cursor - limit + 1)
        for i in range(offset, min(offset + limit, len(d.items))):
            self.strategy_row(i, d.items[i])
        self.add()
        selected = d.selection
        if isinstance(selected, Plan):
            study = selected.study
            self.heading(selected.name, f"35指标 · {selected.group}")
            self.add(txt((f"指标说明：{study.hint}", BASE)))
            self.add(txt((selected.description, WHITE)))
            self.add()
            self.add(txt((f"{self.symbol}  1d  {self.store.span.label(self.store.market, self.store.root)}", MUTED)))
            self.add(txt((f"NautilusTrader  ·  目标仓位 {selected.exposure}%  ·  含佣金印花税与滑点", MUTED)))
        else:
            spec = d.spec
            self.heading(spec.label, "内置模板" if spec in TEMPLATES else "本地配置")
            self.add(txt((f"快线 {spec.fast} 根   /   慢线 {spec.slow} 根", WHITE)))
            self.add(txt("快线高于慢线时做多，低于时按 T+0 平仓。" if self.store.global_equity
                         else "快线高于慢线时做多，低于时按 T+1 平仓，相等时维持目标。"))
            self.add()
            self.add(txt((self.dataset, MUTED)))
            self.add(txt((self.execution, MUTED)))

    def history(self):
        d = self.d
        self.title("战绩记录", f"{self.feed}  /  {len(self.store.history)} 次")
        if not self.store.history:
            self.add(txt(("当前行情还没有个人回测记录。", WHITE)))
            self.add()
            self.add(txt("完成第一次回测后，可以在这里重新打开。"))
            self.add()
            self.actions(("R  运行示例", "demo"), ("N  新建策略", "n"))
            return
        self.heading("实验记录", "盈亏  /  " + self.cash)
        limit = min(self.h // 2, len(d.items))
        start = max(0, d.cursor - limit + 1)
        for i in range(start, min(start + limit, len(d.items))):
            self.result_row(i, d.items[i], True)
        self.add()
        selected = d.selection
        period = f"{selected.span.period}  {selected.coverage[0]} → {selected.coverage[1]}"
        self.add(txt((period, WHITE)))
        self.curve(d.selection, self.h - len(self.lines))

    def compare(self):
        d = self.d
        if len(self.store.results) < 2:
            self.title("策略对比", self.interval)
            self.add(txt("相同标的、周期和日期需要至少两次实验。"))
            self.add(txt((self.dataset, MUTED)))
            self.add()
            self.actions(("E  修改参数", "e"), ("R  运行", "r"))
            return
        rows = [self.store.results[i] for i in d.compare]
        self.title("策略对比", self.dataset)
        cell = (self.w - 12) // 2

        def metric(name, values, colors=(BASE, BASE)):
            line = fit(txt((name, MUTED)), 12)
            for value, color in zip(values, colors):
                value = txt((value, color))
                value.truncate(cell - 1, overflow="ellipsis")
                line.append(pair(txt(), value, cell))
            self.add(line)

        head = fit(txt(("实验", MUTED)), 12)
        for i, r in enumerate(rows):
            start = self.x + head.cell_len
            name = ("A" if not i else "B") + ("  本地" if r.key else "  示例")
            head.append(pair(txt(), txt((" " + name + " ", ACTIVE if i == d.lane else BUTTON)), cell))
            for y in range(len(self.lines) + 2, len(self.lines) + 11):
                self.hits.append((start, y, start + cell, "lane", i))
        self.add(head)
        metric("策略", [r.spec.name for r in rows], (WHITE, WHITE))
        metric("参数", [r.spec.label for r in rows])
        metric("运行时间", [r.created[5:16] or "内置" for r in rows])
        self.add(rule(self.w))
        metric("成交笔数", [f"{r.fills:,}" for r in rows])
        metric("最大回撤", [money(r.drawdown) for r in rows])
        metric("期末盈亏", [money(r.pnl) for r in rows], [sign(r.pnl) for r in rows])
        if all(r.benchmark_pct is not None for r in rows):
            metric("同标的买入持有", [f"{r.benchmark_pct:+.2f}%" for r in rows])
            metric("超额（百分点）", [f"{r.excess_pct:+.2f}" for r in rows])
        self.add()
        self.heading("累计盈亏  /  " + self.cash, "A 灰线   B 彩线")
        cols = self.w - AXIS
        for line in chart(samples(rows[1].curve, cols), self.h - len(self.lines) - 1,
                          secondary=samples(rows[0].curve, cols)):
            self.add(line)
        diff = rows[1].pnl - rows[0].pnl
        basis = "零佣金，现金账户" if self.store.global_equity else "含模拟费用与滑点"
        self.add(txt(("B − A    ", MUTED), (money(diff) + " " + self.cash, sign(diff)), ("    " + basis, MUTED)))

    def settings(self):
        self.title("设置", APP_NAME)
        source = provider_name(self.store.pack) if self.store.pack else "尚未导入整包"
        self.heading("数据源管理", "当前日线  /  " + source)
        self.actions(("H 同花顺 Financial API", "h"), ("U 数据中心", "u"))
        self.actions(("M 财务·板块·MCP", "m"), ("G 港美股(yfinance)", "g"), ("J 快捷键", "shortcuts"))
        if self.h >= 21:
            self.add()
        self.heading("回放与复权设置", "← → 调整  ·  自动保存")
        options = [("播放速度", f"{SPEEDS[self.store.speed]} 根 / 秒"),
                   ("开始位置", "第一根 K 线" if self.store.warmup else "第二次成交前"),
                   ("A股复权", self.store.adjust_label)]
        for i, (label, value) in enumerate(options):
            self.add(pair(txt(("  " + label, WHITE)), txt(("‹  " + value + "  › ", BASE)),
                          self.w), ("option", i), i == self.d.cursor)
        if self.h >= 21:
            self.add()
        self.add(txt((ADJ_DESCRIPTIONS[self.store.adjust] + "。", MUTED)))
        if self.h >= 20:
            self.add()
        self.heading("文件位置")
        self.add(txt((str(self.store.root), BASE)))
        self.add(txt(("strategies   策略参数", MUTED)))
        self.add(txt(("runs         实验摘要与逐根回放", MUTED)))

    def edit(self):
        form = self.d.form
        self.title("新建策略配置", "EMA  /  双均线")
        self.heading("策略参数", "↑ ↓ 选择   ← → 调整")
        for i, (label, value) in enumerate([("名称", form.name or "自动命名"),
                                             ("快线周期", form.fast), ("慢线周期", form.slow)]):
            active = form.field == i
            item = txt((value, BOLD if active else BASE))
            item.truncate(self.w - 16, overflow="ellipsis")
            if active:
                item.append("_", WHITE)
            self.add(pair(txt((("› " if active else "  ") + label, BASE)), txt(item, " "),
                          self.w), ("field", i), active)
        self.add()
        self.add(txt(("快线越短，对近期价格变化越敏感。", BASE)))
        self.add(txt(("2 ≤ 快线 < 慢线 ≤ 250，单位为 K 线根数。", MUTED)))
        self.add()
        self.heading("回测条件", f"每笔 {GLOBAL_ORDER_SHARES} 股" if self.store.global_equity
                     else "目标仓位 100% · 整手买入")
        self.add(txt(self.dataset))
        self.add(txt((self.execution, MUTED)))
        self.add()
        self.actions(("Enter  保存并运行", "run"), ("Ctrl+S  仅保存", "save"))

    def import_file(self):
        self.title("导入策略配置", "EMA  /  JSON")
        self.heading("本机文件路径", "UTF-8")
        path = txt((self.d.path or "", WHITE))
        while path.cell_len > self.w - 4:
            path = path[1:]
        self.add(txt(" ", path, ("_", WHITE)), selected=True)
        self.add()
        self.add(txt(("文件内容示例", MUTED)))
        self.add(txt(('{"name":"EMA 8/30","fast":8,"slow":30}', WHITE)))
        self.add()
        self.add(txt("读取参数后可以先预览，再决定是否运行。"))
        self.add(txt(("仅接受双均线 JSON 配置，不执行脚本。", GOLD)))
        self.add()
        self.actions(("Enter  读取配置", "enter"), ("Esc  返回", "escape"))

    def agent(self):
        self.title("策略助手", "35 项指标  /  A 股日线回测")
        self.actions(("A  打开助手", "a"), ("S  选股", "s"), ("I  导入 EMA", "i"))
        self.add()
        self.heading("35 项指标离线搭建（免 AI）", "默认离线")
        self.add(txt(("覆盖动量(13)、趋势(11)、波动(6)、量能(5)，可直接调参数回测。", WHITE)))
        cap = self.assistant_cap
        self.add(txt((f"{cap('f2')} 35 指标搭建    ", WHITE), (f"{cap('f5')} 已保存策略", BASE)))
        self.add(txt((f"{cap('f3')} Codex CLI    ", WHITE), (f"{cap('f4')} DeepSeek API（可选）", WHITE)))
        self.add(txt(("不接 AI 也能离线调参、回测、看源码与保存。", MUTED)))
        self.add()
        self.heading("在本机验证", self.feed + " " + self.symbol if self.store.stock else f"{self.cap('s')} 选择 A 股")
        self.add(txt(f"{cap('f6')} 看源码    {cap('f7')} 回测    {cap('f8')} 保存"))
        self.add(txt(("模拟费用与滑点，独立于双均线实验。", MUTED)))
        if self.h >= 21:
            self.add()
            self.add(txt(("文件  workspace/agent_strategies/", MUTED)))

    def help_page(self):
        self.title("工作台快捷键", "键盘 / 鼠标")
        cap = self.cap
        for key, label in [
            ("1 … 7", "打开左侧对应页面，6 直达策略助手，7 进设置"),
            ("Tab", "切换页面，Shift+Tab 反向切换"),
            ("↑ ↓", "选择策略或实验"),
            (f"{cap('u')} / {cap('f')}", "导入全市场日线 / 下载分时"),
            (f"{cap('h')} / {cap('m')}", "同花顺设置 / 财务·板块·MCP"),
            (f"{cap('s')} / {cap('g')}", "A 股池(或 /) / 港美股行情中心(yfinance)"),
            (f"{cap('t')} / {cap('k')}", "时间线设置 / 查看指标"),
            (f"{cap('n')} / {cap('i')}", "新建或导入 EMA 参数"),
            (cap("e"), "复制所选参数，调整后另存"),
            (cap("r"), "用所选参数运行一次新实验"),
            ("Enter", "编辑策略或打开选中实验"),
            ("4", "对比实验，左右选列，上下换记录"),
            ("5", "查看本地保存的实验"),
            ("7 后按 J", "打开快捷键管理"),
            ("Esc", "返回"),
            (cap("q"), "退出应用"),
        ]:
            self.add(txt((key.ljust(12), WHITE), (label, BASE)))
        if self.h > 19:
            self.add()
            self.add(txt(("也可以点左侧菜单、按钮和列表行。", MUTED)))

    def timeline(self):
        edit = self.d.timeline
        s = self.store
        lo, hi = limits(s.market, edit.period, s.root)
        zone_lbl = (("  /  香港时间" if is_hk(s.market) else "  /  美东时间")
                    if s.global_equity else "  /  北京时间")
        self.title("时间线", self.feed + zone_lbl)
        self.heading("K 线周期", "← → 切换" if not edit.focus else "↑ 回到周期")
        cols = min(9, self.w // 6)
        for index in range(0, len(edit.periods), cols):
            row = txt()
            for period in edit.periods[index:index + cols]:
                x = self.x + row.cell_len
                row.append(period.center(5), ACTIVE if period == edit.period else BUTTON)
                row.append(" ")
                self.hits.append((x, len(self.lines) + 2, x + 5, "interval", period))
            self.add(row)
        self.add()
        self.heading("回测区间", f"{lo} → {hi}")
        for i, title in enumerate(("起始日", "结束日"), 1):
            value = edit.fields[i-1]
            label = value[:4] + "-" + value[4:6] + "-" + value[6:8]
            self.add(pair(txt(("  " + title, BASE)), txt((label + "  ", WHITE)), self.w),
                     ("timefield", i), edit.focus == i)
        self.add()
        row = txt()
        for days in (0, 7, 30, 90, 365):
            label = f" {days}天 " if days else " 全部 "
            x = self.x + row.cell_len
            row.append(label, BUTTON)
            self.hits.append((x, len(self.lines) + 2, self.x + row.cell_len, "preset", days))
            row.append("  ")
        self.add(row)
        self.add()
        source = native(edit.period)
        self.add(txt((f"基于 {source} 数据，包含起止日，缺口不补价。", MUTED)))
        if self.h >= 22:
            self.add(txt(("样本不足时只展示行情和可计算的指标。", MUTED)))
            self.add()
        self.actions(("Enter 应用", "enter"), ("R 应用并运行", "r"), ("X 全部", "x"))
