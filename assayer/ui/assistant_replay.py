"""Modal/screen wrappers for strategy playback and A/B fill difference inspection."""
from time import monotonic

from textual import events
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen as TerminalScreen
from textual.widgets import Button, Static

from ..strategy.ledger_tape import AssistantTape, different_fill_indices, first_different_fill
from ..market.global_market import global_currency
from .player import Player
from .screen import Screen, currency_prefix, signal_details, signal_evidence
from ..market.stocks import is_stock


class AssistantReplay(TerminalScreen):
    CSS = """
    AssistantReplay { background: #07090b; color: #bec5cd; }
    AssistantReplay #assistant-replay-board {
        width: 100%; height: 100%; overflow: hidden hidden;
    }
    """

    def __init__(self, tape: AssistantTape, market_name, shortcuts, speed_index, *, focus=None):
        super().__init__(id="assistant-replay")
        self.player = Player(tape, speed_index=speed_index)
        self.player.selected = next((i for i, item in enumerate(self.player.studies.menu)
                                     if item.name == tape.plan.buy.indicator), 0)
        if focus is not None:
            self.player.focus_index = focus
            self.player.show(2)
            self.player.seek(focus)
        self.market_name = market_name
        self.shortcuts = shortcuts
        self.board = Static("", id="assistant-replay-board", markup=False)
        self.view = None
        self.before = 0.0
        self.carry = 0.0

    def compose(self):
        yield self.board

    def on_mount(self):
        self.reset_clock()
        self.set_interval(1 / 24, self.advance)

    def on_resize(self):
        if self.is_mounted:
            self.call_after_refresh(self.redraw)

    def redraw(self):
        self.view = Screen(self.player, self.size.width, self.size.height,
                           self.market_name, shortcuts=self.shortcuts)
        self.view.back_label = "对比" if self.player.focus_index is not None else "策略"
        self.board.update(self.view.render())

    def reset_clock(self):
        self.before = monotonic()
        self.carry = 0.0
        self.redraw()

    def advance(self):
        now = monotonic()
        elapsed, self.before = now - self.before, now
        if self.player.playing:
            self.carry += elapsed * self.player.speed
            steps = int(self.carry)
            if steps:
                self.carry -= steps
                self.player.tick(steps)
                self.redraw()

    def on_click(self, event: events.Click):
        if self.view:
            event.stop()
            self._act(self.view.replay_click(event.screen_x, event.screen_y))

    def on_key(self, event: events.Key):
        if self.view:
            close_difference = (event.key == "escape" and self.player.focus_index is not None
                                and self.player.page == 2 and self.player.goto is None)
            action = "back" if close_difference else self.view.replay_key(event)
            if action:
                event.stop()
                event.prevent_default()
                self._act(action)

    def _act(self, action):
        if action == "quit":
            self.app.exit()
        elif action in ("back", "edit"):
            self.player.playing = False
            self.dismiss()
        else:
            if action == "timeline":
                self.view.goto()
            self.reset_clock()


class PlanDifference(ModalScreen):
    """Inspect the first changed fill and open synchronized or individual replays."""

    CSS = """
    PlanDifference { align: center middle; background: #07090b 80%; }
    PlanDifference #difference-panel { width: 90%; max-width: 88; height: 90%;
        border: solid #42586a; padding: 0 1; background: #101a24; }
    PlanDifference #difference-title { height: auto; text-style: bold; padding: 1 0; }
    PlanDifference #difference-scroll { height: 1fr; }
    PlanDifference #difference-copy { height: auto; }
    PlanDifference #difference-actions { height: 3; }
    PlanDifference Button { margin-right: 1; min-width: 0; width: 1fr; }
    """

    def __init__(self, left, right, index, market_name, shortcuts, speed):
        super().__init__()
        self.tapes = (left, right)
        self.index = index
        self.market_name = market_name
        self.shortcuts = shortcuts
        self.speed = speed

    def compose(self):
        market = self.tapes[0].market
        ccy = currency_prefix("CNY" if is_stock(market) else global_currency(market))
        heading = f"首笔不同成交 · {self.market_name}"
        if self.index is None:
            heading += " · 成交流水一致"
        else:
            heading += f" · {self.tapes[0].bars[self.index].time:%Y-%m-%d %H:%M}"
        lines = []
        for label, tape in zip(("A", "B"), self.tapes):
            lines.append(f"{label}   {tape.spec.name}")
            if self.index is not None:
                frame = tape.frames[self.index]
                lines.extend(signal_details(tape, self.index))
                lines.append(f"次交易日开盘 {ccy}{tape.bars[self.index].open / 100:,.2f}  目标仓位 {frame.target:.0%}")
                lines.extend((f"{'买入' if fill.side > 0 else '卖出'} {fill.shares:,} 股  "
                              f"成交价 {ccy}{fill.price:,.4f}  费用 {ccy}{fill.fee:,.2f}")
                             for fill in frame.fills)
                if not frame.fills:
                    lines.append("当日无成交")
                    lines.extend(frame.messages)
                    if not frame.messages and not frame.target and not frame.shares:
                        lines.append("目标为空仓，当日未持仓。")
            lines.append("")
        with Vertical(id="difference-panel"):
            yield Static(heading, id="difference-title", markup=False)
            with VerticalScroll(id="difference-scroll"):
                yield Static("\n".join(lines), id="difference-copy", markup=False)
            with Horizontal(id="difference-actions"):
                yield Button("P 并排回放", id="run-parallel", variant="primary")
                yield Button("A 回放", id="run-a")
                yield Button("B 回放", id="run-b")
                yield Button("Esc 返回", id="close-difference")

    def action_open_run(self, lane):
        self.app.push_screen(AssistantReplay(self.tapes[lane], self.market_name, self.shortcuts,
                                             self.speed, focus=self.index), lambda _: None)

    def action_open_parallel(self):
        from .parallel_replay import ParallelReplay

        self.app.push_screen(ParallelReplay(self.tapes, self.index, self.market_name,
                                            self.shortcuts, self.speed))

    def action_close_difference(self):
        self.dismiss()

    def on_key(self, event: events.Key):
        if event.key in ("escape", "a", "b", "p"):
            event.stop()
            event.prevent_default()
            if event.key == "escape":
                self.action_close_difference()
            elif event.key == "p":
                self.action_open_parallel()
            else:
                self.action_open_run(0 if event.key == "a" else 1)

    def on_button_pressed(self, event):
        if event.button.id == "close-difference":
            self.action_close_difference()
        elif event.button.id == "run-parallel":
            self.action_open_parallel()
        else:
            self.action_open_run(0 if event.button.id == "run-a" else 1)
