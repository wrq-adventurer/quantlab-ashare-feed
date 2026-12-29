"""Developer-published A-share daily incremental patches & zero-key client sync.

Developer workflow (runs after 16:00 CST with HiThink API key):
  1. Fetch latest full A-share daily pack via HiThink (or compare two .qlpack files).
  2. Emit tiny per-day incremental .qlpatch files (~150 KB each) + latest.json feed index.
  3. Upload the feed folder to any static host (OSS / COS / R2 / GitHub Releases).

Beginner client workflow (zero API key):
  1. Fetch latest.json from the configured feed URL (HTTPS or local folder).
  2. Download only missing .qlpatch files after the local pack's latest date.
  3. Verify SHA-256, merge rows into local ashares.qlpack atomically, trim to 10-year window.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import file_digest, sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
import zipfile

import numpy as np

from .. import HTTP_USER_AGENT
from . import adjust, bulk, references
from ..core.file_io import read_json, write_bytes
from .commit import snapshot, writer
from .history import SessionCheck
from .series import CST, daily_window_start
from .trading_days import iso_day, records, stamp
from .stocks import parse_directory

# Immutable wire-format identifiers retained for backward compatibility with published feeds.
PATCH_FORMAT = "quantlab-cn-patch-v1"
FEED_FORMAT = "quantlab-cn-feed-v1"
ENV_FEED_URL = "ASSAYER_FEED_URL"
LEGACY_ENV_FEED_URL = "QUANTLAB_FEED_URL"
_FEED_REPO = "wrq-adventurer/quantlab-ashare-feed"
DEFAULT_FEED_URL = f"https://github.com/{_FEED_REPO}/releases/download/ashare-daily-feed/"
_FEED_INDEX = f"https://raw.githubusercontent.com/{_FEED_REPO}/ashare-feed-index/latest.json"
MAX_FEED_BYTES = 1_000_000
MAX_PATCH_BYTES = 20_000_000
MAX_HEADER_BYTES = 256_000
ADJ_FEED_NAME = "ashare-adjustments.json.gz"
BENCH_FEED_NAME = "ashare-benchmarks.csv.gz"
ROW_STRUCT = bulk.THS_ROW  # <6Q: day, open_c, high_c, low_c, close_c, volume


def _session_evidence(root, after, latest, codes, rows, stop):
    coverage = SessionCheck(root, after, latest, codes)
    listings = []
    for code in codes:
        bulk.check_cancel(stop)
        coverage.check(code, rows.get(code))
        if coverage.history:
            for day, known, kind, _ in coverage.history.events.get(code, ()):
                if kind in ("list", "delist") and after < day <= latest and known <= latest:
                    listings.append((code, day, known, kind))
    halts = [(code, bulk.day_string(day)) for code, days in coverage.halted.items() for day in days]
    return dict(halts=sorted(halts), listings=sorted(listings))


@dataclass
class _Delta:
    latest: str
    source: str
    directory: bytes
    directory_date: str
    rows: dict[str, np.ndarray]


def _pack_delta(path, after, progress, stop):
    with zipfile.ZipFile(path) as archive:
        _, index = bulk.header(archive)
        if index["latest"] < after:
            raise ValueError("行情包早于已发布的末日，已保留原清单。")
        if index["latest"] == after:
            return None
        directory = bulk.get_member(archive, "directory.json", 4_000_000)
        feeds = index["feeds"]
        rows = {}
        lower = stamp(after)
        for i, (code, meta) in enumerate(feeds.items(), 1):
            bulk.check_cancel(stop)
            if meta["end"] > after:
                block = bulk.packed_rows(archive, code, meta)
                rows[code] = block[block[:, 0] > lower]
            if i % 200 == 0 or i == len(feeds):
                progress("提取每日增量日线", i, len(feeds))
        source = "THS" if index["format"] == bulk.THS_FORMAT else "TDX"
        return _Delta(index["latest"], source, directory, index["date"], rows)


def _write_patch(delta, after, path, stop, reference_root=None):
    """Both source formats produce the same normalized, ordered little-endian rows."""
    stocks = parse_directory(delta.directory)
    iso_day(delta.directory_date)
    upper = stamp(iso_day(delta.latest))
    if not delta.rows or not delta.rows.keys() <= stocks.keys():
        raise ValueError("增量行情为空或与股票名录不一致。")
    buf = bytearray()
    latest_count = row_count = 0
    for code, block in sorted(delta.rows.items()):
        bulk.check_cancel(stop)
        raw, truth = bulk.normalize(block.astype("<u8", copy=False).tobytes(), code, upper, False, "THS")
        if truth["start"] <= after:
            raise ValueError("增量日线超出声明日期范围。")
        latest_count += truth["end"] == delta.latest
        row_count += truth["count"]
        name = code.encode("ascii")
        buf.append(len(name))
        buf.extend(name)
        buf.extend(struct.pack("<I", truth["count"]))
        buf.extend(raw)
        if len(buf) > MAX_PATCH_BYTES:
            raise ValueError("增量补丁超过客户端上限，请分段发布。")
    bulk.require_latest_coverage(stocks, latest_count)
    summary = dict(date=delta.latest, from_date=after, stock_count=len(delta.rows), row_count=row_count)
    meta = dict(summary, format=PATCH_FORMAT, source=delta.source, directory_date=delta.directory_date,
                directory_sha256=sha256(delta.directory).hexdigest(), rows_sha256=sha256(buf).hexdigest())
    meta.update(_session_evidence(reference_root, after, delta.latest, stocks, delta.rows, stop))
    payload = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    if len(payload) > MAX_HEADER_BYTES:
        raise ValueError("补丁交易依据过大，请分段发布。")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as out:
        out.writestr("patch.json", payload)
        out.writestr("directory.json", delta.directory)
        out.writestr("rows.bin", bytes(buf))
    if path.stat().st_size > MAX_PATCH_BYTES:
        raise ValueError("增量补丁超过客户端上限，请分段发布。")
    return dict(summary, size=path.stat().st_size, sha256=sha256(path.read_bytes()).hexdigest())


def _date_field(item, key):
    value = item.get(key)
    if not isinstance(value, str):
        raise ValueError(f"行情清单缺少有效日期 {key}。")
    return iso_day(value)


def _window(item):
    if not isinstance(item, dict):
        raise ValueError("补丁清单条目无效。")
    start, end = _date_field(item, "from_date"), _date_field(item, "date")
    if start >= end:
        raise ValueError("补丁日期范围无效。")
    return start, end


def _check_chain(links, local, latest):
    """Each link covers (from_date, date]. Only the first may straddle the baseline."""
    cursor = local
    for i, item in enumerate(links):
        start, end = _window(item)
        if not (start <= cursor < end) or (i and start != cursor):
            raise ValueError(f"行情增量链在 {cursor} 后不连续或重复，请核对更新源或重新导入基线包。")
        cursor = end
    if cursor != latest:
        raise ValueError(f"缺少对应增量补丁，当前链末日 {cursor} 与清单末日 {latest} 不一致。")


def read_patch(patch_path: Path) -> tuple[dict, bytes, dict[str, np.ndarray]]:
    """Verify and parse a .qlpatch file into (meta, directory_bytes, {code: rows_u8})."""
    with zipfile.ZipFile(patch_path) as zf:
        if sorted(zf.namelist()) != ["directory.json", "patch.json", "rows.bin"]:
            raise ValueError("补丁文件清单不匹配。")
        meta = json.loads(bulk.get_member(zf, "patch.json", MAX_HEADER_BYTES))
        if not isinstance(meta, dict) or meta.get("format") != PATCH_FORMAT:
            raise ValueError("补丁格式不受支持。")
        directory = bulk.get_member(zf, "directory.json", 4_000_000)
        if sha256(directory).hexdigest() != meta.get("directory_sha256"):
            raise ValueError("补丁名录校验失败。")
        start, end = _window(meta)
        _date_field(meta, "directory_date")
        stocks = parse_directory(directory)
        raw = bulk.get_member(zf, "rows.bin", MAX_PATCH_BYTES)
        if sha256(raw).hexdigest() != meta.get("rows_sha256"):
            raise ValueError("补丁行情校验失败。")
    pos = 0
    total = len(raw)
    rows_by_code: dict[str, np.ndarray] = {}
    parsed_rows = 0
    latest = ""
    while pos < total:
        code_len = raw[pos]
        pos += 1
        if code_len <= 0 or pos + code_len + 4 > total:
            raise ValueError("补丁二进制结构损坏。")
        code = raw[pos:pos + code_len].decode("ascii")
        pos += code_len
        count, = struct.unpack_from("<I", raw, pos)
        pos += 4
        byte_len = count * ROW_STRUCT.size
        if count <= 0 or pos + byte_len > total:
            raise ValueError(f"补丁中 {code} 行数异常。")
        if code in rows_by_code or code not in stocks:
            raise ValueError("补丁包含重复或名录以外的股票。")
        data, truth = bulk.normalize(raw[pos:pos + byte_len], code, stamp(end), False, "THS")
        if truth["start"] <= start:
            raise ValueError(f"{code} 行情超出补丁日期范围。")
        latest = max(latest, truth["end"])
        rows_by_code[code] = np.frombuffer(data, dtype="<u8").reshape(count, 6)
        parsed_rows += count
        pos += byte_len
    if latest != end:
        raise ValueError("补丁实际行情末日与声明不符。")
    if parsed_rows != meta.get("row_count") or len(rows_by_code) != meta.get("stock_count"):
        raise ValueError("补丁条数与清单不一致。")
    return meta, directory, rows_by_code


def _stage_sessions(stage, meta, codes, local):
    """Append only verified, in-window facts. Never write through staging hard links."""
    start, end = _window(meta)
    for key, name, fields in (("halts", "suspensions.csv", "symbol,date"),
                              ("listings", "universe.csv", "symbol,effective,known_at,event,value")):
        rows = meta.get(key, [])
        if not isinstance(rows, list):
            raise ValueError("补丁的交易依据无效。")
        if not rows:
            continue
        path = (stage / bulk.PACK).with_name(name)
        existing = {tuple(r) for r in records(path, fields)} if path.exists() else set()
        additions = set()
        for row in rows:
            width = 2 if key == "halts" else 4
            if not isinstance(row, list) or len(row) != width or not all(isinstance(x, str) for x in row):
                raise ValueError("停牌或上市记录字段无效。")
            code, day = row[:2]
            if code not in codes or not start < iso_day(day) <= end:
                raise ValueError("停牌或上市记录超出补丁范围。")
            if key == "listings":
                if iso_day(row[2]) > end or row[3] not in ("list", "delist"):
                    raise ValueError("上市记录类型或披露日期无效。")
                row = [*row, ""]
            if day > local:
                additions.add(tuple(row))
        additions -= existing
        if additions:
            prefix = path.read_bytes() if path.exists() else fields.encode()
            if not prefix.endswith(b"\n"):
                prefix += b"\n"
            extra = "".join(",".join(r) + "\n" for r in sorted(additions))
            write_bytes(path, prefix + extra.encode("utf8"))


def _merge(root, stage, base, downloads, verify_after, progress, stop):
    """Merge the checked chain, matching each download to its manifest entry."""
    merged_delta = {}
    after = stamp(base["latest"])
    has_evidence = False
    for path, item in downloads:
        bulk.check_cancel(stop)
        try:
            meta, directory, rows_by_code = read_patch(path)
        except zipfile.BadZipFile as exc:
            raise ValueError("增量补丁压缩包损坏。") from exc
        if any(item[k] != meta[k] for k in ("date", "from_date", "stock_count", "row_count") if k in item):
            raise ValueError("补丁内的日期或记录数与更新清单不一致。")
        if meta.get("halts") or meta.get("listings"):
            has_evidence = True
        _stage_sessions(stage, meta, parse_directory(directory), base["latest"])
        for code, arr in rows_by_code.items():
            delta = arr[arr[:, 0] > after]
            if len(delta):
                merged_delta.setdefault(code, []).append(delta)
    latest = meta["date"]
    stocks = parse_directory(directory)
    lower, upper = stamp(daily_window_start(latest)), stamp(latest)
    lost = [c for c, m in base["feeds"].items() if c not in stocks and stamp(m["end"]) >= lower]
    if lost:
        raise ValueError(f"增量名录缺少已有历史的股票 {lost[0]}，已保留原有行情")
    coverage = SessionCheck(stage, verify_after, latest, stocks, strict=has_evidence)
    all_codes = sorted(stocks)
    entries = {}
    staged = stage / bulk.PACK
    with zipfile.ZipFile(root / bulk.PACK) as baseline, zipfile.ZipFile(
            staged, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2) as out:
        for i, code in enumerate(all_codes, 1):
            bulk.check_cancel(stop)
            parts = merged_delta.get(code, [])
            if code in base["feeds"]:
                parts.insert(0, bulk.packed_rows(baseline, code, base["feeds"][code]))
            if not parts:
                coverage.check(code, None)
                continue
            # Inputs are strictly ordered and disjoint. Never sort away an invalid overlap.
            combined = np.concatenate(parts) if len(parts) > 1 else parts[0]
            coverage.check(code, combined)
            combined = combined[combined[:, 0] >= lower]
            if not len(combined):
                continue
            raw, entries[code] = bulk.normalize(combined.astype("<u8", copy=False).tobytes(), code, upper, False, "THS")
            out.writestr(code + ".bin", raw)
            if i % 200 == 0 or i == len(all_codes):
                progress("合并每日增量行情", i, len(all_codes))
        bulk.write_index(out, directory, meta["directory_date"], stocks, entries, "THS")

    _, recent = bulk.verify(staged, progress, stop)
    if recent["latest"] != latest:
        raise ValueError("合并后行情末日与增量补丁不一致。")


def _parquet_delta(parquet_path, directory, dir_date, after, progress, stop):
    from .hithink_pack import parquet_feeds

    stocks = parse_directory(directory)
    progress("从 Parquet 直接筛选新增交易日", 0, 0)
    rows = {}
    latest = after
    for code, raw, meta in parquet_feeds(parquet_path, stocks, stop, after=after):
        rows[code] = np.frombuffer(raw, dtype="<u8").reshape(-1, 6)
        latest = max(latest, meta["end"])
    return _Delta(latest, "THS", directory, dir_date, rows) if rows else None


def _feed_state(index, baseline_pack, baseline_date):
    if index.is_file():
        doc = read_json(index)
        if (not isinstance(doc, dict) or doc.get("format") != FEED_FORMAT or doc.get("market", "ashare") != "ashare"
                or not isinstance(doc.get("patches"), list)):
            raise ValueError("已有发布清单格式异常。")
        latest = _date_field(doc, "latest")
        baseline = doc.get("baseline")
        if not isinstance(baseline, dict):
            raise ValueError("已有发布清单缺少基线。")
        _check_chain(doc["patches"], _date_field(baseline, "date"), latest)
        return doc
    if baseline_pack is not None:
        path = Path(baseline_pack)
        with zipfile.ZipFile(path) as archive:
            _, base = bulk.header(archive)
        with path.open("rb") as source:
            digest = file_digest(source, "sha256").hexdigest()
        baseline = dict(date=base["latest"], file=path.name, sha256=digest)
    elif baseline_date:
        baseline = dict(date=iso_day(baseline_date.strip()))
    else:
        raise ValueError("首次发布请提供基线包（--baseline）或基线日期（--baseline-date）。")
    return dict(format=FEED_FORMAT, market="ashare", baseline=baseline, latest=baseline["date"], patches=[])


def _write_feed(index, doc):
    doc["updated_at"] = datetime.now(CST).isoformat(timespec="seconds")
    content = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf8")
    if len(content) > MAX_FEED_BYTES:
        raise ValueError("发布清单超过客户端上限，请更新行情基线。")
    write_bytes(index, content)
    return doc


def _factor_asset(path, folder, latest, previous):
    with Path(path).open("rb") as source:
        blob = source.read(adjust.MAX_ADJ_BYTES + 1)
    old = _download(str(folder.parent), previous, adjust.MAX_ADJ_BYTES) if previous else None
    if old is not None:
        blob = adjust.merge_archives(old, blob, latest)
    info = adjust.validate_archive(blob, previous=old, latest=latest)
    if not info["event_count"]:
        raise ValueError("复权因子事件表为空，已停止发布。")
    digest = sha256(blob).hexdigest()
    staged = folder / f"ashare-adjustments-{digest}.json.gz"
    staged.write_bytes(blob)
    return staged, dict(info, format=adjust.ADJ_FORMAT, price_date=latest,
                        size=len(blob), sha256=digest)


def _benchmark_asset(source, folder, latest, previous):
    if callable(source):
        prev_path = None
        if isinstance(previous, dict) and previous.get("file"):
            candidate = folder.parent / previous["file"]
            if candidate.is_file():
                prev_path = candidate
        staged_raw = folder / BENCH_FEED_NAME
        source(latest, staged_raw, prev_path)
        blob = staged_raw.read_bytes()
    else:
        with Path(source).open("rb") as stream:
            blob = stream.read(references.MAX_BENCH_BYTES + 1)
    _, info = references.decode_benchmarks_archive(blob)
    if info["end"] != latest:
        raise ValueError(f"指数基准末日 {info['end']} 与行情末日 {latest} 不一致，已停止发布。")
    digest = info["sha256"]
    staged = folder / f"ashare-benchmarks-{digest}.csv.gz"
    staged.write_bytes(blob)
    return staged, dict(info, price_date=latest)


def _commit_feed(index, doc, assets, flat, stop):
    """Assets are immutable. The only visible switch is the final manifest replace."""
    folder = index.parent if flat else index.parent / "patches"
    previous = index.read_bytes() if index.exists() else None
    created = []
    try:
        for staged, info in assets:
            bulk.check_cancel(stop)
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / staged.name
            info["file"] = target.relative_to(index.parent).as_posix()
            if target.exists():
                if target.stat().st_size != info["size"] or sha256(target.read_bytes()).hexdigest() != info["sha256"]:
                    raise ValueError("发布目录存在同名且内容不符的资源，已停止发布。")
                continue
            staged.replace(target)
            created.append(target)
        bulk.check_cancel(stop)
        return _write_feed(index, doc)
    except BaseException:
        if not index.exists() or index.read_bytes() == previous:
            for target in created:
                target.unlink(missing_ok=True)
        raise


def _publish(out_dir, baseline_pack, baseline_date, flat, stop, extract, adjustments, benchmarks, reference_root):
    bulk.check_cancel(stop)
    index = Path(out_dir) / "latest.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    with snapshot(index.parent, writing=True), TemporaryDirectory(dir=index.parent) as scratch:
        folder = Path(scratch)
        doc = _feed_state(index, baseline_pack, baseline_date)
        after = doc["latest"]
        delta = extract(after)
        bulk.check_cancel(stop)
        assets = []
        if delta is not None:
            staged = folder / "daily.qlpatch"
            info = _write_patch(delta, after, staged, stop, reference_root)
            if "adjustments" in doc and adjustments is None:
                raise ValueError("该行情源已配有复权因子，请提供本批次的复权因子文件。")
            patch = folder / f"ashare-{delta.latest}-{info['sha256']}.qlpatch"
            staged.replace(patch)
            assets.append((patch, info))
            doc["patches"].append(info)
            doc["latest"] = delta.latest
        if adjustments is not None:
            asset, meta = _factor_asset(adjustments, folder, doc["latest"], doc.get("adjustments"))
            if delta is not None or (doc.get("adjustments") or {}).get("sha256") != meta["sha256"]:
                assets.append((asset, meta))
                doc["adjustments"] = meta
        if benchmarks is not None:
            existing_bench = doc.get("benchmarks")
            need_bench = delta is not None or not isinstance(existing_bench, dict) or existing_bench.get("price_date") != doc["latest"]
            if need_bench or not callable(benchmarks):
                b_asset, b_meta = _benchmark_asset(benchmarks, folder, doc["latest"], existing_bench)
                if delta is not None or (existing_bench or {}).get("sha256") != b_meta["sha256"]:
                    assets.append((b_asset, b_meta))
                    doc["benchmarks"] = b_meta
        if not assets and index.exists():
            return dict(doc, status="up_to_date")
        doc.pop("status", None)
        result = _commit_feed(index, doc, assets, flat, stop)
        return result if delta is not None else dict(result, status="up_to_date")


def publish_feed(out_dir: Path, new_pack: Path, *, baseline_pack: Path | None = None,
                 baseline_date: str = "", flat: bool = False, adjustments=None, benchmarks=None,
                 reference_root=None, progress=bulk.silent, stop=None) -> dict:
    """Publish daily deltas extracted from a validated local pack."""
    return _publish(out_dir, baseline_pack, baseline_date, flat, stop,
                    lambda after: _pack_delta(new_pack, after, progress, stop),
                    adjustments, benchmarks, reference_root)


def publish_from_parquet(out_dir: Path, parquet_path: Path, directory: bytes, dir_date: str,
                         *, baseline_pack: Path | None = None, baseline_date: str = "",
                         flat: bool = False, adjustments=None, benchmarks=None,
                         reference_root=None, progress=bulk.silent, stop=None) -> dict:
    """Publish verified market resources with one final manifest switch."""
    return _publish(out_dir, baseline_pack, baseline_date, flat, stop,
                    lambda after: _parquet_delta(parquet_path, directory, dir_date, after, progress, stop),
                    adjustments, benchmarks, reference_root)

def _read_resource(location: str, rel: str, limit: int) -> bytes:
    loc = location.strip()
    if not loc:
        raise ValueError("尚未配置每日行情更新源（feed_url）。")
    parts = urlsplit(loc)
    if parts.scheme in ("http", "https"):
        base = loc if loc.endswith("/") else loc + "/"
        # A single Git ref selects the manifest. Existing release assets stay addressable.
        url = _FEED_INDEX if base == DEFAULT_FEED_URL and rel == "latest.json" else urljoin(base, rel)
        headers = {"User-Agent": HTTP_USER_AGENT, "Connection": "close"}
        data = None
        last_exc: Exception | None = None
        for attempt in range(3):
            if attempt:
                time.sleep(1.0 * attempt)
            try:
                try:
                    response = urlopen(Request(url, headers=headers), timeout=30)
                except HTTPError as exc:
                    if url != _FEED_INDEX or exc.code != 404:
                        raise
                    # The first branch publication may not have happened yet.
                    exc.close()
                    response = urlopen(Request(urljoin(base, rel), headers=headers), timeout=30)
                with response as resp:
                    data = resp.read(limit + 1)
                break
            except HTTPError as exc:
                last_exc = exc
                if exc.code < 500:
                    break
            except (URLError, HTTPException, OSError) as exc:
                last_exc = exc
        if data is None:
            raise ValueError(f"无法连接行情更新源：{last_exc}") from None
        if len(data) > limit:
            raise ValueError("下载的更新文件过大。")
        return data
    base_dir = Path(loc)
    target = (base_dir / rel).resolve()
    if not target.is_relative_to(base_dir.resolve()):
        raise ValueError("更新文件路径越界。")
    if not target.is_file():
        raise ValueError(f"找不到更新文件：{rel}")
    data = target.read_bytes()
    if len(data) > limit:
        raise ValueError("更新文件过大。")
    return data


def configured_feed_url(root: Path) -> str:
    env = (os.environ.get(ENV_FEED_URL, "").strip()
           or os.environ.get(LEGACY_ENV_FEED_URL, "").strip())
    if env:
        return env
    settings = Path(root) / "settings.json"
    if settings.is_file():
        try:
            data = read_json(settings)
            url = data.get("feed_url", "")
            if isinstance(url, str) and url.strip():
                return url.strip()
        except (OSError, ValueError, TypeError):
            pass
    default_local = Path(root).parent / "dist" / "feed"
    if (default_local / "latest.json").is_file():
        return str(default_local)
    return DEFAULT_FEED_URL


def _download(loc, item, limit):
    name = item.get("file")
    if (not isinstance(name, str) or not name or urlsplit(name).scheme or name.startswith("/")
            or "\\" in name or ".." in name.split("/")):
        raise ValueError("行情更新文件路径无效。")
    blob = _read_resource(loc, name, limit)
    if len(blob) != item.get("size", len(blob)) or sha256(blob).hexdigest() != item.get("sha256"):
        raise ValueError(f"{name} 文件大小或 SHA-256 校验失败，已中止更新。")
    return blob


def _stage_adjustments(root, stage, loc, feed, progress, stop):
    if "adjustments" not in feed:
        return None
    item = feed["adjustments"]
    if not isinstance(item, dict) or not item.get("sha256") or not item.get("file"):
        raise ValueError("复权因子清单无效。")
    if item.get("price_date", feed["latest"]) != feed["latest"]:
        raise ValueError("复权因子与行情截止日不一致，已停止更新。")
    try:
        local = adjust.installed(root)
    except ValueError:
        local = {}  # A verified download can repair a corrupt local file.
    changed = local.get("sha256") != item["sha256"]
    info = local
    if changed:
        bulk.check_cancel(stop)
        progress("下载全市场复权因子", 0, 0)
        blob = _download(loc, item, adjust.MAX_ADJ_BYTES)
        info = adjust.install_archive(stage, blob)
        info["size"] = len(blob)
    if (item.get("format", adjust.ADJ_FORMAT) != adjust.ADJ_FORMAT
            or any(item[k] != info[k] for k in ("stock_count", "event_count", "size") if k in item)):
        raise ValueError("复权因子内容与更新清单不一致。")
    return info if changed else None


def _stage_benchmarks(root, stage, loc, feed, progress, stop):
    if "benchmarks" not in feed:
        return None
    item = feed["benchmarks"]
    if (not isinstance(item, dict) or not item.get("sha256") or not item.get("file")
            or not item.get("csv_sha256")):
        raise ValueError("指数基准清单无效。")
    if item.get("price_date", feed["latest"]) != feed["latest"]:
        raise ValueError("指数基准与行情截止日不一致，已停止更新。")
    local_path = root / references.BENCH_FILE
    if local_path.is_file():
        try:
            if sha256(local_path.read_bytes()).hexdigest() == item["csv_sha256"]:
                return None
        except OSError:
            pass
    bulk.check_cancel(stop)
    progress("下载市场基准指数（沪深300等）", 0, 0)
    blob = _download(loc, item, references.MAX_BENCH_BYTES)
    raw_csv, info = references.decode_benchmarks_archive(blob)
    if (item.get("format", references.BENCH_FORMAT) != references.BENCH_FORMAT
            or info["csv_sha256"] != item["csv_sha256"]
            or info["end"] != feed["latest"]
            or any(item[k] != info[k] for k in ("rows", "start", "end", "size") if k in item)):
        raise ValueError("指数基准内容与更新清单不一致。")
    write_bytes(stage / references.BENCH_FILE, raw_csv)
    return info


@writer("ashares")
def sync_from_feed(root: Path, feed_url: str | None = None,
                   *, progress=bulk.silent, stop=None) -> tuple[bool, str]:
    """Client one-click sync: fetch latest.json, apply missing daily patches & adjustment factors."""
    root = Path(root)
    loc = (feed_url or configured_feed_url(root)).strip()
    if not loc:
        raise ValueError(f"未配置每日行情分发源。请在设置或 {ENV_FEED_URL} 中指定 latest.json 所在目录/网址。")
    stocks, current = bulk.installed(root)
    if not current:
        raise ValueError("本地尚未安装 A 股基线日线包，请先导入基线包。")
    local_latest = current["latest"]

    progress("检查每日行情更新", 0, 0)
    raw_feed = _read_resource(loc, "latest.json", MAX_FEED_BYTES)
    try:
        feed = json.loads(raw_feed.decode("utf8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("latest.json 格式异常。") from None
    if (not isinstance(feed, dict) or feed.get("format") != FEED_FORMAT
            or feed.get("market", "ashare") != "ashare" or not isinstance(feed.get("patches", []), list)):
        raise ValueError("行情更新清单格式不受支持。")
    remote_latest = _date_field(feed, "latest")
    if remote_latest < local_latest:
        raise ValueError("更新源的末日早于本地行情，已保留本地数据。")
    patches = feed.get("patches", [])
    needed = [p for p in patches if _window(p)[1] > local_latest]
    _check_chain(needed, local_latest, remote_latest)
    verify_after = local_latest
    if patches:
        # Audit only the part covered by both the existing history and the feed.
        prior = (date.fromisoformat(current["first"]) - timedelta(days=1)).isoformat()
        verify_after = max(prior, _window(patches[0])[0])
    if needed:
        if "adjustments" not in feed and (root / adjust.ADJ_FILE).is_file():
            raise ValueError("增量清单未提供配套复权因子，已保留本地行情。")
        if "adjustments" in feed and (not isinstance(feed["adjustments"], dict)
                                      or feed["adjustments"].get("price_date") != remote_latest):
            raise ValueError("复权因子未绑定本次行情截止日，已停止更新。")
    elif verify_after < local_latest:
        bulk.check_sessions(root, root / bulk.PACK, stocks, current, verify_after, stop, strict=False)

    with bulk.stage_update(root, progress, stop) as stage:
        downloaded = []
        total = 0
        for idx, item in enumerate(needed, 1):
            bulk.check_cancel(stop)
            progress(f"下载增量补丁 ({idx}/{len(needed)})", idx, len(needed))
            blob = _download(loc, item, MAX_PATCH_BYTES)
            total += len(blob)
            dest = stage / f"{idx}.qlpatch"
            dest.write_bytes(blob)
            downloaded.append((dest, item))
        if downloaded:
            _merge(root, stage, current, downloaded, verify_after, progress, stop)
        bulk.check_cancel(stop)
        adj_info = _stage_adjustments(root, stage, loc, feed, progress, stop)
        bulk.check_cancel(stop)
        bench_info = _stage_benchmarks(root, stage, loc, feed, progress, stop)

    extras = []
    if adj_info:
        extras.append("复权因子")
    if bench_info:
        extras.append("基准指数")
    extra_note = f"并同步{'与'.join(extras)}" if extras else ""
    if needed:
        return True, f"已增量更新至 {remote_latest}{extra_note}（共拉取 {len(needed)} 个补丁，约 {total/1024:.0f} KB）"
    if adj_info and bench_info:
        return True, f"已同步全市场复权因子与基准指数（{len(bench_info['indices'])} 条指数，行情截至 {local_latest}）"
    if adj_info:
        return True, f"已同步全市场复权因子（{adj_info['stock_count']:,} 股 · {adj_info['event_count']:,} 条，行情截至 {local_latest}）"
    if bench_info:
        return True, f"已同步市场基准指数（{len(bench_info['indices'])} 条指数 · {bench_info['rows']:,} 行，截至 {bench_info['end']}）"
    return False, f"已是最新行情（截至 {local_latest}）"
