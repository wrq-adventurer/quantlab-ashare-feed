"""HK and US market downloads, incremental updates and coverage reporting."""
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..core.file_io import read_json, write_json
from .commit import writer
from .global_store import (
    CURATED_GLOBAL, CURATED_MAP, GLOBAL_ALL_PERIODS, GLOBAL_NATIVE_INTRADAY, GLOBAL_PERIODS, HK_TZ,
    GlobalStock, global_candles, global_currency, global_folder, global_metadata, global_native_period,
    is_global_stock, is_hk, list_installed_global, local_global_codes, first_uncovered_session,
    check_yf_frame, check_yf_symbol, normalize_global, to_yf_symbol, write_bars, confirmed_suspensions,
    INTRADAY_DAYS, _df_to_bars, _merge_incremental_bars, _merge_intraday_bars, _expected_cutoff,
    exchange_zone,
)
from .global_universe import HSI_CONSTITUENTS, NDX_CONSTITUENTS


def ticker_info(ticker, symbol):
    check_yf_symbol(symbol, getattr(ticker, "ticker", None))
    try:
        info = ticker.info
    except Exception:
        info = None  # Some endpoints return valid statements or prices without a profile.
    info = info if isinstance(info, dict) else {}
    check_yf_symbol(symbol, info)
    return info


def _yf_history(yf_symbol, period, interval):
    try:
        import yfinance as yf
    except ImportError as exc:
        raise ValueError("缺少 yfinance 依赖，请先在当前虚拟环境安装 yfinance。") from exc
    ticker = yf.Ticker(yf_symbol)
    check_yf_symbol(yf_symbol, getattr(ticker, "ticker", None))
    df = ticker.history(period=period, interval=interval, auto_adjust=True)
    check_yf_symbol(yf_symbol, getattr(ticker, "history_metadata", None))
    return ticker, df


def _default_yf_fetch(yf_symbol, period="5y"):
    ticker, df = _yf_history(yf_symbol, period, "1d")
    return df, ticker_info(ticker, yf_symbol)


@writer("global")
def import_global_stock(root, raw_symbol, *, period="5y", fetcher=None):
    """Download adjusted daily bars via yfinance, verify OHLCV, and persist locally."""
    item = normalize_global(raw_symbol)
    fetch_fn = fetcher or _default_yf_fetch
    try:
        df, info = fetch_fn(item.yf_symbol, period)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"无法从 Yahoo Finance 拉取 {item.yf_symbol}，请检查网络或代码是否正确。") from exc

    if df is None or len(df) == 0:
        raise ValueError(f"Yahoo Finance 未返回 {item.yf_symbol} 的历史日线，请核对代码。")
    check_yf_symbol(item.yf_symbol, info)
    bars = _df_to_bars(item, df)
    if len(bars) < 5:
        raise ValueError(f"{item.yf_symbol} 有效日线不足（仅 {len(bars)} 根），无法用于回测。")
    name = item.name
    display = (info.get("shortName") or info.get("longName")) if info else None
    if name == item.yf_symbol and display:
        name = str(display).strip()[:24]
    result = write_bars(root, item, bars, display_name=name)
    if result is None:
        raise ValueError(f"{item.yf_symbol} 下载日线早于本地末日或覆盖不全，已保留本地行情。")
    return result


def _default_yf_intraday(yf_symbol, period, interval):
    return _yf_history(yf_symbol, period, interval)[1]


def _default_yf_download(tickers, period, interval="1d"):
    try:
        import yfinance as yf
    except ImportError as exc:
        raise ValueError("缺少 yfinance 依赖，请先安装。") from exc
    return yf.download(
        tickers=tickers,
        period=period,
        interval=interval,
        auto_adjust=True,
        group_by="ticker",
        threads=True,
        progress=False,
    )


@writer("global")
def batch_import_global_intraday(root, codes, *, intervals=GLOBAL_NATIVE_INTRADAY,
                                 incremental=False, repair=False, progress=None, stop=None,
                                 chunk_size=25, downloader=None, observed_at=None):
    """Batch-download (or incrementally append) 1m/5m/15m/1h intraday bars for many stocks."""
    dl = downloader or _default_yf_download
    items = [normalize_global(c) for c in codes]
    active_ivs = [iv for iv in intervals if iv in INTRADAY_DAYS]
    total_steps = len(items) * len(active_ivs)
    done = 0
    updated_codes: dict[str, tuple[GlobalStock, dict]] = {}

    def _apply_one(it, iv, sub, per, full_per):
        if incremental:
            res = _merge_intraday_bars(root, it, iv, sub, observed_at=observed_at)
            if res is None and sub is not None and not sub.empty:
                if per != full_per:
                    full = dl([it.yf_symbol], full_per, iv)
                    frame = _extract_ticker_df(full, it.yf_symbol, 1)
                else:
                    frame = sub
                res = write_bars(root, it, _df_to_bars(it, frame, iv), period=iv, observed_at=observed_at)
        else:
            res = write_bars(root, it, _df_to_bars(it, sub, iv), period=iv, observed_at=observed_at)
        return res

    for iv in active_ivs:
        if stop is not None and stop.is_set():
            break
        full_per = f"{INTRADAY_DAYS[iv]}d"
        per = "5d" if incremental and not repair else full_per
        step = min(chunk_size, 10 if iv in ("1m", "5m") else 15)
        retry_items: list[GlobalStock] = []
        for start in range(0, len(items), step):
            if stop is not None and stop.is_set():
                break
            batch = items[start:start + step]
            tickers = [it.yf_symbol for it in batch]
            if progress:
                progress(f"同步 {iv} 分钟线 {start + 1}–{min(start + len(batch), len(items))}/{len(items)}",
                         done, total_steps)
            try:
                raw = dl(tickers, per, iv)
            except Exception:
                retry_items.extend(batch)
                done += len(batch)
                continue
            for it in batch:
                done += 1
                try:
                    sub = _extract_ticker_df(raw, it.yf_symbol, len(batch))
                    res = _apply_one(it, iv, sub, per, full_per)
                    if res:
                        resolved, _meta = res
                        updated_codes[resolved.code] = (resolved, global_metadata(root, resolved.code).get("1d") or _meta)
                    else:
                        retry_items.append(it)
                except Exception:
                    retry_items.append(it)
            if progress:
                progress(f"{iv} 分钟线已完成 {min(start + len(batch), len(items))}/{len(items)}", done, total_steps)
        # Retry any tickers missed due to transient batch throttling individually.
        for it in retry_items:
            if stop is not None and stop.is_set():
                break
            try:
                raw = dl([it.yf_symbol], full_per, iv)
                sub = _extract_ticker_df(raw, it.yf_symbol, 1)
                res = _apply_one(it, iv, sub, full_per, full_per)
                if res:
                    resolved, _meta = res
                    updated_codes[resolved.code] = (resolved, global_metadata(root, resolved.code).get("1d") or _meta)
            except Exception:
                continue
    return list(updated_codes.values())


@writer("global")
def import_global_intraday(root, raw_symbol, *, intervals=GLOBAL_NATIVE_INTRADAY, fetcher=None):
    """Download HK/US intraday bars (1m/5m/15m/1h) via yfinance and save to local cache."""
    item = normalize_global(raw_symbol)
    fetch_fn = fetcher or _default_yf_intraday
    results = {}
    resolved = item
    for iv in intervals:
        if iv not in INTRADAY_DAYS:
            continue
        per = f"{INTRADAY_DAYS[iv]}d"
        try:
            df = fetch_fn(item.yf_symbol, per, iv)
            written = write_bars(root, item, _df_to_bars(item, df, iv), period=iv)
        except ValueError:
            if len(intervals) == 1:
                raise
            continue
        except (OSError, RuntimeError):
            continue
        if written:
            resolved, results[iv] = written

    if not results:
        raise ValueError(f"未获取到 {item.yf_symbol} 的盘中分钟线（可能休市或代码不支持）。")
    return resolved, results


def intraday_warning(results):
    missing = [iv for iv in GLOBAL_NATIVE_INTRADAY if iv not in results]
    return f"分钟线下载失败（{'、'.join(missing)}），可重试。" if missing else ""


def _extract_ticker_df(raw, yf_symbol, batch_len):
    if raw is None or len(raw) == 0:
        return None
    check_yf_symbol(yf_symbol, raw.attrs)
    if raw.columns.nlevels > 1:
        if yf_symbol not in raw.columns.get_level_values(0):
            return None
        raw = raw[yf_symbol]
    elif batch_len != 1:
        return None  # Unlabeled columns cannot be assigned by batch position.
    # Different tickers in a batch can have different calendars. Only their
    # aligned, all-empty padding may be discarded.
    return raw.dropna(how="all") if batch_len > 1 else raw


@writer("global")
def batch_import_global(root, codes, *, period="5y", progress=None, stop=None,
                        chunk_size=20, downloader=None, observed_at=None):
    """Batch-download multiple HK/US stocks efficiently via yfinance.download."""
    dl = downloader or _default_yf_download
    items = [normalize_global(c) for c in codes]
    total = len(items)
    done = 0
    saved = []
    failed = []
    for start in range(0, total, chunk_size):
        if stop is not None and stop.is_set():
            break
        batch = items[start:start + chunk_size]
        tickers = [it.yf_symbol for it in batch]
        if progress:
            progress(f"正在批量拉取 {start + 1}–{min(start + len(batch), total)}/{total}", done, total)
        try:
            raw = dl(tickers, period)
        except Exception:
            failed.extend(it.yf_symbol for it in batch)
            done += len(batch)
            continue
        for it in batch:
            done += 1
            try:
                sub = _extract_ticker_df(raw, it.yf_symbol, len(batch))
                res = write_bars(root, it, _df_to_bars(it, sub), observed_at=observed_at)
                if res:
                    saved.append(res)
                else:
                    failed.append(it.yf_symbol)
            except Exception:
                failed.append(it.yf_symbol)
        if progress:
            progress(f"已完成 {done}/{total}", done, total)
    return saved, failed


def _sync_state_path(root):
    return Path(root) / "market" / "global" / "sync_state.json"


def _load_sync_state(root):
    path = _sync_state_path(root)
    if not path.is_file():
        return {}
    try:
        data = read_json(path)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_sync_state(root, state):
    write_json(_sync_state_path(root), state)


@dataclass(slots=True)
class SyncResult:
    saved: list[tuple[GlobalStock, dict]]
    failed: tuple[tuple[str, str], ...] = ()
    pending: tuple[tuple[str, str], ...] = ()
    cancelled: bool = False
    gaps: tuple[tuple[str, str, str], ...] = ()

    @property
    def complete(self):
        return not (self.failed or self.pending or self.cancelled)

    @property
    def message(self):
        if self.cancelled:
            return f"港美股同步已停止，已保存 {len(self.saved)} 只，未完成项可重试"
        if self.complete:
            return f"已自动同步港美股 {len(self.saved)} 只" if self.saved else ""
        notes = []
        for pairs, label in ((self.failed, "失败"), (self.pending, "时段覆盖待确认")):
            if pairs:
                code, iv = pairs[0]
                day = next((d for c, p, d in self.gaps if (c, p) == (code, iv)), "")
                detail = f" {day}" if day else ""
                notes.append(f"{len(pairs)} 项{label}（{to_yf_symbol(code)} {iv}{detail}）")
        status = "部分完成" if self.saved else "失败"
        if not self.failed:
            status = "待确认"
        return f"港美股同步{status}，" + "，".join(notes) + "，可重试"


def _check_key(item, iv):
    region = "hk" if item.region == "HK" else "us"
    return region + ("_checked" if iv == "1d" else "_intraday_checked")


def _coverage(root, code, iv, day, suspensions):
    """None means unreadable, an ISO date needs checking, empty means complete."""
    try:
        meta = global_metadata(root, code).get(iv)
        if not isinstance(meta, dict) or not meta:
            return None
        return first_uncovered_session(root, code, iv, meta, day, suspensions.get(code))
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _sync_plan(root, universe, periods, cutoffs, retry, force, suspensions):
    jobs = {}
    for code in universe:
        for iv in periods:
            gap = _coverage(root, code, iv, cutoffs[code], suspensions)
            if gap == "" and not force and (code, iv) not in retry:
                continue
            mode = "new" if gap is None else "update"
            if gap and gap < cutoffs[code]:
                age = (datetime.fromisoformat(cutoffs[code]) - datetime.fromisoformat(gap)).days
                # The normal 1mo/5d responses need an overlap with known prices.
                if age >= (27 if iv == "1d" else 5):
                    mode = "repair"
            jobs.setdefault((iv, mode), []).append(code)
    return jobs


def _daily_sync(root, jobs, universe, period, progress, stop, chunk_size, downloader, now):
    """Return only successfully written feeds, plus unchanged responses for stale prices."""
    saved, unchanged = [], set()
    full = list(jobs.get(("1d", "new"), ()))
    for mode, window in (("update", "1mo"), ("repair", period)):
        stale = jobs.get(("1d", mode), ())
        for start in range(0, len(stale), chunk_size):
            if stop is not None and stop.is_set():
                break
            batch = [universe[c] for c in stale[start:start + chunk_size]]
            if progress:
                progress("增量检查港美股日线", start, len(stale))
            try:
                raw = downloader([it.yf_symbol for it in batch], window)
            except Exception:
                continue  # Missing outcomes are counted as failures by the caller.
            for item in batch:
                try:
                    sub = _extract_ticker_df(raw, item.yf_symbol, len(batch))
                    result, refresh = _merge_incremental_bars(root, item, sub, observed_at=now)
                    if refresh and mode == "update":
                        full.append(item.code)
                        continue
                    if refresh:
                        result = write_bars(root, item, _df_to_bars(item, sub), observed_at=now)
                    if result:
                        saved.append(result)
                    elif not refresh:
                        unchanged.add((item.code, "1d"))
                except Exception:
                    continue
    if full and not (stop is not None and stop.is_set()):
        written, _ = batch_import_global(root, full, period=period, progress=progress,
                                         stop=stop, chunk_size=chunk_size, downloader=downloader, observed_at=now)
        saved.extend(written)
    return saved, unchanged


@writer("global")
def sync_all_global(root, *, period="5y", force=False, include_intraday=True,
                    progress=None, stop=None, chunk_size=25, now_utc=None,
                    downloader=None, intraday_downloader=None, index_region=None):
    """Check HK/US feeds independently. Only verified, current groups earn a checkpoint."""
    if index_region not in (None, "HK", "US"):
        raise ValueError("无效的港美股指数范围")
    universe = {it.code: it for it in CURATED_GLOBAL if not index_region or it.region == index_region}
    if not index_region:
        for code in local_global_codes(root):
            universe.setdefault(code, normalize_global(code))
    suspensions = confirmed_suspensions(root)
    now = now_utc or datetime.now(timezone.utc)
    periods = ("1d", *GLOBAL_NATIVE_INTRADAY) if include_intraday and not index_region else ("1d",)
    dates = {region: _expected_cutoff(region, now) for region in {it.region for it in universe.values()}}
    cutoffs = {code: dates[item.region] for code, item in universe.items()}
    state = _load_sync_state(root)
    retry = {tuple(pair) for pair in (state.get("retry") or []) if isinstance(pair, list) and len(pair) == 2
             and all(isinstance(s, str) for s in pair)}
    # An explicit index download requests the selected full daily window.
    jobs = ({("1d", "new"): list(universe)} if index_region else
            _sync_plan(root, universe, periods, cutoffs, retry, force, suspensions))
    requested = {(code, iv) for (iv, _), codes in jobs.items() for code in codes}
    daily, pending = _daily_sync(root, jobs, universe, period, progress, stop, chunk_size,
                                 downloader or _default_yf_download, now)
    written = {(item.code, "1d") for item, _ in daily}
    for (iv, mode), codes in jobs.items():
        if iv == "1d" or (stop is not None and stop.is_set()):
            continue
        results = batch_import_global_intraday(
            root, codes, intervals=(iv,), incremental=mode != "new", repair=force or mode == "repair",
            progress=progress, stop=stop, chunk_size=chunk_size, downloader=intraday_downloader,
            observed_at=now)
        written.update((item.code, iv) for item, _ in results)

    installed = list_installed_global(root)
    saved = [installed[c] for c in sorted({code for code, _ in written}) if c in installed]
    if stop is not None and stop.is_set():
        return SyncResult(saved, cancelled=True)

    # A provider can return a nonempty but delayed series, including on holidays.
    failed = requested - written - pending
    gaps = []
    for code, iv in written | pending:
        gap = _coverage(root, code, iv, cutoffs[code], suspensions)
        if gap is None:
            failed.add((code, iv))
            pending.discard((code, iv))
        elif gap:
            pending.add((code, iv))
            gaps.append((code, iv, gap))

    # Subsets cannot certify a whole market, which can include custom symbols.
    if not index_region:
        unresolved = failed | pending
        checked = {_check_key(item, iv): cutoffs[code]
                   for code, item in universe.items() for iv in periods}
        for code, iv in unresolved:
            checked[_check_key(universe[code], iv)] = None
        # Only valid old files can hide a failed forced refresh on the next run.
        retry.difference_update(written - unresolved)
        if force:
            retry.update(unresolved - {(c, iv) for (iv, mode), codes in jobs.items()
                                       if mode == "new" for c in codes})
        _record_checks(root, state, checked, retry, now, len(installed))
    return SyncResult(saved, tuple(sorted(failed)), tuple(sorted(pending)), gaps=tuple(sorted(gaps)))


def _record_checks(root, state, checked, retry, now, installed_count):
    new_state = {key: value for key, value in {**state, **checked}.items() if value is not None}
    if retry:
        new_state["retry"] = [list(pair) for pair in sorted(retry)]
    else:
        new_state.pop("retry", None)
    if new_state != state:
        if any(checked.values()):
            new_state.update(updated_at=now.astimezone(HK_TZ).isoformat(timespec="seconds"),
                             installed_count=installed_count)
        _save_sync_state(root, new_state)
