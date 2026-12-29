"""35-indicator offline strategy builder & optional AI assistant."""
from dataclasses import replace

from textual import work
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Select, Static

from ..strategy import agent
from ..strategy.rules import BY_GROUP, GROUPS, INDICATORS, PRESETS, indicator_lines, saved_plans
from ..strategy.indicators import output_labels, parameter_hint, validate_params
from ..core.shortcuts import ASSISTANT_MODES, Shortcuts
from ..strategy.tape import StrategySpec

_ORDER = ("DONCHIAN", "EMA") + tuple(
    name for group in GROUPS for name in BY_GROUP[group] if name not in ("DONCHIAN", "EMA")
)
EXAMPLES = tuple(PRESETS[name] for name in _ORDER)
MODE_KEYS = {mode: key for key, mode in ASSISTANT_MODES.items()}
_GROUP_IDS = {f"grp_{i}": g for i, g in enumerate(GROUPS)}
_BUILDER_FIELDS = ("b_params", "b_sell_params", "b_buy", "b_sell", "b_exp")
_PLAN_ACTIONS = ("check", "oos", "source", "save", "transfer")


def _parse_params_text(indicator: str, text: str) -> tuple:
    raw = text.strip()
    parts = [p.strip() for p in raw.replace("，", ",").split(",")] if raw else []
    return validate_params(indicator, parts, from_text=True)


def _target_text(rule):
    if rule.indicator in ("MA", "EMA", "VOL"):
        return rule.display_name(rule.target)
    return rule.target


def _target_token(rule, text, params):
    if text == _target_text(rule):
        return rule.target  # Keep the same output slot when only the periods changed.
    if rule.indicator in ("MA", "EMA", "VOL") and len(params) == len(rule.params):
        prefix = "prev_" if text.startswith(("昨日", "prev_")) else ""
        label = text.removeprefix("昨日").removeprefix("prev_")
        labels = output_labels(rule.indicator, params)
        if label in labels:
            return prefix + indicator_lines(rule.indicator)[labels.index(label)]
    return text


def _edit_rule(rule, params_text, target_text, side):
    try:
        params = _parse_params_text(rule.indicator, params_text)
        target = _target_token(rule, target_text, params)
        return replace(rule, params=params, target=target)
    except ValueError as exc:
        raise ValueError(f"{side}条件 · {exc}") from None


class Assistant(ModalScreen):
    BINDINGS = [("escape", "leave", "返回"),
                *[Binding(key, f"choose('{mode}')", show=False, priority=True, id=f"assistant.{key}")
                  for key, mode in ASSISTANT_MODES.items()]]
    CSS = """
    Assistant { align: center middle; background: #030508 78%; }
    Assistant #assistant {
        width: 98; max-width: 100%; height: 34; max-height: 100%;
        padding: 0 1; border: solid #52647a; background: #0d1219; color: #d0d9e5;
    }
    Assistant Horizontal { height: 3; }
    Assistant Button {
        width: 1fr; min-width: 8; margin: 0 1 0 0; background: #202c3a;
        border: none; padding: 0; color: #dde6ed; text-style: none;
    }
    Assistant Button.picked {
        background: #29443f; color: #b6ecde; text-style: bold;
    }
    Assistant Button.primary {
        background: #99e4cd; color: #071312; text-style: bold;
    }
    Assistant Button:focus, Assistant Button:hover { text-style: bold underline; tint: #769ffd 25%; }
    Assistant Button:disabled { opacity: 35%; }
    Assistant Select.grp_select {
        width: 1fr; margin: 0 1 0 0;
    }
    Assistant Select.grp_select > SelectCurrent {
        background: #202c3a; color: #dde6ed; border: none; padding: 0 1;
    }
    Assistant Select.grp_select.picked > SelectCurrent {
        background: #29443f; color: #b6ecde; text-style: bold;
    }
    Assistant Select.grp_select > SelectOverlay {
        background: #101a24; border: solid #52647a; max-height: 14;
    }
    Assistant #deepseek { width: 1.18fr; min-width: 15; }
    Assistant #source, Assistant #check, Assistant #save { min-width: 11; }
    Assistant #head { height: 1; color: #a9e9db; text-style: bold; }
    Assistant #instructions { height: auto; color: #9aabbd; }
    Assistant #builder { height: 6; }
    Assistant #builder_groups { height: 2; margin: 0; }
    Assistant #sync_params { width: 12; height: 1; margin: 0; }
    Assistant #builder_labels { height: 1; margin: 0; color: #8c9fb3; }
    Assistant #builder_labels Static { width: 1fr; padding: 0 1; }
    Assistant #builder_labels #lbl_spacer { width: 11; padding: 0; }
    Assistant #builder_labels #lbl_exp, Assistant #b_exp { width: 8; }
    Assistant #builder_fields { height: 3; }
    Assistant #connection { height: 6; }
    Assistant Input { width: 1fr; background: #111b25; border: solid #2e4054; padding: 0 1; }
    Assistant Input:focus { border: solid #91d6c5; }
    Assistant #send, Assistant #apply_cfg { width: 11; height: 3; content-align: center middle; }
    Assistant #toolbar, Assistant #commands { height: 3; padding: 1 0; }
    Assistant #review { height: 1fr; background: #101a24; padding: 0 1; }
    Assistant #name { color: #b7e4ff; text-style: bold; }
    Assistant #results { color: #9fe3c7; }
    Assistant #code { color: #c3cfdd; }
    Assistant #note { height: auto; color: #b0bfcd; }
    Assistant #note.error { color: #ffad92; }
    """

    def __init__(self, root, *, store=None, initial="sample", shortcuts=None,
                 preset_plan=None, save_run=None, oos_only=False):
        super().__init__()
        self.oos_only = oos_only
        self.initial = initial
        self.preset_plan = preset_plan
        self.root = root
        self.shortcuts = shortcuts or Shortcuts(root)
        self.store = store
        self.save_run = save_run
        self.plan = None
        self.provider = None
        self.mode_name = "sample"
        self.busy = self.closing = False
        self.example_index = self.history_index = -1
        self.history = []
        self.sent_fields = None
        self.replay_tape = None

    def cap(self, mode):
        return self.shortcuts.label("assistant", MODE_KEYS[mode])

    def compose(self):
        label = self.store.market[2:] if self.store and self.store.stock else "未选股"
        with Vertical(id="assistant"):
            yield Static("Assayer  /  严格 OOS  ·  仅连接评估端任务     Esc 退出" if self.oos_only else
                         f"策略搭建器（35 项指标）   /   A 股日线  {label}             Esc 返回", id="head")
            with Horizontal(id="toolbar"):
                yield Button(f"{self.cap('sample')} 35指标", id="sample")
                yield Button(f"{self.cap('codex')} Codex", id="codex")
                yield Button(f"{self.cap('deepseek')} DeepSeek", id="deepseek")
                yield Button(f"{self.cap('recent')} 已保存", id="recent")
            yield Static("", id="instructions")
            with Vertical(id="builder"):
                with Horizontal(id="builder_groups"):
                    for idx, grp in enumerate(GROUPS):
                        members = BY_GROUP[grp]
                        opts = [(f"{m}", m) for m in members]
                        yield Select(
                            opts,
                            prompt=f"{grp}({len(members)})",
                            allow_blank=True,
                            compact=True,
                            id=f"grp_{idx}",
                            classes="grp_select",
                        )
                    yield Button("买参→卖参", id="sync_params", tooltip="将买入参数复制到卖出参数，应用后生效")
                with Horizontal(id="builder_labels"):
                    yield Static("买入参数", markup=False)
                    yield Static("卖出参数", markup=False)
                    yield Static("买入目标", markup=False)
                    yield Static("卖出目标", markup=False)
                    yield Static("仓位%", id="lbl_exp", markup=False)
                    yield Static("", id="lbl_spacer", markup=False)
                with Horizontal(id="builder_fields"):
                    yield Input(id="b_params", placeholder="买入参数")
                    yield Input(id="b_sell_params", placeholder="卖出参数")
                    yield Input(id="b_buy", placeholder="买目标", max_length=24)
                    yield Input(id="b_sell", placeholder="卖目标", max_length=24)
                    yield Input(id="b_exp", placeholder="仓位%", max_length=4)
                    yield Button("应用", id="apply_cfg")
            with Vertical(id="connection"):
                with Horizontal():
                    yield Input(id="model", max_length=80)
                    yield Input(id="secret", placeholder="本次 Key 或使用环境变量", password=True,
                                max_length=512)
                with Horizontal():
                    yield Input(id="prompt", placeholder="例如 MACD 金叉买入、死叉卖出、半仓",
                                max_length=1000)
                    yield Button("发送生成", id="send")
            with VerticalScroll(id="review"):
                yield Static("", id="name", markup=False)
                yield Static("", id="summary", markup=False)
                yield Static("", id="results", markup=False)
                yield Static("", id="code", markup=False)
            yield Static("", id="note", markup=False)
            with Horizontal(id="commands"):
                yield Button(f"{self.cap('source')} 源码", id="source")
                yield Button(f"{self.cap('check')} 回测", id="check")
                if not self.oos_only:
                    yield Button("严格 OOS", id="oos")
                yield Button(self.cap("save") + " 保存", id="save")
                yield Button("转 EMA", id="transfer")
                yield Button("返回", id="back")

    def on_mount(self):
        overrides = self.shortcuts.overrides
        self.app.update_keymap({f"assistant.{key}": overrides.get(f"assistant.{key}", key)
                                for key in ASSISTANT_MODES})
        if self.preset_plan is not None:
            self._mode("sample")
            self._preview(self.preset_plan, f"{self.preset_plan.group} · 已保存")
            self._status(f"已载入 {self.preset_plan.name}。可改参数后点「应用」，或按 {self.cap('check')} 回测。")
            self.query_one("#check", Button).focus()
            return
        if self.initial in ("source", "check"):
            self.action_choose("sample")
        self.action_choose(self.initial)
        if self.initial == "sample":
            self.query_one("#check", Button).focus()

    def _status(self, message, error=False):
        note = self.query_one("#note", Static)
        note.set_class(error, "error")
        note.update(message)

    def _sync_builder(self, plan):
        if not plan:
            return
        with self.prevent(Select.Changed):
            for bid, grp in _GROUP_IDS.items():
                sel = self.query_one("#" + bid, Select)
                if plan.group == grp:
                    sel.value = plan.indicator
                    sel.set_class(True, "picked")
                else:
                    sel.clear()
                    sel.set_class(False, "picked")
        for selector, rule in (("#b_params", plan.buy), ("#b_sell_params", plan.sell)):
            field = self.query_one(selector, Input)
            field.tooltip = parameter_hint(rule.indicator)
            field.value = ",".join(map(str, rule.params))
            field.placeholder = "参数" if rule.params else "无参数"
        self.query_one("#b_buy", Input).value = _target_text(plan.buy)
        self.query_one("#b_sell", Input).value = _target_text(plan.sell)
        self.query_one("#b_exp", Input).value = str(plan.exposure)
        self.applied_fields = self._builder_fields()

    def _builder_fields(self):
        return tuple(self.query_one("#" + name, Input).value.strip() for name in _BUILDER_FIELDS)

    def _can_sync(self):
        return bool(self.plan and self.plan.buy.params and self.plan.buy.indicator == self.plan.sell.indicator)

    def _buttons(self):
        primary = None
        if self.plan:
            primary = "save" if self.replay_tape else "check"
        elif self.provider:
            primary = "send"
        for button in self.query(Button):
            action = button.id
            if action == "check":
                button.label = f"{self.cap('check')} " + ("OOS" if self.oos_only else
                                                         "回放" if self.replay_tape else "回测")
            disabled = self.busy and action != "back"
            if action in _PLAN_ACTIONS:
                disabled |= self.plan is None
            if action == "sync_params":
                disabled |= not self._can_sync()
            if action == "transfer":
                button.display = bool(not self.oos_only and self.plan and self.plan.ema_periods)
            button.disabled = disabled
            button.set_class(action == primary and not disabled, "primary")
        for field in self.query(Input):
            field.disabled = self.busy or bool(self.plan and (
                (field.id == "b_params" and not self.plan.buy.params)
                or (field.id == "b_sell_params" and not self.plan.sell.params)))
        for sel in self.query(Select):
            sel.disabled = self.busy

    def _preview(self, plan, origin=""):
        self.plan = plan
        self.sent_fields = self._fields() if plan and self.provider else None
        self.replay_tape = None
        if plan:
            study = plan.study
            title = f"{origin}   /   {plan.name}"
            summary = (f"指标说明：{study.hint}\n"
                       f"{plan.description}\n"
                       f"收盘后计算，次日开盘调仓，目标仓位 {plan.exposure}%。\n")
        else:
            title = "等待生成    ·    支持全部 35 项 TA-Lib 指标"
            summary = "动量(13) · 趋势(11) · 波动(6) · 量能(5)，离线可直接搭建并回测。"
        self.query_one("#name", Static).update(title)
        self.query_one("#summary", Static).update(summary)
        self.query_one("#results", Static).update("")
        self.query_one("#code", Static).update("")
        self.query_one("#code").display = False
        self.query_one("#review").scroll_home(animate=False)
        if plan and self.mode_name == "sample":
            self._sync_builder(plan)
        self._buttons()

    def _fields(self):
        return tuple(self.query_one("#" + i, Input).value.strip() for i in ("prompt", "model"))

    def _mode(self, mode):
        self.mode_name = mode
        for name in ("sample", "codex", "deepseek", "recent"):
            self.query_one("#" + name).set_class(mode == name, "picked")
        self.provider = mode if mode in ("codex", "deepseek") else None
        self.query_one("#builder").display = mode == "sample"
        self.query_one("#connection").display = bool(self.provider)
        self.query_one("#secret", Input).value = ""
        self.query_one("#secret").display = mode == "deepseek"
        model = self.query_one("#model", Input)
        model.value = ""
        model.placeholder = ("模型 · " + agent.DEEPSEEK_MODEL if mode == "deepseek"
                             else "模型 ID（可留空，使用 Codex CLI 默认模型）")
        info = {
            "sample": "买卖参数独立编辑。「买参→卖参」仅复制参数，点「应用」生效。",
            "recent": f"按 {self.cap('recent')} 浏览已保存的策略。",
            "codex": "由使用者安装并登录 Codex CLI。发送后在临时目录运行。",
            "deepseek": "使用本次输入的 Key 或 DEEPSEEK_API_KEY。密钥不写入文件。",
        }
        self.query_one("#instructions", Static).update(info[mode])

    def _select_index(self, idx: int):
        self.example_index = idx % len(EXAMPLES)
        plan = EXAMPLES[self.example_index]
        self._preview(plan, f"{plan.group} · {self.example_index + 1}/{len(EXAMPLES)}")
        self._status(f"按 {self.cap('check')} 回测，或直接修改参数/目标/仓位后点「应用」。")

    def _apply_builder(self):
        if not self.plan:
            return
        try:
            buy_text, sell_text, buy, sell, exp_txt = self._builder_fields()
            buy_rule = _edit_rule(self.plan.buy, buy_text, buy, "买入")
            sell_rule = _edit_rule(self.plan.sell, sell_text, sell, "卖出")
            if not exp_txt.isdigit():
                raise ValueError("仓位必须是 1–100 的整数。")
            updated = replace(self.plan, buy=buy_rule, sell=sell_rule, exposure=int(exp_txt))
        except ValueError as exc:
            self._status(str(exc), True)
            return
        self._preview(updated, f"{updated.group} · 自定义")
        self._status(f"已更新 {updated.name}。按 {self.cap('check')} 回测验证。")

    def on_input_changed(self, event: Input.Changed):
        if event.input.id in ("prompt", "model") and self.sent_fields and self._fields() != self.sent_fields and not self.busy:
            self._preview(None)
            self._status("需求或模型已更改，请重新生成。")

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        if event.input.id in _BUILDER_FIELDS:
            self._apply_builder()
        elif event.input.id == "prompt":
            self.query_one("#send").focus()
        else:
            self.query_one("#prompt").focus()

    def on_select_changed(self, event: Select.Changed):
        if event.select.id in _GROUP_IDS and not self.busy and not self.closing:
            val = event.value
            if isinstance(val, str) and val in INDICATORS:
                self._select_index(_ORDER.index(val))

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        self.action_choose(event.button.id)

    def action_choose(self, mode):
        if mode == "back":
            self.action_leave()
        elif self.busy or self.closing:
            return
        elif mode == "sync_params" and self._can_sync():
            self._copy_buy_params()
        elif mode == "apply_cfg":
            self._apply_builder()
        elif mode in ("codex", "deepseek", "sample", "recent"):
            self._choose_mode(mode)
        elif mode == "send" and self.provider:
            self._send_request()
        elif mode in _PLAN_ACTIONS and self.plan:
            self._plan_action(mode)

    def _copy_buy_params(self):
        text = self.query_one("#b_params", Input).value
        try:
            params = _parse_params_text(self.plan.buy.indicator, text)
        except ValueError as exc:
            self._status(f"买入条件 · {exc}", True)
            return
        self.query_one("#b_sell_params", Input).value = ",".join(map(str, params))
        self._status("已复制买入参数，卖出目标保留。请点「应用」确认。")

    def _choose_mode(self, mode):
        self._mode(mode)
        if self.provider:
            self._preview(None)
            self._status("点「发送生成」才发送需求和规则，可能计费。请勿输入隐私。")
            self.query_one("#prompt").focus()
        elif mode == "sample":
            self._select_index(self.example_index + 1)
        else:
            if self.history_index < 0:
                self.history = list(saved_plans(self.root))
            if not self.history:
                self._preview(None)
                self._status(f"还没有保存的方案。按 {self.cap('sample')} 使用 35 项指标搭建。")
                return
            self.history_index = (self.history_index + 1) % len(self.history)
            self._preview(self.history[self.history_index], f"本地 {self.history_index + 1}/{len(self.history)}")
            self._status(f"已加载策略参数。按 {self.cap('check')} 回测，查看模拟结果。")

    def _send_request(self):
        prompt, model = self._fields()
        if not prompt:
            self._status("请先输入策略需求。", True)
            return
        key = self.query_one("#secret", Input)
        token = key.value if self.provider == "deepseek" else ""
        key.value = ""
        self._preview(None)
        self._start("正在请求策略参数…  Esc 可离开，已发送的请求可能继续处理。")
        self._run(self.provider, prompt, model, token)

    def _plan_action(self, mode):
        if self.mode_name == "sample" and self._builder_fields() != self.applied_fields:
            self._status("输入尚未应用，请先按 Enter 或点「应用」核对参数。", True)
            return
        if mode == "oos" or (mode == "check" and self.oos_only):
            self._open_oos()
        elif mode == "source":
            self._toggle_source()
        elif mode == "check":
            self._check_plan()
        elif mode == "save":
            self._save_plan()
        elif mode == "transfer" and not self.oos_only and self.plan.ema_periods:
            fast, slow = self.plan.ema_periods
            self.action_leave(StrategySpec("EMA 参数副本", fast, slow))

    def _open_oos(self):
        from hashlib import sha256
        from .oos_ui import OOSScreen
        origin = {}
        if self.provider and self.sent_fields:
            prompt, model = self.sent_fields
            origin = {"model": model or self.provider,
                      "prompt_sha256": sha256(prompt.encode()).hexdigest()}
        self.app.push_screen(OOSScreen(self.plan, self.shortcuts, origin))

    def _toggle_source(self):
        source = self.query_one("#code", Static)
        try:
            content = self.plan.source() if not source.display else ""
        except ValueError as exc:
            self._status(str(exc), True)
            return
        source.update(content)
        review = self.query_one("#review")
        source.display = bool(content)
        review.focus()
        review.scroll_home(animate=False)
        self._status(f"↑ ↓ 滚动阅读，{self.cap('source')} 收起。脚本由 35 指标本地引擎生成。"
                     if source.display else "已收起源码。")

    def _check_plan(self):
        if self.replay_tape:
            self._open_replay()
            return
        self.query_one("#results", Static).update("")
        self.query_one("#code").display = False
        self._start("正在用 NautilusTrader 回测并核对未来数据、账本费用和跨股票复现性…")
        self._run(None, plan=self.plan)

    def _save_plan(self):
        try:
            path = self.plan.save(self.root)
        except ValueError as exc:
            self._status(str(exc), True)
            return
        except OSError:
            self._status("保存失败，请检查 workspace 目录权限和可用空间。", True)
            return
        self.history_index = -1
        self._status("已保存到 workspace/agent_strategies/" + path.name)

    def _start(self, message):
        self.busy = True
        self._buttons()
        self._status(message)

    @work(thread=True, exit_on_error=False)
    def _run(self, provider, prompt="", model="", key="", plan=None):
        try:
            if provider:
                result = agent.generate(provider, prompt, model, key)
            else:
                from ..strategy.checks import run_plan
                result = run_plan(plan, self.store)
        except ValueError as exc:
            self.app.call_from_thread(self._finish, provider, None, str(exc))
        except Exception:
            self.app.call_from_thread(self._finish, provider, None, "操作失败，请检查服务配置或本地行情后重试。")
        else:
            self.app.call_from_thread(self._finish, provider, result, "")

    def _finish(self, provider, result, error):
        if self.closing or not self.is_mounted:
            return
        self.busy = False
        if error:
            self._status(error, True)
        elif provider:
            self._preview(result, "Codex" if provider == "codex" else "DeepSeek")
            self._status(f"请核对规则与仓位，再按 {self.cap('check')} 回测。")
        else:
            summary, tape = result
            try:
                if self.save_run is not None:
                    self.save_run(tape)
                else:
                    self.store.save_run(tape)
            except (OSError, ValueError) as exc:
                self._status(f"战绩保存失败，请重试。{exc}", True)
                self._buttons()
                return
            self.replay_tape = tape
            self.query_one("#results", Static).update(
                summary + "\n模拟起始资金 100 万元，含模拟费用与滑点。")
            self._status(f"已保存到战绩   {self.cap('check')} 重看回放   {self.cap('save')} 保存策略")
        self._buttons()
        if not provider and not error:
            self._open_replay()

    def _open_replay(self):
        from .assistant_replay import AssistantReplay

        name = self.store.name(self.replay_tape.market)
        screen = AssistantReplay(self.replay_tape, name, self.shortcuts, self.store.speed)
        self.app.push_screen(screen, self._show_summary)

    def _show_summary(self, _=None):
        review = self.query_one("#review")
        review.focus()
        self.call_after_refresh(review.scroll_end, animate=False)

    def action_leave(self, result=None):
        if not self.closing:
            self.closing = True
            self.query_one("#secret", Input).value = ""
            self.dismiss(result)
