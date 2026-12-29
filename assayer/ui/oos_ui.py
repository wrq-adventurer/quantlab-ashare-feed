"""Research-only terminal. It never instantiates a market workspace or a live feed."""
from textual import work
from textual.app import App
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from .agent_ui import Assistant
from .assistant_replay import AssistantTape, AssistantReplay, PlanDifference, first_different_fill
from ..strategy.diagnostics import describe
from .. import ROOT
from ..oos.client import call
from .player import SPEEDS


def _full_validation(item):
    return item["phase"] == "validation" and item.get("effective_window", item["window"]) is None


def _coverage_text(result):
    check = result.get("coverage")
    if not check:
        return ""
    source = "演练参考日历" if check["source"] == "pack" else "交易日历"
    rate = check["coverage_pct"]
    ratio = f"{rate:.1f}%" if rate is not None else "—"
    return (f"\n{source}   实到/应到 {check['actual']}/{check['expected']} 日（{ratio}）"
            f"   缺失 {check['missing']} 日   停牌 {check['suspended']} 日")


def _can_replay(item, permissions):
    return item["phase"] == "dev" or (item["phase"] == "validation" and permissions.get("validation_replay", False))


def _task_header(state):
    phase = state["phase"]
    kind = "公开行情演练" if state["rehearsal"] else "严格 OOS"
    label = {"open": "研究中", "running": "终测中", "closed": "已结案"}[phase]
    title = f"{kind} · {label}   {state['symbol']} / 对照 {state['peer']}   {state['goal']}"
    text = (f"任务 {state['task']}  ·  {state['adjust']}\n"
            f"起始 {state['start']}   开发至 {state['dev_end']}   研究至 {state['cutoff']}\n"
            f"终测至 {state['end']}   基准 Buy & Hold   有效比较且扣费后超额 > 0 通过\n"
            f"独立盲测池 {state.get('blind_count', 0)} 只   结案后公布明细\n")
    if universe := state.get("universe"):
        source = "历史事件" if universe["source"] == "events" else "行情覆盖代理，缺少历史成分"
        text += (f"股票池 {universe['as_of']}   {source}   {universe['count']} 只"
                 f"   市场基准 {state['market_index']}\n")
    return title, text


def _blind_text(blind):
    text = f"\n独立盲测 {blind['tested']}/{blind['total']} 只"
    if blind["tested"]:
        text += (f"   中位超额 {blind['median_excess_pct']:+.2f} 个百分点"
                 f"   胜基准 {blind['win_rate']:.0%}")
    for item in blind["members"]:
        text += "\n  " + item["symbol"] + "   "
        text += item.get("error") or (f"超额 {item['excess_pct']:+.2f} 个百分点   "
                                      f"回撤 {item['metrics']['max_dd']:.2f}%")
        if item.get("delisted_on"):
            text += f"   {item['delisted_on']} 退市"
        if item.get("relisted_on"):
            text += f"   {item['relisted_on']} 重新上市，原轮次计分截至此前"
        text += _coverage_text(item)
        if item.get("benchmarks"):
            text += "\n" + describe({"benchmarks": item["benchmarks"]})
    return text


def _ledger_text(ledger):
    if not ledger["registered"]:
        return ""
    text = f"\n影子账本   登记 {ledger['registered'][:19]}   {len(ledger['days'])} 日"
    benchmarks = ledger.get("benchmarks")
    if ledger["days"]:
        last_day = ledger["days"][-1]
        benchmarks = benchmarks or last_day.get("benchmarks")
        mark = last_day["account"]
        lag = last_day.get("lag_days", 0)
        lag_note = "当日收盘记账" if lag == 0 else f"顺延补记 +{lag}日"
        text += (f"\n{mark['date']}（{lag_note}）   权益 {mark['equity']:,.2f}"
                 f"   收益 {mark['return_pct']:+.2f}%   超额 {mark['excess_pct']:+.2f} 个百分点")
    if benchmarks:
        text += "\n" + describe({"benchmarks": benchmarks})
    if updates := ledger.get("benchmark_updates"):
        text += f"\n指数补录 {len(updates)} 批   最近观察 {updates[-1]['observed'][:19]}"
    if ledger.get("benchmark_warning"):
        text += "\n指数提醒 · " + ledger["benchmark_warning"]
    if ledger["warning"]:
        text += "\n" + ledger["warning"]
    return text


def _closed_report(report, ledger):
    final = report["final"]
    chosen = report["manifest"]["candidate"]["plan"]
    text = (f"\n冻结候选 #{report['manifest']['attempt']}   共 {len(report['attempts'])} 次研究尝试\n"
             f"已评估 {chosen['indicator']}   仓位 {chosen['exposure']}%\n"
             f"清单 {report['manifest_id']}\n")
    if "error" in final:
        text += final["error"]
    else:
        text += f"\n{final['summary']}\n"
        if "stats" in final:
            text += describe(final)
        else:
            text += f"基准 {final['benchmark']['return_pct']:+.2f}%   超额 {final['excess_pct']:+.2f} 个百分点"
        text += "\n主标的" + ("通过" if final["passed"] else "未通过")
        text += _coverage_text(final)
        if stop := final.get("coverage", {}).get("delisted_on"):
            text += f"   {stop} 退市"
        if stop := final.get("coverage", {}).get("relisted_on"):
            text += f"   {stop} 重新上市，原轮次计分截至此前"
        if selection := report["manifest"].get("research_selection"):
            text += "   冻结时研究验证 · " + describe(dict(selection=selection))
        if blind := final.get("blind"):
            text += _blind_text(blind)
        text += _ledger_text(ledger)
    return text


class ResearchApp(App):
    def on_mount(self):
        self.push_screen(Assistant(ROOT, oos_only=True), lambda _: self.exit())


class OOSScreen(ModalScreen):
    BINDINGS = [("escape", "leave", "返回")]
    CSS = """
    OOSScreen { align: center middle; background: #030508 85%; }
    OOSScreen #oos-panel {
        width: 98; max-width: 100%; height: 31; max-height: 100%; padding: 0 1;
        border: solid #52647a; background: #0d1219; color: #d0d9e5;
    }
    OOSScreen Horizontal { height: 3; }
    OOSScreen Button { width: 1fr; min-width: 7; margin-right: 1; border: none; }
    OOSScreen #oos-title { height: auto; color: #99e4cd; text-style: bold; }
    OOSScreen #oos-body { height: 1fr; background: #101a24; padding: 0 1; }
    OOSScreen #oos-note { height: auto; color: #ffd284; }
    """

    def __init__(self, plan, shortcuts, origin):
        super().__init__()
        self.plan, self.shortcuts, self.origin = plan, shortcuts, origin
        self.current_task = None
        self.pair = []
        self.tape = None
        self.candidate = None
        self.confirm = self.busy = False

    def compose(self):
        with Vertical(id="oos-panel"):
            yield Static("严格样本外评估", id="oos-title", markup=False)
            with Horizontal():
                yield Button("切换任务", id="next-task")
                yield Button("刷新", id="refresh-oos")
                yield Button("开发 IS", id="dev")
                yield Button("研究验证", id="validation", variant="primary")
            with VerticalScroll(id="oos-body"):
                yield Static("", id="oos-text", markup=False)
            yield Static("", id="oos-note", markup=False)
            with Horizontal():
                yield Button("逐笔回放", id="replay-oos")
                yield Button("A/B 差异", id="diff-oos")
                yield Button("冻结并终测", id="seal", variant="warning")
                yield Button("返回", id="back-oos")

    def on_mount(self):
        self.load("refresh-oos")

    def action_leave(self):
        self.dismiss()

    def buttons(self):
        opened = self.current_task and self.current_task["phase"] == "open"
        permissions = (self.current_task or {}).get("capabilities", {})
        allowed = {"next-task", "refresh-oos"}
        if opened:
            allowed.update(("dev", "validation"))
            if self.candidate and permissions.get("submit"):
                allowed.add("seal")
        closed = self.current_task and self.current_task["phase"] == "closed"
        if closed and permissions.get("register") and self.tape and not self.current_task["forward"]["registered"]:
            allowed.add("seal")
        if self.tape:
            allowed.add("replay-oos")
        if len(self.pair) == 2:
            allowed.add("diff-oos")
        for b in self.query(Button):
            b.disabled = b.id != "back-oos" and (self.busy or b.id not in allowed)
        label = "确认仅一次" if self.confirm else "冻结并终测"
        if closed:
            label = "确认登记" if self.confirm else "登记影子账本"
            if self.current_task["forward"]["registered"]:
                label = "已登记前向"
        if self.current_task and not permissions.get("register" if closed else "submit"):
            label = "仅限人工操作"
        self.query_one("#seal", Button).label = label

    def on_button_pressed(self, event):
        event.stop()
        action = event.button.id
        if action == "back-oos":
            self.dismiss()
            return
        if self.busy:
            return
        if action == "seal" and self.current_task["phase"] == "closed":
            action = "register"
        if action in ("seal", "register") and not self.confirm:
            self.confirm = True
            self.query_one("#oos-note", Static).update(
                "再次点击确认，按冻结规则从登记后的交易日开始模拟，不发送实盘订单。" if action == "register" else
                f"确认提交 #{self.candidate} ？本任务仅可终测一次，成败均自动结案。再次点击确认。")
            self.buttons()
            return
        self.confirm = False
        self.buttons()
        if action in ("replay-oos", "diff-oos"):
            args = self.current_task["symbol"], self.shortcuts, SPEEDS.index(32)
            if action == "replay-oos":
                self.app.push_screen(AssistantReplay(self.tape, *args))
            else:
                self.app.push_screen(PlanDifference(*self.pair, first_different_fill(*self.pair), *args))
        else:
            self.load(action)

    def load(self, action):
        self.busy = True
        self.buttons()
        self.query_one("#oos-note", Static).update(
            "已请求冻结。结案前仅显示任务状态，可离开后刷新。" if action == "seal" else "正在连接独立评估端…")
        self.fetch(action, self.current_task and self.current_task["task"], self.candidate)

    @staticmethod
    def _load_replays(state, history):
        """Replay is optional. A missing tape cannot discard the research summary."""
        permissions = state.get("capabilities", {})
        visible = [x for x in history if x["result"] and "metrics" in x["result"]
                   and _can_replay(x, permissions)]
        pair = [x for x in visible if _full_validation(x)][-2:]
        state["pair_ids"] = []
        if len(pair) == 2:
            left, right = (x["id"] for x in pair)
            try:
                call("diff", task=state["task"], left=left, right=right)
                state["pair_ids"] = [left, right]
            except ValueError as exc:
                state["comparison_warning"] = f"A/B 不可比较 · {exc}"
                pair = []
        wanted = {x["id"]: x for x in pair + visible[-1:]}
        for attempt, item in wanted.items():
            try:
                item["result"].update(call("replay", task=state["task"], attempt=attempt))
            except ValueError:
                state["replay_warning"] = "部分回放暂不可用，已保留研究摘要。"

    @work(thread=True, exit_on_error=False)
    def fetch(self, action, key, candidate):
        try:
            if action == "next-task" or not key:
                tasks = [x["task"] for x in call("list")["tasks"]]
                if not tasks:
                    raise ValueError("评估端暂无任务，请先登记研究目标和时间边界。")
                key = tasks[(tasks.index(key) + 1) % len(tasks)] if key in tasks else tasks[0]
            if action in ("dev", "validation"):
                call("research", task=key, plan=self.plan.to_dict(), phase=action, origin=self.origin)
            elif action == "seal":
                call("submit", task=key, attempt=candidate)
            elif action == "register":
                call("register", task=key)
            state = call("report", task=key)
            if state["phase"] == "closed":
                state["forward"] = call("forward", task=key)
            history = call("history", task=key)["attempts"] if state["phase"] == "open" else []
            self._load_replays(state, history)
        except ValueError as exc:
            self.app.call_from_thread(self.finish, None, [], str(exc))
        else:
            self.app.call_from_thread(self.finish, state, history, "")

    def _open_report(self, state, history):
        permissions = state.get("capabilities", {})
        text = f"\n当前候选 {self.plan.name}\n{self.plan.description}\n已记录 {len(history)} 次研究尝试\n"
        for item in history:
            result = item["result"]
            if not result or "metrics" not in result:
                continue
            if (permissions.get("submit") and _full_validation(item)
                    and item["plan"] == self.plan.to_dict() and item["origin"] == self.origin):
                self.candidate = item["id"]
            if "tape" not in result or not _can_replay(item, permissions):
                continue
            if item["id"] in state.get("pair_ids", ()):
                self.pair.append(result["tape"])
            self.tape = result["tape"]
        self.pair = [AssistantTape.from_snapshot(x) for x in self.pair[-2:]]
        if len(self.pair) != 2:
            self.pair = []
        if history:
            last = history[-1]
            text += f"\n最近尝试 #{last['id']}  {last['plan']['indicator']}\n"
            result = last["result"] or {}
            text += result.get("summary") or result.get("error") or "正在研究"
            if "stats" in result:
                text += "\n" + describe(result, details=True)
        if permissions.get("submit"):
            note = (f"待提交 #{self.candidate} · 终测仅一次" if self.candidate else "先对当前候选执行研究验证")
            if self.pair:
                note += "   A/B 比较最近两次完整研究验证"
        else:
            note = "研究权限 · 可回放开发期，验证期仅显示汇总。终测由人工提交。"
            if self.tape:
                note += "   回放为最近一次成功的开发试验。"
        if state.get("replay_warning"):
            note += "\n" + state["replay_warning"]
        if state.get("comparison_warning"):
            note += "\n" + state["comparison_warning"]
        return text, note

    def finish(self, state, history, error):
        if not self.is_mounted:
            return
        self.busy = False
        self.current_task = state
        self.candidate = self.tape = None
        self.pair = []
        title = "严格样本外评估"
        text = "请先启动独立评估端。操作说明见 docs/OOS.md"
        note = error
        if state:
            title, text = _task_header(state)
            if state["phase"] == "open":
                detail, note = self._open_report(state, history)
                text += detail
            elif state["phase"] == "running":
                note = "候选已锁定。请刷新查看结案状态。"
            else:
                report = state["report"]
                text += _closed_report(report, state["forward"])
                if "error" not in report["final"]:
                    self.tape = report["final"]["tape"]
                note = "已结案，留出数据已使用。可通过 report 命令读取完整报告。"
            if self.tape:
                self.tape = AssistantTape.from_snapshot(self.tape)
        self.query_one("#oos-title", Static).update(title)
        self.query_one("#oos-text", Static).update(text)
        self.query_one("#oos-note", Static).update(note)
        self.buttons()
