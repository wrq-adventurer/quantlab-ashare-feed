"""File-backed strategy configurations, run summaries and exact local replays."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict
from datetime import datetime
import gzip
import json
from pathlib import Path
from uuid import uuid4
import zipfile

from .. import ROOT
from ..market.adjust import (
    DEFAULT_MODE, has_adjustments, installed as adj_installed, label as adj_label, normalize_mode,
    stock_events,
)
from ..strategy.ledger_tape import AssistantTape
from ..market.bulk import PACK, installed, market_snapshot
from ..core.file_io import atomic_path, read_json, write_json
from ..market.global_market import (
    global_candles, global_currency, global_metadata, is_global_stock, list_installed_global,
    to_yf_symbol,
)
from .player import SPEEDS
from ..strategy.results import Result, TEMPLATES
from ..market.series import CN, Span, cn_candles, cn_metadata
from ..market.stocks import Stock, is_stock, read_directory
from ..strategy.tape import StrategySpec, equity_dataset, market_file_digests


def read_spec(path):
    path = Path(path)
    if path.suffix.lower() != ".json" or not path.is_file():
        raise ValueError("请选择本机的 .json 配置文件")
    if path.stat().st_size > 16384:
        raise ValueError("配置文件不能超过 16 KB")
    try:
        data = read_json(path)
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("请检查 JSON 格式和 UTF-8 编码") from None
    if not isinstance(data, dict) or set(data) != {"name", "fast", "slow"}:
        raise ValueError("配置中应包含且只包含 name、fast、slow")
    return StrategySpec(**data)


def load_frames(root, result):
    path = root / "runs" / (result.key + ".json.gz")
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        raw = json.load(stream)
    tape = AssistantTape.from_snapshot(raw)
    if Result.measure(tape, result.created, result.key) != result:
        raise ValueError("策略回放与实验摘要不一致")
    return tape


class Workspace:
    def __init__(self, root=ROOT):
        self.root = Path(root)
        self.specs = []
        self.all_runs = []
        self.catalog = {}
        self.errors = []
        self.spans = {}
        self.favorites = set()
        self.feeds = {}
        self.global_stocks = {}
        self._reference = (None, None)
        self._load_ashares()
        for item, daily_meta in list_installed_global(self.root).values():
            self.register_global(item, daily_meta)
        if not self.catalog:
            self.catalog["sh600519"] = []
        self.market = next(iter(self.catalog))
        self.speed = SPEEDS.index(4)
        self.warmup = False
        self.adjust = DEFAULT_MODE
        self._load_library()
        self._load_preferences()

    def _load_ashares(self):
        try:
            self.stocks, self.directory_date = read_directory(self.root)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.stocks = {k: Stock(k, v) for k, v in CN.items()}
            self.directory_date = ""
            self.errors.append("股票名录，按 S 后 Ctrl+R 重试")
        examples = (self.root / PACK).with_name("examples.json")
        sample_data = None
        try:
            with market_snapshot(self.root):
                packed_stocks, self.pack = installed(self.root)
                if self.pack and examples.is_file():
                    try:
                        sample_data = examples.read_bytes()
                    except OSError:
                        self.errors.append("全市场示例")
        except (OSError, ValueError, TypeError, KeyError, AttributeError, zipfile.BadZipFile):
            packed_stocks, self.pack = {}, {}
            self.errors.append("全市场日线包，请按 U 重新导入")
        if self.pack and self.pack["date"] >= self.directory_date:
            self.stocks, self.directory_date = packed_stocks.copy(), self.pack["date"]
        self._load_local_stocks()
        if self.pack:
            stocks = self.pack["feeds"]
            for code in dict.fromkeys([*CN, *sorted(stocks, key=lambda k: k[2:])]):
                if code in stocks:
                    self.stocks.setdefault(code, packed_stocks[code])
                    self.feeds.setdefault(code, {})["1d"] = stocks[code]
                    self.catalog.setdefault(code, [])
            if sample_data is not None:
                try:
                    for code, items in json.loads(sample_data).items():
                        if code in stocks:
                            self.catalog[code] = [Result.decode(r, self.root) for r in items if r["market"] == code]
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    self.errors.append("全市场示例")

    def _load_local_stocks(self):
        directory = self.root / "market" / "cn"
        for code in CN:
            if not (directory / f"{code}-examples.json").exists():
                continue
            try:
                for period in ("1m", "5m", "1d"):
                    next(cn_candles(self.root, code, period))
                self.feeds[code] = cn_metadata(self.root, code)
                self.catalog.setdefault(code, [])
                rows = read_json(directory / f"{code}-examples.json")
                sample = [Result.decode(r, self.root) for r in rows]
                if len(sample) == len(TEMPLATES) and all(r.market == code and r.span == Span("1d") for r in sample):
                    self.catalog[code] = sample
            except (OSError, ValueError, TypeError, KeyError, StopIteration):
                if code not in self.feeds:
                    self.errors.append(code + " 行情校验失败")
        for path in sorted((self.root / "market/cn/imports").glob("*/manifest.json")):
            code = path.parent.name
            if is_stock(code) and code not in self.feeds:
                try:
                    self.register_stock(code)
                except (OSError, ValueError, TypeError, KeyError, StopIteration, AttributeError):
                    self.errors.append(code + " 行情校验失败")

    def _load_library(self):
        for path in sorted((self.root / "strategies").glob("*.json"), reverse=True):
            try:
                self.specs.append(read_spec(path))
            except (OSError, ValueError):
                self.errors.append(path.name)
        self.specs.extend(TEMPLATES)
        for path in sorted((self.root / "runs").glob("*.json"), reverse=True):
            try:
                row = Result.decode(read_json(path), self.root)
                if not row.key or path.stem != row.key:
                    raise ValueError("无效的实验编号")
                self.all_runs.append(row)
            except (OSError, ValueError, KeyError, TypeError):
                self.errors.append(path.name)

    def _load_preferences(self):
        saved = self.root / "favorites.json"
        if saved.exists():
            try:
                codes = read_json(saved)
                if not isinstance(codes, list) or not all(is_stock(k) for k in codes):
                    raise ValueError
                self.favorites = set(codes)
            except (OSError, ValueError):
                self.errors.append("favorites.json")
        settings = self.root / "settings.json"
        if settings.exists():
            try:
                config = read_json(settings)
                speed = SPEEDS.index(config["speed"])
                warmup = config["warmup"] is True
                adjust = normalize_mode(config.get("adjust", DEFAULT_MODE))
                spans = {}
                for market, values in config.get("spans", {}).items():
                    if market in self.catalog:
                        spans[market] = Span(**values).validate(market, self.root)
                choice = config.get("market", self.market)
                if choice in self.catalog:
                    self.market = choice
                else:
                    self.errors.append("行情来源不可用")
                self.speed, self.warmup, self.adjust, self.spans = speed, warmup, adjust, spans
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                self.errors.append(settings.name)

    def register_stock(self, code):
        feeds = cn_metadata(self.root, code)
        daily = feeds["1d"]
        for period, meta in feeds.items():
            if meta["code"] != code or meta["period"] != period or not meta["count"]:
                raise ValueError("行情清单与股票不一致")
            next(cn_candles(self.root, code, period))
        self.stocks.setdefault(code, Stock(code, daily.get("name", code.upper())))
        self.feeds[code] = feeds
        self.catalog.setdefault(code, [])

    def register_global(self, item, daily_meta=None):
        self.global_stocks[item.code] = item
        feeds = global_metadata(self.root, item.code)
        if not feeds and daily_meta:
            feeds = {"1d": daily_meta}
        self.feeds[item.code] = feeds
        self.catalog.setdefault(item.code, [])

    def toggle_favorite(self, code):
        if code not in self.stocks:
            raise ValueError("该股票不在当前名录")
        codes = self.favorites ^ {code}
        write_json(self.root / "favorites.json", sorted(codes))
        self.favorites = codes

    def recent_bars(self, code):
        if is_global_stock(code):
            return list(global_candles(self.root, code, "1d", tail=60))
        with market_snapshot(self.root):
            return list(cn_candles(self.root, code, "1d", tail=60, adjust=self.adjust))[-60:]

    @property
    def adjust_info(self):
        return adj_installed(self.root)

    @property
    def adjust_label(self):
        return adj_label(self.adjust, available=has_adjustments(self.root))

    def adjust_events_count(self, code):
        return len(stock_events(self.root, code)) if is_stock(code) else 0

    def name(self, market):
        if is_global_stock(market):
            item = self.global_stocks.get(market)
            return item.name if item else to_yf_symbol(market)
        return self.stocks[market].name if market in self.stocks else market.upper()

    @property
    def global_equity(self):
        return is_global_stock(self.market)

    @property
    def equity(self):
        return is_stock(self.market) or is_global_stock(self.market)

    @property
    def currency(self):
        if is_global_stock(self.market):
            return global_currency(self.market)
        return "CNY"

    @property
    def stock(self):
        return is_stock(self.market)

    @property
    def span(self):
        return self.spans.get(self.market, Span.default(self.market))

    @property
    def history(self):
        return [r for r in self.all_runs if r.market == self.market]

    def dataset_for(self, span):
        return equity_dataset(self.root, self.market, span, self.adjust)

    @property
    def dataset(self):
        return self.dataset_for(self.span)

    def _reference_id(self, dataset):
        from ..strategy.checks import current_reference_id

        key = (dataset, market_file_digests(self.root, "benchmarks.csv", "calendar.csv"))
        if self._reference[0] != key:
            self._reference = key, current_reference_id(self.root, self.market, self.span)
        return self._reference[1]

    def _matching(self, rows):
        candidates = [r for r in rows if r.span == self.span and r.dataset]
        if not candidates:
            return []
        check_refs = self.stock and any(r.is_plan for r in candidates)
        with market_snapshot(self.root) if check_refs else nullcontext():
            try:
                current = self.dataset
            except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile):
                return []
            if not current:
                return []
            matches = [r for r in candidates if r.dataset == current]
            if check_refs and any(r.is_plan for r in matches):
                try:
                    reference = self._reference_id(current)
                except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile):
                    reference = None
                matches = [r for r in matches if not r.is_plan or r.reference_id == reference]
            return matches

    @property
    def runs(self):
        return self._matching(self.history)

    @property
    def examples(self):
        return self._matching(self.catalog.get(self.market, ()))

    @property
    def results(self):
        return self._matching(self.history + self.catalog.get(self.market, []))

    def settings(self, speed, warmup, market=None, span=None, adjust=None):
        selected = market or self.market
        if selected not in self.catalog:
            raise ValueError("当前行情不可用")
        spans = self.spans.copy()
        if span is not None:
            spans[selected] = span.validate(selected, self.root)
        adj = normalize_mode(adjust) if adjust is not None else self.adjust
        payload = {"speed": SPEEDS[speed], "warmup": warmup, "adjust": adj, "market": selected,
                   "spans": {k: asdict(v) for k, v in spans.items()}}
        settings_path = self.root / "settings.json"
        if settings_path.exists():
            try:
                old = read_json(settings_path)
                if isinstance(old, dict) and isinstance(old.get("feed_url"), str) and old["feed_url"].strip():
                    payload["feed_url"] = old["feed_url"].strip()
            except (OSError, ValueError, TypeError):
                pass
        write_json(settings_path, payload)
        self.spans = spans
        self.market = selected
        self.speed, self.warmup, self.adjust = speed, warmup, adj

    def remember(self, spec):
        if spec not in self.specs:
            stem = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            write_json(self.root / "strategies" / f"{stem}.json", asdict(spec))
            self.specs.insert(0, spec)
        return self.specs.index(spec)

    def save_run(self, tape):
        now = datetime.now()
        key = now.strftime("%Y%m%d-%H%M%S-%f-") + uuid4().hex[:6]
        result = Result.measure(tape, now.strftime("%Y-%m-%d %H:%M:%S"), key)
        folder = self.root / "runs"
        snapshot = folder / f"{key}.json.gz"
        with atomic_path(snapshot) as staging:
            with gzip.open(staging, "wt", encoding="utf-8", compresslevel=2) as stream:
                json.dump(tape.snapshot(), stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        try:
            write_json(folder / f"{key}.json", asdict(result))
        except BaseException:
            snapshot.unlink(missing_ok=True)
            raise
        self.all_runs.insert(0, result)
        return result
