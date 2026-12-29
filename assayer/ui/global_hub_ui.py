"""HK & US extended research workbench modal (yfinance):
1. Financials & Valuation (3 statements + info ratios)
2. Options Chain & Implied Volatility (US/ETF Calls/Puts, IV Skew, PCR, Max Pain)
3. Insider Transactions & Institutional Holders
4. Intraday Minute Bars (1m/5m/15m/1h) & Live WebSocket Quote Stream
"""
from textual import work
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Input, Static

from ..market import global_market as gm
from ..market import global_research as gr
from .research_query import ResearchHub
from .global_views import (
    _FIN_PERIODS, render_global_financials, render_global_holders, render_global_options,
    render_intraday_and_live,
)

_STMT_FILTERS = (("all", "全部三表"), ("income", "利润表"), ("balance", "资产负债"), ("cashflow", "现金流"))


class GlobalHub(ResearchHub):
    """Dark-terminal research modal for HK/US financials, options/IV, holders/insiders, intraday & WebSocket."""

    BINDINGS = [("escape", "back", "返回")]
    CSS = """
    GlobalHub { align: center middle; background: #030508 82%; }
    GlobalHub #panel {
        width: 100; max-width: 100%; height: 36; max-height: 100%;
        background: #0c131a; border: solid #4b5f75; padding: 0 1; color: #d5e1ed;
    }
    GlobalHub #head { height: 1; color: #9be9d2; text-style: bold; }
    GlobalHub #subhead { height: 1; color: #889cb0; }
    GlobalHub #tabs { height: 2; margin-top: 1; }
    GlobalHub #toolbar { height: 3; margin-top: 1; }
    GlobalHub #controls { height: 3; padding: 1 0 0 0; }
    GlobalHub Button {
        width: 1fr; min-width: 8; height: 1; border: none; padding: 0;
        background: #1c2936; color: #d5e1ed; text-style: none; margin-right: 1;
    }
    GlobalHub #toolbar Button { height: 3; width: 14; content-align: center middle; }
    GlobalHub Button.picked { background: #233d38; color: #b6ecde; text-style: bold; }
    GlobalHub Button.primary { background: #9be9d2; color: #071312; text-style: bold; }
    GlobalHub Button:focus, GlobalHub Button:hover { tint: #7ea6ff 26%; text-style: underline; }
    GlobalHub Button:disabled { opacity: 35%; }
    GlobalHub Input {
        width: 1fr; height: 3; background: #101b26; border: solid #2e4054;
        padding: 0 1; margin-right: 1; color: #e6eef6;
    }
    GlobalHub Input:focus { border: solid #91d6c5; }
    GlobalHub #viewport {
        height: 1fr; margin-top: 1; background: #101923; border: solid #223142;
        padding: 1 1;
    }
    GlobalHub #body { width: 100%; color: #d5e1ed; }
    GlobalHub #status { height: 1; color: #9be9d2; margin-top: 1; }
    GlobalHub #status.error { color: #ffad92; }
    """

    def __init__(self, store, *, symbol=None, initial_tab="fin", ticker_factory=None, intraday_fetcher=None):
        super().__init__()
        self.store = store
        self.ticker_factory = ticker_factory
        self.intraday_fetcher = intraday_fetcher
        self.tab = initial_tab
        self.fin_period = "annual"
        self.stmt_filter = "all"
        self.busy = False
        self.closing = False
        self.fin_cache = None
        self.opt_cache = None
        self.live_quotes: dict[str, dict] = {}
        self.stream: gr.GlobalQuoteStream | None = None
        self.stream_running = False
        self.stream_status = ""
        initial = symbol or (store.market if gm.is_global_stock(store.market) else "NVDA")
        item = gm.normalize_global(initial)
        self.default_symbol = item.yf_symbol
        if gm.normalize_global(item.yf_symbol).code != item.code:
            self.default_symbol += ".US"

    def compose(self):
        with Vertical(id="panel"):
            yield Static("港美股深度投研中心   /   财务估值 · 期权链IV · 内部人机构 · 盘中实时", id="head")
            yield Static("yfinance 扩展能力对齐面板   ·   支持恒生指数与纳指100成分股实时查询与分钟线回测",
                         id="subhead", markup=False)
            with Horizontal(id="tabs"):
                yield Button("1 财务三表与估值", id="tab_fin")
                yield Button("2 期权链与隐含波动", id="tab_opt")
                yield Button("3 内部人与机构持仓", id="tab_hold")
                yield Button("4 盘中分钟线与实时", id="tab_live")
            with Horizontal(id="toolbar"):
                yield Input(value=self.default_symbol, id="query",
                            placeholder="输入港美股代码（如 NVDA、AAPL、MSFT、0700.HK、9988）按 Enter 查询")
                yield Button("立即查询", id="go", classes="primary")
            with VerticalScroll(id="viewport"):
                yield Static("正在加载港美股深度数据…", id="body", markup=False)
            yield Static("", id="status", markup=False)
            with Horizontal(id="controls"):
                yield Button("周期: 年报", id="act1")
                yield Button("视图: 全部三表", id="act2")
                yield Button("切A股投研", id="switch_cn")
                yield Button("返回工作台", id="back")

    def on_mount(self):
        self._sync_controls()
        self._load_current_tab()

    def on_unmount(self):
        self._stop_stream()

    def _stop_stream(self):
        if self.stream is not None:
            self.stream.stop()
            self.stream = None
        self.stream_running = False

    def _set_body(self, renderable):
        self.query_one("#body", Static).update(renderable)
        self.query_one("#viewport", VerticalScroll).scroll_home(animate=False)

    def _query_raw(self):
        return self.query_one("#query", Input).value.strip() or self.default_symbol

    def _sync_controls(self):
        for tid in ("fin", "opt", "hold", "live"):
            btn = self.query_one(f"#tab_{tid}", Button)
            btn.set_class(self.tab == tid, "picked")
            btn.disabled = self.busy

        act1 = self.query_one("#act1", Button)
        act2 = self.query_one("#act2", Button)
        if self.tab == "fin":
            act1.label = f"口径: {dict(_FIN_PERIODS)[self.fin_period]}"
            act2.label = f"报表: {dict(_STMT_FILTERS)[self.stmt_filter]}"
        elif self.tab == "opt":
            act1.label = "下一到期日"
            act2.label = "查 NVDA 示例"
        elif self.tab == "hold":
            act1.label = "刷新持仓明细"
            act2.label = "查 NVDA 示例"
        else:
            act1.label = "刷新分钟线"
            act2.label = "停止实时流" if self.stream_running else "WebSocket 实时"

        for bid in ("go", "act1", "act2", "switch_cn"):
            self.query_one(f"#{bid}", Button).disabled = self.busy
        self.query_one("#query", Input).disabled = self.busy

    def on_input_submitted(self, _event: Input.Submitted):
        if not self.busy:
            self._load_current_tab()

    def on_button_pressed(self, event: Button.Pressed):
        if self.closing:
            return
        bid = event.button.id
        if bid == "back":
            self.action_back()
            return
        if self.busy:
            return
        if bid == "switch_cn":
            self._stop_stream()
            self.closing = True
            self.dismiss(("hithink_hub", None))
            return
        if bid.startswith("tab_"):
            new_tab = bid[4:]
            if new_tab != "live":
                self._stop_stream()
            self.tab = new_tab
            self._sync_controls()
            self._load_current_tab()
            return
        if bid == "go":
            self._load_current_tab()
            return
        if bid == "act1":
            if self.tab == "fin":
                keys = [k for k, _ in _FIN_PERIODS]
                self.fin_period = keys[(keys.index(self.fin_period) + 1) % len(keys)]
                self._sync_controls()
                self._load_current_tab()
            elif self.tab == "opt":
                if self.opt_cache and self.opt_cache.get("expiries"):
                    exps = self.opt_cache["expiries"]
                    next_idx = (exps.index(self.opt_cache["selected_expiry"]) + 1) % len(exps)
                    self._load_current_tab(expiry=exps[next_idx])
                else:
                    self._load_current_tab()
            elif self.tab == "hold":
                self._load_current_tab()
            else:
                self._download_intraday()
        elif bid == "act2":
            if self.tab == "fin":
                keys = [k for k, _ in _STMT_FILTERS]
                self.stmt_filter = keys[(keys.index(self.stmt_filter) + 1) % len(keys)]
                self._sync_controls()
                if self.fin_cache:
                    self._set_body(render_global_financials(self.fin_cache, self.stmt_filter))
            elif self.tab in ("opt", "hold"):
                self.query_one("#query", Input).value = "NVDA"
                self._load_current_tab()
            else:
                if self.stream_running:
                    self._stop_stream()
                    self.stream_status = "已手动停止 WebSocket 实时监听。"
                    self._sync_controls()
                    self._render_live_view()
                else:
                    self._start_stream()

    def action_back(self):
        if not self.closing:
            self._stop_stream()
            self.closing = True
            self.dismiss(None)

    def _clear_result(self):
        self.fin_cache = self.opt_cache = None
        self.live_quotes.clear()
        self._stop_stream()
        self.stream_status = ""
        self._set_body("")

    def _load_current_tab(self, expiry=None):
        self._invalidate()
        try:
            item = gm.normalize_global(self._query_raw())
        except ValueError as exc:
            self._set_status(str(exc), True)
            return
        if self.tab == "live":
            self._load_live_snapshot(item)
            return
        symbol = item.yf_symbol
        if self.tab == "fin":
            kind = self.fin_period
            label = "财务三表与估值"
        elif self.tab == "opt":
            kind = expiry or ""
            label = "期权链与隐含波动率"
        else:
            kind = "hold"
            label = "机构持仓与内部人交易"
        request = self._begin(kind, f"正在查询 {symbol} {label}…")
        self._worker_research(request, item)

    @work(thread=True, exit_on_error=False)
    def _worker_research(self, request, item):
        try:
            if request.tab == "fin":
                data = gr.fetch_global_financials(item.code, period=request.kind, ticker_factory=self.ticker_factory)
            elif request.tab == "opt":
                data = gr.fetch_global_options(item.code, expiry=request.kind or None, ticker_factory=self.ticker_factory)
            else:
                data = gr.fetch_global_holders(item.code, ticker_factory=self.ticker_factory)
            if (data.get("yf_symbol") != item.yf_symbol or data.get("code") != item.code
                    or request.tab == "fin" and data.get("period") != request.kind
                    or request.tab == "opt" and request.kind and data.get("selected_expiry") != request.kind):
                raise ValueError("返回的标的或查询期间与请求不一致。")
            err = ""
        except ValueError as exc:
            data, err = None, str(exc)
        except Exception:
            data, err = None, "投研查询失败，请检查网络连接。"
        self.app.call_from_thread(self._done_research, request, data, err)

    def _done_research(self, request, data, err):
        if not self._accept(request):
            return
        if err or data is None:
            self._done(err or "查询失败", True)
            return
        symbol = data["yf_symbol"]
        if request.tab == "fin":
            self.fin_cache = data
            self._set_body(render_global_financials(data, self.stmt_filter))
            self._done(f"已加载 {symbol} 估值与财务三表。")
        elif request.tab == "opt":
            self.opt_cache = data
            self._set_body(render_global_options(data))
            if data.get("note"):
                self._done(f"{symbol} 暂无可用期权链。", True)
            else:
                self._done(f"已加载 {symbol} {data['selected_expiry']} 期权链（点「下一到期日」切换）。")
        else:
            self._set_body(render_global_holders(data))
            self._done(f"已加载 {symbol} 持股结构与 Form 4 交易记录。")

    def _watchlist(self, active_yf):
        return list(dict.fromkeys([active_yf, *gr.DEFAULT_STREAM_WATCHLIST]))[:7]

    def _render_live_view(self):
        try:
            item = gm.normalize_global(self._query_raw())
        except ValueError:
            item = gm.normalize_global(self.default_symbol)
        feeds = gm.global_metadata(self.store.root, item.code)
        self._set_body(render_intraday_and_live(item, feeds, self.live_quotes, self.stream_running, self.stream_status))

    def _load_live_snapshot(self, item):
        self._render_live_view()
        watch = self._watchlist(item.yf_symbol)
        feeds = gm.global_metadata(self.store.root, item.code)
        missing_iv = [iv for iv in gm.GLOBAL_NATIVE_INTRADAY if iv not in feeds]
        if missing_iv:
            message = f"正在自动补齐 {item.yf_symbol} 盘中分钟线（{'/'.join(missing_iv)}）并加载实时快照…"
        else:
            message = f"正在加载 {len(watch)} 只标的实时快照…"
        self._worker_snapshot(self._begin("snapshot", message), item.code, watch, tuple(missing_iv))

    @work(thread=True, exit_on_error=False)
    def _worker_snapshot(self, request, code, watch, missing_iv):
        auto_item = None
        if missing_iv:
            try:
                auto_item, _ = gm.import_global_intraday(
                    self.store.root, code, intervals=missing_iv, fetcher=self.intraday_fetcher
                )
            except Exception:
                auto_item = None
        try:
            quotes = gr.fetch_live_snapshot(watch, ticker_factory=self.ticker_factory)
            err = ""
        except Exception:
            quotes, err = {}, "快照获取失败，请检查网络连接。"
        self.app.call_from_thread(self._done_snapshot, request, auto_item, quotes, err)

    def _done_snapshot(self, request, auto_item, quotes, err):
        if not self._accept(request):
            return
        if auto_item is not None:
            self.store.register_global(auto_item)
        self.live_quotes = quotes
        self._render_live_view()
        item = gm.normalize_global(self._query_raw())
        feeds = gm.global_metadata(self.store.root, item.code)
        if not err and item.yf_symbol not in quotes:
            err = f"{item.yf_symbol} 实时快照不可用。"
        if not err and any(iv not in feeds for iv in gm.GLOBAL_NATIVE_INTRADAY):
            err = f"{item.yf_symbol} 盘中分钟线尚未全部加载。"
        self._done(err or f"{item.yf_symbol} 分钟线与快照已就绪。", bool(err))

    def _download_intraday(self):
        self._invalidate()
        raw = self._query_raw()
        try:
            item = gm.normalize_global(raw)
        except ValueError as exc:
            self._set_status(str(exc), True)
            return
        request = self._begin("minutes", f"正在拉取 {item.yf_symbol} 盘中 1m/5m/15m/1h 前复权分钟线…")
        self._worker_intraday(request, item.code)

    @work(thread=True, exit_on_error=False)
    def _worker_intraday(self, request, code):
        try:
            item, res = gm.import_global_intraday(self.store.root, code, fetcher=self.intraday_fetcher)
            err = ""
        except ValueError as exc:
            item, res, err = None, {}, str(exc)
        except Exception:
            item, res, err = None, {}, "拉取盘中分钟线失败，请检查网络。"
        self.app.call_from_thread(self._done_intraday, request, item, res, err)

    def _done_intraday(self, request, item, res, err):
        if not self._accept(request):
            return
        if err or item is None:
            self._done(err or "下载失败", True)
            return
        self.store.register_global(item)
        self._render_live_view()
        summary = " / ".join(f"{iv}({m['count']})" for iv, m in res.items())
        warning = gm.intraday_warning(res)
        self._done(f"已入库 {item.yf_symbol} 分钟线：{summary}。{warning}", bool(warning))

    def _start_stream(self):
        try:
            item = gm.normalize_global(self._query_raw())
        except ValueError as exc:
            self._set_status(str(exc), True)
            return
        watch = self._watchlist(item.yf_symbol)
        self._stop_stream()
        request = self._begin("stream", "正在连接实时行情…", busy=False)
        self.stream_running = True
        self.stream_status = f"正在连接 Yahoo Finance WebSocket（订阅 {', '.join(watch)}）…"
        self._sync_controls()
        self._render_live_view()

        def on_tick(tick):
            if not self.closing and self.is_mounted:
                self.app.call_from_thread(self._apply_tick, request, tick)

        def on_status(msg):
            if not self.closing and self.is_mounted:
                self.app.call_from_thread(self._apply_stream_status, request, msg)

        self.stream = gr.GlobalQuoteStream(watch, on_tick=on_tick, on_status=on_status)
        self.stream.start()

    def _apply_tick(self, request, tick):
        if not self._accept(request) or not self.stream_running:
            return
        sym = tick.get("symbol")
        if sym not in self._watchlist(gm.normalize_global(self._query_raw()).yf_symbol):
            return
        prev = self.live_quotes.get(sym, {})
        merged = {**prev, **{k: v for k, v in tick.items() if v is not None}}
        self.live_quotes[sym] = merged
        if self.tab == "live":
            self._render_live_view()

    def _apply_stream_status(self, request, msg):
        if not self._accept(request) or not self.stream_running:
            return
        self.stream_status = msg
        if "断开" in msg or "缺少" in msg:
            self.stream_running = False
            self._sync_controls()
        if self.tab == "live":
            self._render_live_view()
        self._set_status(msg)
