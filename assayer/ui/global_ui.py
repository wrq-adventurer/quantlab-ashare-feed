"""HK & US Equities / ETFs selector and yfinance importer modal."""
from threading import Event
from textual import work
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Static

from ..market import global_market as gm

_FILTERS = (
    ("all", "全部"),
    ("HK", "恒生指数"),
    ("US", "纳指100"),
    ("local", "已下载"),
)
_PERIODS = (("2y", "近 2 年"), ("5y", "近 5 年"), ("10y", "近 10 年"))


class GlobalMarketModal(ModalScreen):
    """Dark-terminal modal to browse, download via yfinance, and switch to HK/US equities."""

    BINDINGS = [("escape", "back", "返回")]
    CSS = """
    GlobalMarketModal { align: center middle; background: #030508 82%; }
    GlobalMarketModal #panel {
        width: 96; max-width: 100%; height: 34; max-height: 100%;
        background: #0c131a; border: solid #4b5f75; padding: 0 1; color: #d5e1ed;
    }
    GlobalMarketModal #head { height: 1; color: #9be9d2; text-style: bold; }
    GlobalMarketModal #subhead { height: 1; color: #889cb0; }
    GlobalMarketModal #filters { height: 2; margin-top: 1; }
    GlobalMarketModal #searchbar { height: 3; margin-top: 1; }
    GlobalMarketModal #controls { height: 3; padding: 1 0 0 0; }
    GlobalMarketModal Button {
        width: 1fr; min-width: 8; height: 1; border: none; padding: 0;
        background: #1c2936; color: #d5e1ed; text-style: none; margin-right: 1;
    }
    GlobalMarketModal #searchbar Button { height: 3; width: 15; content-align: center middle; }
    GlobalMarketModal Button.picked { background: #233d38; color: #b6ecde; text-style: bold; }
    GlobalMarketModal Button.primary { background: #9be9d2; color: #071312; text-style: bold; }
    GlobalMarketModal Button:focus, GlobalMarketModal Button:hover { tint: #7ea6ff 26%; text-style: underline; }
    GlobalMarketModal Button:disabled { opacity: 35%; }
    GlobalMarketModal Input {
        width: 1fr; height: 3; background: #101b26; border: solid #2e4054;
        padding: 0 1; margin-right: 1; color: #e6eef6;
    }
    GlobalMarketModal Input:focus { border: solid #91d6c5; }
    GlobalMarketModal DataTable {
        height: 1fr; margin-top: 1; background: #101923; border: solid #223142;
        color: #d5e1ed;
    }
    GlobalMarketModal DataTable > .datatable--header {
        background: #15212e; color: #9be9d2; text-style: bold;
    }
    GlobalMarketModal DataTable > .datatable--cursor {
        background: #233d38; color: #e6eef6; text-style: bold;
    }
    GlobalMarketModal #status { height: 1; color: #9be9d2; margin-top: 1; }
    GlobalMarketModal #status.error { color: #ffad92; }
    """

    def __init__(self, store, *, fetcher=None):
        super().__init__()
        self.store = store
        self.fetcher = fetcher
        self.region_filter = "all"
        self.period = "5y"
        self.busy = False
        self.closing = False
        self.cancel_batch = Event()
        self.row_codes: list[str] = []

    def compose(self):
        with Vertical(id="panel"):
            yield Static("港美股行情中心   /   恒生指数 95 成分股 · 纳斯达克100 成分股   ·   yfinance 前复权", id="head")
            yield Static("全部 95 只恒生指数 + 101 只纳斯达克100 成分股已预置本地并支持每日启动自动增量更新",
                         id="subhead", markup=False)
            with Horizontal(id="filters"):
                for fid, label in _FILTERS:
                    yield Button(label, id=f"flt_{fid}")
            with Horizontal(id="searchbar"):
                yield Input(id="symbol", placeholder="输入任意港美股代码（如 0700.HK、9988、NVDA、AAPL、ASML）按 Enter 拉取")
                yield Button("下载并选用", id="download", classes="primary")
            yield DataTable(id="table", cursor_type="row", zebra_stripes=False)
            yield Static("点击任意本地标的即可直接选用回测（按 K 看 35 项指标、按 R 回测）；也可输入任意新代码临时拉取。",
                         id="status", markup=False)
            with Horizontal(id="controls"):
                yield Button("周期: 近 5 年", id="cycle_period")
                yield Button("直接选用", id="use_local")
                yield Button("深度投研·期权", id="open_hub")
                yield Button("立即增量同步全部", id="batch_sync")
                yield Button("返回工作台", id="back")

    def on_mount(self):
        table = self.query_one("#table", DataTable)
        table.add_columns("代码", "标的简称", "市场", "币种", "本地状态", "最新收盘")
        self._sync_ui()
        self._populate()
        self.query_one("#symbol", Input).focus()

    def _set_status(self, text, error=False):
        st = self.query_one("#status", Static)
        st.update(text)
        st.set_class(error, "error")

    def _catalog_items(self):
        installed = gm.list_installed_global(self.store.root)
        items = list(gm.CURATED_GLOBAL)
        known = {it.code for it in items}
        for code, (item, _meta) in installed.items():
            if code not in known:
                items.insert(0, item)
        raw = self.query_one("#symbol", Input).value.strip()
        q = raw.lower()
        try:
            exact = gm.normalize_global(raw).code if raw else None
        except ValueError:
            exact = None
        out = []
        for it in items:
            if self.region_filter == "local" and it.code not in installed:
                continue
            if self.region_filter in ("HK", "US") and (it.region != self.region_filter or it.code not in known):
                continue
            if q and it.code != exact and not any(q in field.lower() for field in (it.yf_symbol, it.name, it.board)):
                continue
            out.append((it, installed.get(it.code, (None, None))[1]))
        out.sort(key=lambda pair: (pair[0].code != exact, pair[1] is None))
        return out

    def _populate(self):
        table = self.query_one("#table", DataTable)
        table.clear()
        self.row_codes.clear()
        for it, meta in self._catalog_items():
            self.row_codes.append(it.code)
            if meta:
                active = "使用中" if self.store.market == it.code else f"本地 {meta['start'][2:]}→{meta['end'][2:]}"
                last_c = meta.get("last_close_cents")
                close_str = f"{last_c / 100:,.2f}" if isinstance(last_c, int) else "—"
            else:
                active = "未下载（免费拉取）"
                close_str = "—"
            table.add_row(it.yf_symbol, it.name, it.board, it.currency, active, close_str, key=it.code)

    def _selected_code(self):
        table = self.query_one("#table", DataTable)
        if not self.row_codes or table.cursor_row is None:
            return None
        idx = table.cursor_row
        return self.row_codes[idx] if 0 <= idx < len(self.row_codes) else None

    def _target_item(self):
        typed = self.query_one("#symbol", Input).value.strip()
        if not typed:
            code = self._selected_code()
            if not code:
                raise ValueError("请选择标的或输入完整代码。")
            return gm.normalize_global(code)
        item = gm.normalize_global(typed)
        if self.row_codes and item.code not in self.row_codes and not typed.upper().endswith(".US"):
            raise ValueError("搜索结果与输入代码不同，请直接选择列表中的标的，或输入带 .US 后缀的美股代码。")
        return item

    def _sync_ui(self):
        installed = gm.list_installed_global(self.store.root)
        counts = {
            "all": len(gm.CURATED_GLOBAL) + sum(1 for c in installed if c not in gm.CURATED_MAP),
            "HK": len(gm.HSI_CONSTITUENTS),
            "US": len(gm.NDX_CONSTITUENTS),
            "local": len(installed),
        }
        for fid, label in _FILTERS:
            btn = self.query_one(f"#flt_{fid}", Button)
            btn.label = f"{label}({counts[fid]})"
            btn.set_class(self.region_filter == fid, "picked")
            btn.disabled = self.busy
        p_label = dict(_PERIODS)[self.period]
        self.query_one("#cycle_period", Button).label = f"周期: {p_label}"
        batch_btn = self.query_one("#batch_sync", Button)
        if self.region_filter == "US":
            batch_btn.label = f"同步纳指({counts['US']})"
        elif self.region_filter == "HK":
            batch_btn.label = f"同步恒指({counts['HK']})"
        else:
            batch_btn.label = f"立即增量同步({counts['all']})"
        for bid in ("download", "cycle_period", "use_local", "open_hub", "batch_sync"):
            self.query_one(f"#{bid}", Button).disabled = self.busy
        self.query_one("#symbol", Input).disabled = self.busy

    def on_input_changed(self, _event: Input.Changed):
        if not self.closing:
            self._populate()

    def on_input_submitted(self, _event: Input.Submitted):
        if not self.busy:
            self._start_download(select_after=True)

    def on_data_table_row_selected(self, event: DataTable.RowSelected):
        if self.busy or not event.row_key:
            return
        code = str(event.row_key.value)
        if code in self.store.global_stocks:
            self.closing = True
            self.dismiss(("select", code))
        else:
            self._start_download(select_after=True, explicit=code)

    def on_button_pressed(self, event: Button.Pressed):
        if self.closing:
            return
        bid = event.button.id
        if bid == "back":
            self.action_back()
            return
        if self.busy:
            return
        if bid.startswith("flt_"):
            self.region_filter = bid[4:]
            self._sync_ui()
            self._populate()
        elif bid == "cycle_period":
            keys = [k for k, _ in _PERIODS]
            self.period = keys[(keys.index(self.period) + 1) % len(keys)]
            self._sync_ui()
            self._set_status(f"拉取窗口已切换为：{dict(_PERIODS)[self.period]}前复权日线。")
        elif bid == "download":
            self._start_download(select_after=True)
        elif bid == "open_hub":
            try:
                sym = self._target_item().code
            except ValueError as exc:
                self._set_status(str(exc), True)
                return
            self.closing = True
            self.dismiss(("hub", sym))
        elif bid == "batch_sync":
            self._start_batch()
        elif bid == "use_local":
            try:
                code = self._target_item().code
            except ValueError as exc:
                self._set_status(str(exc), True)
                return
            if code in self.row_codes and code in self.store.global_stocks:
                self.closing = True
                self.dismiss(("select", code))
            else:
                self._set_status("所选标的尚未下载到本地，请先点「下载并选用」。", True)

    def action_back(self):
        if self.busy:
            self.cancel_batch.set()
            self._set_status("正在停止批量拉取，请稍候…")
            return
        if not self.closing:
            self.closing = True
            self.dismiss(None)

    def _start_batch(self):
        region = self.region_filter if self.region_filter in ("HK", "US") else None
        title = {"US": "纳指100 日线", "HK": "恒生指数日线", None: "全部港美股"}[region]
        self.cancel_batch.clear()
        self.busy = True
        self._sync_ui()
        self._set_status(f"正在同步{title}（按 Esc 可随时停止）…")
        self._worker_sync_all(self.period, region, title)

    @work(thread=True, exit_on_error=False)
    def _worker_sync_all(self, period, region, title):
        def progress(msg, _done, _total):
            if not self.closing and self.is_mounted:
                self.app.call_from_thread(self._set_status, f"{title}：{msg}（Esc 停止）")
        try:
            result = gm.sync_all_global(
                self.store.root, period=period, force=True, index_region=region,
                progress=progress, stop=self.cancel_batch,
            )
            saved = result.saved
            msg = result.message or "行情已覆盖最近完整交易时段，无需下载。"
            error = not result.complete
        except Exception:
            saved, msg, error = [], "港美股同步失败，请检查网络与本地行情后重试。", True
        self.app.call_from_thread(self._finish_sync_all, saved, msg, error)

    def _finish_sync_all(self, saved, msg, error):
        if self.closing or not self.is_mounted:
            return
        self.busy = False
        for item, meta in saved:
            self.store.register_global(item, meta)
        self._sync_ui()
        self._populate()
        self._set_status(msg, error)

    def _start_download(self, *, select_after=True, explicit=None):
        try:
            item = gm.normalize_global(explicit) if explicit else self._target_item()
        except ValueError as exc:
            self._set_status(str(exc), True)
            return
        self.busy = True
        self._sync_ui()
        self._set_status(f"正在通过 yfinance 拉取 {item.name}（{item.yf_symbol}）{dict(_PERIODS)[self.period]}前复权日线…")
        self._worker_download(item.code, self.period, select_after)

    @work(thread=True, exit_on_error=False)
    def _worker_download(self, code, period, select_after):
        try:
            item, meta = gm.import_global_stock(self.store.root, code, period=period, fetcher=self.fetcher)
            err = ""
            if self.fetcher is None:
                try:
                    _, intervals = gm.import_global_intraday(self.store.root, item.code)
                except Exception:
                    intervals = {}
                err = gm.intraday_warning(intervals)
        except ValueError as exc:
            item, meta, err = None, None, str(exc)
        except Exception:
            item, meta, err = None, None, "Yahoo Finance 下载失败，请检查网络连接后重试。"
        self.app.call_from_thread(self._finish_download, item, meta, err, select_after)

    def _finish_download(self, item, meta, err, select_after):
        if self.closing or not self.is_mounted:
            return
        self.busy = False
        if item is None:
            self._sync_ui()
            self._set_status(err or "下载失败", True)
            return
        self.store.register_global(item, meta)
        if err:
            self._sync_ui()
            self._populate()
            self._set_status(f"{item.yf_symbol} 日线已更新。{err}可选用本地日线。", True)
            return
        if select_after:
            self.closing = True
            self.dismiss(("select", item.code))
            return
        self._sync_ui()
        self._populate()
        self._set_status(f"已更新 {item.name}（{item.yf_symbol}）：{meta['count']} 根日线（{meta['start']} → {meta['end']}）。")
