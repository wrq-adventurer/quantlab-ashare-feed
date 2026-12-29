"""Interactive HiThink research, fund and MCP queries."""
from rich.text import Text
from textual import work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Input, Static

from ..market import hithink, hithink_funds
from .charts import C_MUTED
from .hithink_views import render_financials, render_funds, render_mcp_status, render_sectors
from .research_query import ResearchHub
from ..market.stocks import is_stock

_TABS = ("financials", "sectors", "mcp", "funds")
_FUND_MODES = {
    "search": ("目录与检索", "留空浏览 ETF 目录，或输入名称、代码检索"),
    "quotes": ("ETF 行情", "ETF 代码，如 510300，多个用逗号分隔"),
    "nav": ("净值与业绩", "基金代码，如 510300 或 025480.OF，多个用逗号分隔"),
    "profile": ("资料与持仓", "单个基金代码，如 510300 或 025480.OF"),
    "index": ("指数日线", "带市场后缀的指数代码，如 000300.SH 或 881101.TI"),
}
_MCP_DEMOS = (
    ("meta", "get_meta_tickers_search", "标的消歧", lambda q: {"q": q or "贵州茅台", "limit": 5}),
    ("a-share", "get_a_share_prices_snapshot", "实时快照", lambda q: {"thscodes": _safe_code(q, "600519.SH")}),
    ("a-share-index", "get_a_share_index_prices_snapshot", "沪深300快照", lambda q: {"thscodes": _safe_index(q)}),
    ("a-share", "get_a_share_financials_income_statements", "利润表摘要",
     lambda q: {"thscode": _safe_code(q, "600519.SH"), "period": "annual", "limit": 2}),
)


def _safe_code(raw, fallback="600519.SH"):
    try:
        return hithink.to_thscode(raw)
    except hithink.ServiceError:
        return fallback


def _safe_index(raw):
    text = (raw or "").strip().upper()
    if text.endswith((".TI", ".SH", ".SZ")) and len(text) >= 8:
        return text
    return "000300.SH,881101.TI"


class HiThinkHub(ResearchHub):
    """HiThink workbench for financials, sectors, MCP, funds and indices."""

    BINDINGS = [
        ("escape", "back", "返回"),
    ]
    CSS = """
    HiThinkHub { align: center middle; background: #030508 82%; }
    HiThinkHub #hub {
        width: 100; max-width: 100%; height: 36; max-height: 100%;
        background: #0c131a; border: solid #4b5f75; padding: 0 1; color: #d5e1ed;
    }
    HiThinkHub #head { height: 1; color: #9be9d2; text-style: bold; }
    HiThinkHub #subhead { height: 1; color: #889cb0; }
    HiThinkHub #tabs { height: 3; padding: 1 0 0 0; }
    HiThinkHub #controls { height: 3; margin-top: 1; }
    HiThinkHub #subbar { height: 2; padding: 0; }
    HiThinkHub Button {
        width: 1fr; min-width: 9; height: 1; border: none; padding: 0;
        background: #1c2936; color: #d5e1ed; text-style: none; margin-right: 1;
    }
    HiThinkHub #controls Button { height: 3; width: 13; content-align: center middle; }
    HiThinkHub Button.picked { background: #233d38; color: #b6ecde; text-style: bold; }
    HiThinkHub Button.primary { background: #9be9d2; color: #071312; text-style: bold; }
    HiThinkHub Button:focus, HiThinkHub Button:hover { tint: #7ea6ff 26%; text-style: underline; }
    HiThinkHub Button:disabled { opacity: 35%; }
    HiThinkHub Input {
        width: 1fr; height: 3; background: #101b26; border: solid #2e4054;
        padding: 0 1; margin-right: 1; color: #e6eef6;
    }
    HiThinkHub Input:focus { border: solid #91d6c5; }
    HiThinkHub #viewport {
        height: 1fr; background: #101923; border: solid #223142; padding: 1 1;
        margin-top: 1;
    }
    HiThinkHub #content { height: auto; }
    HiThinkHub #status { height: 1; color: #9be9d2; margin-top: 1; }
    HiThinkHub #status.error { color: #ffad92; }
    HiThinkHub #footer { height: 2; padding: 1 0 0 0; }
    """

    def __init__(self, store, *, initial_tab="financials", api_key=""):
        super().__init__()
        self.store = store
        self.tab = initial_tab if initial_tab in _TABS else "financials"
        self.override_key = (api_key or "").strip()
        self.busy = False
        self.closing = False
        self.period = "annual"
        self.stmt_filter = "all"
        self.financial_data = None
        self.sector_mode = "stock_sectors"
        self.sector_data = None
        self.mcp_results = None
        self.mcp_call_out = None
        self.mcp_exported = None
        self.demo_idx = 0
        self.fund_mode = "search"
        self.fund_data = None
        self.fund_input = ""
        self.stock_input = self._default_symbol()

    def _default_symbol(self):
        if self.store and self.store.stock and is_stock(self.store.market):
            return hithink.to_thscode(self.store.market)
        return "600519.SH"

    def _stock_name(self, symbol):
        code = hithink.from_thscode(symbol)
        if code and self.store and code in self.store.stocks:
            return self.store.stocks[code].name
        return ""

    def _resolve_key(self):
        key = self.override_key or hithink.credentials()[0]
        return hithink.validate_key(key)

    def compose(self):
        _, origin, _ = hithink.credentials()
        key_src = "临时密钥" if self.override_key else origin
        with Vertical(id="hub"):
            yield Static("同花顺投研   /   财务三表 · 行业板块 · MCP · 基金与指数", id="head")
            yield Static(f"鉴权来源  {key_src}     ·     Esc 返回     ·     Enter 执行查询", id="subhead", markup=False)
            with Horizontal(id="tabs"):
                yield Button("1 财务三表", id="tab_financials")
                yield Button("2 指数与板块", id="tab_sectors")
                yield Button("3 官方 MCP", id="tab_mcp")
                yield Button("4 基金与 ETF", id="tab_funds")
            with Horizontal(id="controls"):
                yield Input(id="query", value="" if self.tab == "funds" else self.stock_input,
                            placeholder="股票/指数代码或关键词，如 600519.SH / 000300.SH / 宁德时代")
                yield Button("查询", id="run", classes="primary")
            with Horizontal(id="subbar"):
                yield Button("年报 / 季报", id="sub_a")
                yield Button("全三表", id="sub_b")
                yield Button("利润表", id="sub_c")
                yield Button("资产负债", id="sub_d")
                yield Button("现金流", id="sub_e")
            with VerticalScroll(id="viewport"):
                yield Static("", id="content")
            yield Static("就绪。使用本机同花顺密钥直接查询。", id="status", markup=False)
            with Horizontal(id="footer"):
                yield Button("刷新当前页", id="refresh")
                yield Button("切港美股投研", id="switch_global")
                yield Button("返回工作台", id="back")

    def on_mount(self):
        self._apply_tab(self.tab, auto_load=True)

    def _clear_result(self):
        self.financial_data = self.sector_data = self.fund_data = None
        self.mcp_call_out = None
        self.query_one("#content", Static).update("")

    def _sync_controls(self):
        for tid in _TABS:
            btn = self.query_one(f"#tab_{tid}", Button)
            btn.set_class(self.tab == tid, "picked")
            btn.disabled = self.busy

        run_btn = self.query_one("#run", Button)
        inp = self.query_one("#query", Input)
        subs = [self.query_one(f"#sub_{ch}", Button) for ch in ("a", "b", "c", "d", "e")]
        inp.disabled = self.busy
        run_btn.disabled = self.busy
        self.query_one("#refresh", Button).disabled = self.busy

        if self.tab == "financials":
            inp.placeholder = "A 股代码，如 600519.SH / 300750 / 000001.SZ"
            run_btn.label = "查财务"
            labels = (
                "年报" if self.period == "annual" else "季报",
                "全三表", "利润表", "资产负债", "现金流",
            )
            picked = (
                True,
                self.stmt_filter == "all",
                self.stmt_filter == "income",
                self.stmt_filter == "balance",
                self.stmt_filter == "cashflow",
            )
        elif self.tab == "sectors":
            inp.placeholder = "代码查归属/成分（600519.SH / 000300.SH）或关键词搜标的"
            run_btn.label = "归属板块"
            labels = ("个股板块", "行业目录", "概念目录", "查成分股", "跨市场检索")
            picked = (
                self.sector_mode == "stock_sectors",
                self.sector_mode == "industry",
                self.sector_mode == "cn_concept",
                self.sector_mode == "constituents",
                self.sector_mode == "meta_search",
            )
        elif self.tab == "funds":
            run_btn.label, inp.placeholder = _FUND_MODES[self.fund_mode]
            labels = tuple(label for label, _ in _FUND_MODES.values())
            picked = tuple(mode == self.fund_mode for mode in _FUND_MODES)
        else:
            inp.placeholder = "试调参数：股票/指数代码或名称（如 600519.SH / 贵州茅台）"
            run_btn.label = "探测 MCP"
            demo_name = _MCP_DEMOS[self.demo_idx][2]
            labels = ("探测全部", f"试调:{demo_name}", "切换试调项", "导出配置", "清空输出")
            picked = (bool(self.mcp_results), bool(self.mcp_call_out), False, bool(self.mcp_exported), False)

        for btn, lbl, is_picked in zip(subs, labels, picked):
            btn.label = lbl
            btn.set_class(is_picked, "picked")
            btn.disabled = self.busy

    def _apply_tab(self, tab, auto_load=False):
        inp = self.query_one("#query", Input)
        if tab == "funds" and self.tab != "funds":
            self.stock_input, inp.value = inp.value, self.fund_input
        elif tab != "funds" and self.tab == "funds":
            self.fund_input, inp.value = inp.value, self.stock_input
        if self.tab != tab:
            self._invalidate()
            self._set_status("就绪。使用本机同花顺密钥直接查询。")
        self.tab = tab
        self._sync_controls()
        if tab == "financials":
            if self.financial_data:
                self._render_current()
            elif auto_load:
                self._load_financials()
            else:
                self.query_one("#content", Static).update(
                    Text("  输入 A 股代码后按 Enter 或点「查财务」，拉取五维指标与三大合并报表。", style=C_MUTED)
                )
        elif tab == "sectors":
            if self.sector_data:
                self._render_current()
            elif auto_load:
                self._load_sectors("stock_sectors")
            else:
                self.query_one("#content", Static).update(
                    Text("  点「个股板块」查当前标的归属，或点「行业目录 / 概念目录 / 查成分股 / 跨市场检索」。", style=C_MUTED)
                )
        elif tab == "funds":
            self._render_current()
            self._set_status(_FUND_MODES[self.fund_mode][1])
        else:
            self._render_current()
            if auto_load and self.mcp_results is None:
                self._probe_mcp()

    def _render_current(self):
        view = self.query_one("#content", Static)
        if self.tab == "financials" and self.financial_data:
            sym = self.financial_data.get("thscode", "")
            view.update(render_financials(self.financial_data, self._stock_name(sym), self.stmt_filter))
        elif self.tab == "sectors" and self.sector_data:
            kind, payload = self.sector_data
            view.update(render_sectors(kind, payload))
        elif self.tab == "funds":
            view.update(render_funds(self.fund_mode, self.fund_data) if self.fund_data is not None
                        else Text("  " + _FUND_MODES[self.fund_mode][1], style=C_MUTED))
        elif self.tab == "mcp":
            view.update(render_mcp_status(self.mcp_results, self.mcp_call_out, self.mcp_exported))

    def on_input_submitted(self, _event: Input.Submitted):
        if self.busy:
            return
        if self.tab == "financials":
            self._load_financials()
        elif self.tab == "sectors":
            raw = self.query_one("#query", Input).value.strip()
            if raw.upper().endswith(".TI") or raw.upper() in ("000300.SH", "000905.SH", "000852.SH", "000016.SH"):
                self._load_sectors("constituents")
            elif any("\u4e00" <= ch <= "\u9fff" for ch in raw):
                self._load_sectors("meta_search")
            else:
                self._load_sectors("stock_sectors")
        elif self.tab == "funds":
            self._load_funds(self.fund_mode)
        else:
            self._run_mcp_demo()

    def on_button_pressed(self, event: Button.Pressed):
        if self.closing:
            return
        bid = event.button.id
        if bid == "back":
            self.action_back()
            return
        if self.busy:
            return
        if bid == "switch_global":
            self.closing = True
            self.dismiss(("global_hub", None))
            return
        if bid == "tab_financials":
            self._apply_tab("financials", auto_load=True)
        elif bid == "tab_sectors":
            self._apply_tab("sectors", auto_load=True)
        elif bid == "tab_mcp":
            self._apply_tab("mcp", auto_load=self.mcp_results is None)
        elif bid == "tab_funds":
            self._apply_tab("funds")
        elif self.tab == "funds":
            if bid in ("run", "refresh"):
                self._load_funds(self.fund_mode)
            elif bid in ("sub_a", "sub_b", "sub_c", "sub_d", "sub_e"):
                self._load_funds(tuple(_FUND_MODES)["abcde".index(bid[-1])])
        elif bid in ("run", "refresh"):
            if self.tab == "financials":
                self._load_financials()
            elif self.tab == "sectors":
                self._load_sectors("stock_sectors" if bid == "run" else self.sector_mode)
            else:
                self._probe_mcp()
        elif self.tab == "financials":
            if bid == "sub_a":
                self.period = "quarterly" if self.period == "annual" else "annual"
                self._load_financials()
            elif bid in ("sub_b", "sub_c", "sub_d", "sub_e"):
                self.stmt_filter = {"sub_b": "all", "sub_c": "income",
                                    "sub_d": "balance", "sub_e": "cashflow"}[bid]
                self._sync_controls()
                self._render_current()
        elif self.tab == "sectors":
            mode = {"sub_a": "stock_sectors", "sub_b": "industry", "sub_c": "cn_concept",
                    "sub_d": "constituents", "sub_e": "meta_search"}.get(bid)
            if mode:
                self._load_sectors(mode)
        elif self.tab == "mcp":
            if bid == "sub_a":
                self._probe_mcp()
            elif bid == "sub_b":
                self._run_mcp_demo()
            elif bid == "sub_c":
                self.demo_idx = (self.demo_idx + 1) % len(_MCP_DEMOS)
                self._invalidate()
                self._render_current()
                self._set_status(f"已切换试调工具：{_MCP_DEMOS[self.demo_idx][2]}（{_MCP_DEMOS[self.demo_idx][1]}）")
            elif bid == "sub_d":
                self._export_mcp()
            elif bid == "sub_e":
                self.mcp_call_out = None
                self.mcp_exported = None
                self._sync_controls()
                self._render_current()
                self._set_status("已清空试调输出。")

    def action_back(self):
        if not self.closing:
            self.closing = True
            self.dismiss(None)

    def _load_financials(self):
        self._invalidate()
        try:
            key = self._resolve_key()
            code = hithink.to_thscode(self.query_one("#query", Input).value or self._default_symbol())
        except hithink.ServiceError as exc:
            self._set_status(str(exc), True)
            return
        request = self._begin(self.period, f"正在拉取 {code} 财务三表与五维指标…")
        self._worker_financials(request, key, code, self.period)

    @work(thread=True, exit_on_error=False)
    def _worker_financials(self, request, key, code, period):
        try:
            data = hithink.financial_profile(key, code, period=period, limit=4)
            if data.get("thscode") != code or data.get("period") != request.kind:
                raise hithink.ServiceError("财务报表与查询标的或口径不匹配")
            err = ""
        except hithink.ServiceError as exc:
            data, err = None, str(exc)
        except Exception:
            data, err = None, "财务接口请求异常，请检查网络或密钥权限。"
        self.app.call_from_thread(self._on_financials, request, data, err)

    def _on_financials(self, request, data, err):
        if not self._accept(request):
            return
        if data is not None:
            self.financial_data = data
            self._render_current()
            rep = (data.get("indicators") or {}).get("report", "—")
            self._done(f"已更新 {data['thscode']} {'年报' if data['period'] == 'annual' else '季报'}  ·  五维指标 {rep}")
        else:
            self._done(err, True)

    def _load_sectors(self, mode):
        self._invalidate()
        try:
            key = self._resolve_key()
        except hithink.ServiceError as exc:
            self._set_status(str(exc), True)
            return
        raw = self.query_one("#query", Input).value.strip()
        self.sector_mode = mode
        label = {"stock_sectors": "个股所属板块", "industry": "同花顺行业目录",
                 "cn_concept": "同花顺概念目录", "constituents": "指数/板块成分股",
                 "meta_search": "跨市场标的检索"}[mode]
        request = self._begin(mode, f"正在查询{label}…")
        self._worker_sectors(request, key, mode, raw or self._default_symbol())

    @work(thread=True, exit_on_error=False)
    def _worker_sectors(self, request, key, mode, raw):
        try:
            if mode == "stock_sectors":
                res = ("stock_sectors", hithink.stock_sectors(key, raw))
            elif mode in ("industry", "cn_concept"):
                items = hithink.index_catalog(key, tag=mode)
                kw = raw if (raw and not raw.upper().endswith((".SH", ".SZ", ".BJ", ".TI")) and not raw.isdigit()) else ""
                if kw:
                    items = [x for x in items if kw.lower() in (x.get("name", "") + x.get("thscode", "")).lower()]
                res = ("catalog", {"tag_label": dict(hithink.INDEX_TAGS)[mode], "items": items, "filter": kw})
            elif mode == "constituents":
                target = raw if raw.upper().endswith((".SH", ".SZ", ".TI", ".BJ")) else "000300.SH"
                res = ("constituents", hithink.index_constituents(key, target))
            else:
                res = ("meta_search", {"query": raw, "items": hithink.search_tickers(key, raw, limit=25)})
            err = ""
        except hithink.ServiceError as exc:
            res, err = None, str(exc)
        except Exception:
            res, err = None, "板块/元信息接口请求异常，请检查网络或权限。"
        self.app.call_from_thread(self._on_sectors, request, res, err)

    def _on_sectors(self, request, res, err):
        if not self._accept(request):
            return
        if res is not None:
            self.sector_data = res
            self._render_current()
            self._done("查询完成。可切换顶部子按钮浏览行业、概念、成分股或跨市场消歧。")
        else:
            self._done(err, True)

    def _load_funds(self, mode):
        self.fund_mode = mode
        self._invalidate()
        self._render_current()
        raw = self.query_one("#query", Input).value.strip()
        label, hint = _FUND_MODES[mode]
        if not raw and mode != "search":
            self._set_status(hint)
            self.query_one("#query", Input).focus()
            return
        try:
            key = self._resolve_key()
        except hithink.ServiceError as exc:
            self._set_status(str(exc), True)
            return
        request = self._begin(mode, f"正在查询{label}…")
        self._worker_funds(request, key, mode, raw)

    @work(thread=True, exit_on_error=False)
    def _worker_funds(self, request, key, mode, raw):
        try:
            result = hithink_funds.query(key, mode, raw)
            err = ""
        except hithink.ServiceError as exc:
            result, err = None, str(exc)
        except Exception:
            result, err = None, "基金或指数查询失败，请检查行情权限与网络。"
        self.app.call_from_thread(self._on_funds, request, result, err)

    def _on_funds(self, request, result, err):
        if not self._accept(request):
            return
        self.fund_data = result
        self._render_current()
        self._done(err or f"{_FUND_MODES[self.fund_mode][0]}查询完成。缺失字段显示为 —。", bool(err))

    def _probe_mcp(self):
        self.mcp_results = None
        self._invalidate()
        try:
            key = self._resolve_key()
        except hithink.ServiceError as exc:
            self._set_status(str(exc), True)
            return
        request = self._begin("probe", "正在并行握手探测 4 个同花顺官方原生 MCP 服务…")
        self._worker_mcp_probe(request, key)

    @work(thread=True, exit_on_error=False)
    def _worker_mcp_probe(self, request, key):
        try:
            results = hithink.mcp_probe_all(key)
            err = ""
        except hithink.ServiceError as exc:
            results, err = None, str(exc)
        except Exception:
            results, err = None, "MCP 探测异常，请稍后重试。"
        self.app.call_from_thread(self._on_mcp_probe, request, results, err)

    def _on_mcp_probe(self, request, results, err):
        if not self._accept(request):
            return
        if results is not None:
            self.mcp_results = results
            self._render_current()
            online = sum(1 for r in results if r["ok"])
            total = sum(len(r["tools"]) for r in results)
            self._done(f"MCP 探测完成：{online}/{len(results)} 服务在线，共 {total} 个官方工具可用。", online == 0)
        else:
            self._done(err, True)

    def _run_mcp_demo(self):
        self._invalidate()
        self._render_current()
        try:
            key = self._resolve_key()
        except hithink.ServiceError as exc:
            self._set_status(str(exc), True)
            return
        service, tool_name, title, builder = _MCP_DEMOS[self.demo_idx]
        raw = self.query_one("#query", Input).value.strip()
        args = builder(raw)
        request = self._begin(tool_name, f"正在通过 MCP 调用 fuyao-{service} → {tool_name}…")
        self._worker_mcp_call(request, key, service, tool_name, args, title)

    @work(thread=True, exit_on_error=False)
    def _worker_mcp_call(self, request, key, service, tool_name, args, title):
        try:
            res = hithink.mcp_call_tool(key, service, tool_name, args)
            err = ""
        except hithink.ServiceError as exc:
            res, err = None, str(exc)
        except Exception:
            res, err = None, "MCP 工具试调失败，请稍后重试。"
        self.app.call_from_thread(self._on_mcp_call, request, res, err, title)

    def _on_mcp_call(self, request, res, err, title):
        if not self._accept(request):
            return
        if res is not None:
            self.mcp_call_out = res
            self._render_current()
            self._done(f"MCP 试调完成：{title}（{res['tool']}）", res.get("is_error", False))
        else:
            self._done(err, True)

    def _export_mcp(self):
        try:
            dest = hithink.export_mcp_config(self.store.root)
        except OSError:
            self._set_status("导出失败，请检查工作区写入权限。", True)
            return
        self.mcp_exported = dest
        self._sync_controls()
        self._render_current()
        self._set_status(f"已安全导出 MCP 配置（使用环境变量占位符）：{dest.name}")
