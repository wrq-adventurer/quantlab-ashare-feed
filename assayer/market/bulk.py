"""Build and verify portable A-share daily archives. Never extract ZIP member paths."""
import csv
import json
import os
import struct
import subprocess
import time
import zipfile
import zlib
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

from .. import HTTP_USER_AGENT
from .commit import link_or_copy, publish, snapshot, writer
from .stocks import DIRECTORY_URL, fetch, parse_directory
from .series import CST, daily_window_start

URL = "https://data.tdx.com.cn/vipdoc/hsjday.zip"
# Immutable archive format identifiers retained for backward compatibility with existing .qlpack files.
FORMAT = "quantlab-cn-day-v1"
THS_FORMAT = "quantlab-cn-day-v2"
THS_URL = "https://fuyao.aicubes.cn/api/dump/market-dumps/daily-k/download-url"
PACK = Path("market/ashares/ashares.qlpack")
ROW = struct.Struct("<6I")
# Preserve large share volumes exactly, including values above the v1 uint32 limit.
THS_ROW = struct.Struct("<6Q")
MAX_ARCHIVE = 1_500_000_000
MAX_ROWS = 20_000


@dataclass(frozen=True)
class BulkJob:
    action: str
    path: str = ""
    api_key: str = field(default="", repr=False)


def provider_name(index):
    return "同花顺" if index.get("format") == THS_FORMAT else "通达信"


def layout(source):
    return (THS_ROW, "<u8") if source == "THS" else (ROW, "<u4")


def silent(*_):
    pass


def check_cancel(stop):
    if stop is not None and stop.is_set():
        raise ValueError("已取消，原有数据未改动")


def stream(src, dest, expected, progress, stop):
    if expected > MAX_ARCHIVE:
        raise ValueError("行情文件过大")
    size = 0
    while chunk := src.read(1024 * 1024):
        check_cancel(stop)
        dest.write(chunk)
        size += len(chunk)
        if size > MAX_ARCHIVE:
            raise ValueError("行情文件过大")
        progress("接收日线包", size, expected)
    if not size or (expected and size != expected):
        raise ValueError("文件未完整下载")


def download_daily(path, progress, stop):
    """Use Windows' native HTTPS client for the large, fixed publisher download."""
    progress("连接通达信日线整包", 0, 0)
    curl = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/curl.exe"
    if os.name == "nt" and curl.is_file():
        headers = path.with_suffix(".headers")
        args = [str(curl), "-q", "-fsSL", "--proto", "=https", "--connect-timeout", "20",
                "--max-time", "900", "--max-filesize", str(MAX_ARCHIVE), "-D", str(headers),
                "-o", str(path), URL]
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW) as proc:
            try:
                total = 0
                while proc.poll() is None:
                    check_cancel(stop)
                    if path.exists():
                        if not total and headers.exists():
                            for line in headers.read_text("latin1").splitlines():
                                if line.lower().startswith("content-length:"):
                                    total = int(line.partition(":")[2].strip())
                        received = path.stat().st_size
                        if received > MAX_ARCHIVE:
                            raise ValueError("下载文件过大")
                        progress("接收日线包", received, total)
                    time.sleep(0.2)
            finally:
                if proc.poll() is None:
                    proc.terminate()
            if proc.returncode:
                raise ValueError("通达信下载中断，请重试或按 I 导入离线包")
    else:
        with urlopen(Request(URL, headers={"User-Agent": HTTP_USER_AGENT}), timeout=35) as response:
            with path.open("wb") as dest:
                stream(response, dest, int(response.headers.get("Content-Length", 0)), progress, stop)
    if not zipfile.is_zipfile(path):
        raise ValueError("数据源未返回有效日线 ZIP，请按 I 导入离线包")


def get_member(archive, member, limit):
    entry = archive.getinfo(member) if isinstance(member, str) else member
    if entry.file_size <= 0 or entry.file_size > limit or entry.compress_type not in (
            zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
        raise ValueError(f"文件大小或压缩格式异常 {entry.filename}")
    return archive.read(entry)


def day_string(n):
    return date.fromisoformat(str(int(n))).isoformat()


@lru_cache(maxsize=1)
def calendar():
    import numpy as np
    dates = np.zeros(21010101 - 19900101, dtype=bool)
    d = date(1990, 1, 1)
    while d.year <= 2100:
        dates[d.year * 10000 + d.month * 100 + d.day - 19900101] = True
        d += timedelta(days=1)
    return dates


def normalize(raw, code, cutoff, tdx, source="TDX"):
    """TDX rows contain date, OHLC in cents, amount, share volume and flags."""
    import numpy as np
    width = 8 if tdx else 6
    row, dtype = layout(source)
    if not raw or len(raw) % (32 if tdx else row.size):
        raise ValueError(f"{code} 日线记录不完整")
    rows = np.frombuffer(raw, dtype=dtype).reshape(-1, width)
    if tdx:
        rows = rows[:, [0, 1, 2, 3, 4, 6]]
        rows = rows[rows[:, 0] <= cutoff]
        if not len(rows):
            return None, None
    t, o, h, l, c, _ = rows.T
    if (len(rows) > MAX_ROWS or t.min() < 19900101 or t.max() > cutoff or t.max() >= 21010101
            or h.max() > 4294967295 or rows[:, 5].max() > 2**63 - 1
            or not calendar()[t-19900101].all() or (t[1:] <= t[:-1]).any()
            or (l == 0).any() or (l > o).any() or (l > c).any() or (h < o).any() or (h < c).any()):
        raise ValueError(f"{code} 日期、顺序或价格异常")
    data = rows.tobytes() if tdx else raw
    return data, dict(start=day_string(t[0]), end=day_string(t[-1]), count=len(t), days=len(t),
                      sha256=sha256(data).hexdigest(), source=source, period="1d", code=code)


def coverage(stocks, entries):
    dates = Counter(r["end"] for r in entries.values())
    latest = max(dates)
    return dict(first=min(r["start"] for r in entries.values()), latest=latest,
                latest_count=dates[latest], total=sum(r["count"] for r in entries.values()),
                exchanges=dict(Counter(code[:2] for code in entries)),
                missing=sorted(stocks.keys()-entries.keys()),
                lagging=sorted(k for k, r in entries.items() if r["end"] < latest))


def require_latest_coverage(stocks, count):
    if count < len(stocks) * 0.90:
        raise ValueError(f"当日日线覆盖过低（{count}/{len(stocks)}），已停止更新。")


def write_index(out, directory, stamp, stocks, entries, source="TDX"):
    if len(entries) < len(stocks) * 0.90:
        raise ValueError("可用日线覆盖过低，已停止导入")
    fmt, url = (THS_FORMAT, THS_URL) if source == "THS" else (FORMAT, URL)
    index = dict(format=fmt, date=stamp, directory_sha256=sha256(directory).hexdigest(),
                 source=url, directory_source=DIRECTORY_URL, feeds=entries, **coverage(stocks, entries))
    out.writestr("directory.json", directory)
    out.writestr("index.json", json.dumps(index, ensure_ascii=False).encode("utf8"))


def build_pack(source, target, directory, stamp, progress=silent, stop=None):
    """Stage TDX rows before determining the market-wide last trading day."""
    stocks = parse_directory(directory)
    now = datetime.now(CST)
    cutoff = int((now.date() if now.hour >= 16 else now.date()-timedelta(days=1)).strftime("%Y%m%d"))
    entries = {}
    with zipfile.ZipFile(source) as archive, zipfile.ZipFile(
            target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2) as out:
        candidates = {}
        for item in archive.infolist():
            name = item.filename.replace(chr(92), "/").lower().rsplit("/", 1)[-1]
            code = name[:-4]
            if not name.endswith(".day") or code not in stocks:
                continue
            if code in candidates:
                raise ValueError(f"重复代码 {code}")
            candidates[code] = item
        if len(candidates) < len(stocks) * 0.90:
            raise ValueError("未找到完整沪深京日线，请使用 hsjday.zip 或 .qlpack")
        for i, (code, item) in enumerate(candidates.items(), 1):
            check_cancel(stop)
            raw = get_member(archive, item, MAX_ROWS * 32)
            data, meta = normalize(raw, code, cutoff, True)
            if data:
                out.writestr(code + ".bin", data)
                entries[code] = meta
            if i % 100 == 0 or i == len(candidates):
                progress("解析沪深京日线", i, len(candidates))
        write_index(out, directory, stamp, stocks, entries)


def header(archive):
    data = get_member(archive, "directory.json", 4_000_000)
    index = json.loads(get_member(archive, "index.json", 8_000_000))
    if index["format"] not in (FORMAT, THS_FORMAT) or sha256(data).hexdigest() != index["directory_sha256"]:
        raise ValueError("数据包格式或名录校验失败")
    date.fromisoformat(index["date"])
    stocks = parse_directory(data)
    entries = index["feeds"]
    ths = index["format"] == THS_FORMAT
    source = "THS" if ths else "TDX"
    if index["source"] != (THS_URL if ths else URL) or any(
            r["source"] != source for r in entries.values()):
        raise ValueError("日线来源与数据包格式不一致")
    if len(entries) < 0.90 * len(stocks) or not entries.keys() <= stocks.keys():
        raise ValueError("日线与名录不匹配")
    expected = {"directory.json", "index.json"} | {k + ".bin" for k in entries}
    if len(archive.infolist()) != len(expected) or set(archive.namelist()) != expected:
        raise ValueError("数据包文件清单不匹配")
    if any(index[k] != v for k, v in coverage(stocks, entries).items()):
        raise ValueError("行情覆盖报告与清单不符")
    return stocks, index


def verify(path, progress=silent, stop=None):
    today = int(datetime.now(CST).strftime("%Y%m%d"))
    with zipfile.ZipFile(path) as archive:
        stocks, index = header(archive)
        n = len(index["feeds"])
        for i, (code, meta) in enumerate(index["feeds"].items(), 1):
            check_cancel(stop)
            row, _ = layout(meta["source"])
            raw = get_member(archive, code + ".bin", MAX_ROWS * row.size)
            _, truth = normalize(raw, code, today, False, meta["source"])
            if truth != meta:
                raise ValueError(f"{code} 行情或校验值不匹配")
            if i % 100 == 0 or i == n:
                progress("逐股核对时间、价格和校验值", i, n)
    return stocks, index


def prepare_pack(path, progress, stop):
    """Verify even discarded rows, then trim in the job's temporary directory."""
    import numpy as np
    stocks, index = verify(path, progress, stop)
    start = daily_window_start(index["latest"])
    if index["first"] >= start:
        return path, stocks, index

    lower = int(start.replace("-", ""))
    upper = int(index["latest"].replace("-", ""))
    trimmed = path.with_name("recent.qlpack")
    source = "THS" if index["format"] == THS_FORMAT else "TDX"
    row, dtype = layout(source)
    entries = {}
    n = len(index["feeds"])
    with zipfile.ZipFile(path) as archive, zipfile.ZipFile(
            trimmed, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2) as out:
        for i, (code, meta) in enumerate(index["feeds"].items(), 1):
            check_cancel(stop)
            if meta["end"] >= start:
                raw = get_member(archive, code + ".bin", MAX_ROWS * row.size)
                if meta["start"] < start:
                    dates = np.frombuffer(raw, dtype=dtype).reshape(-1, 6)[:, 0]
                    offset = int(dates.searchsorted(lower)) * row.size
                    raw, meta = normalize(raw[offset:], code, upper, False, source)
                out.writestr(code + ".bin", raw)
                entries[code] = meta
            if i % 100 == 0 or i == n:
                progress("保留近 10 年日线", i, n)
        directory = get_member(archive, "directory.json", 4_000_000)
        write_index(out, directory, index["date"], stocks, entries, source)
    stocks, recent = verify(trimmed, progress, stop)
    if recent["first"] < start or recent["latest"] != index["latest"]:
        raise ValueError("近 10 年日线范围校验失败")
    return trimmed, stocks, recent


@lru_cache(maxsize=3)
def cached_header(path, modified, size, inode):
    with zipfile.ZipFile(path) as archive:
        return header(archive)


def market_snapshot(root):
    """Keep related price and factor reads on the same installed data."""
    return snapshot((Path(root) / PACK).parent)


def installed(root):
    path = Path(root) / PACK
    with snapshot(path.parent):
        try:
            stat = path.stat()
        except FileNotFoundError:
            return {}, {}
        return cached_header(path, stat.st_mtime_ns, stat.st_size, stat.st_ino)


def daily(root, code):
    try:
        return installed(root)[1].get("feeds", {}).get(code)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile):
        return None


def _verified_member(archive, code, meta):
    row, _ = layout(meta["source"])
    raw = get_member(archive, code + ".bin", MAX_ROWS * row.size)
    if sha256(raw).hexdigest() != meta["sha256"] or len(raw) != meta["count"] * row.size:
        raise ValueError(f"{code} 行情校验失败，请重新导入")
    return raw


def packed_rows(archive, code, meta):
    import numpy as np
    _, dtype = layout(meta["source"])
    return np.frombuffer(_verified_member(archive, code, meta), dtype=dtype).reshape(-1, 6)


def verified_daily_bytes(root, code, meta):
    path = Path(root) / PACK
    try:
        with snapshot(path.parent), zipfile.ZipFile(path) as archive:
            return _verified_member(archive, code, meta)
    except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
        raise ValueError(f"{code} 行情包损坏，请重新导入") from exc


def read_rows(root, code, meta):
    return layout(meta["source"])[0].iter_unpack(verified_daily_bytes(root, code, meta))


def check_sessions(root, path, stocks, index, after, stop, *, strict=None):
    from .history import SessionCheck
    coverage = SessionCheck(root, after, index["latest"], stocks, strict=strict)
    with zipfile.ZipFile(path) as archive:
        for code in stocks:
            check_cancel(stop)
            meta = index["feeds"].get(code)
            coverage.check(code, packed_rows(archive, code, meta) if meta else None)


def _protect_history(target, incoming, index, progress, stop):
    """Price corrections and new bars are allowed. Every retained date must survive."""
    lower = daily_window_start(index["latest"])
    cutoff = int(lower.replace("-", ""))
    with zipfile.ZipFile(target) as previous, zipfile.ZipFile(incoming) as candidate:
        _, old = header(previous)
        if old["latest"] > index["latest"]:
            raise ValueError("新文件的末日早于现有整包，已保留原有数据")
        total = len(old["feeds"])
        for i, (code, meta) in enumerate(old["feeds"].items(), 1):
            check_cancel(stop)
            if i % 100 == 0 or i == total:
                progress("核对近 10 年逐股历史覆盖", i, total)
            new = index["feeds"].get(code)
            if meta["end"] < lower or new == meta:
                continue
            dates = packed_rows(previous, code, meta)[:, 0]
            retained = dates[dates.searchsorted(cutoff):]
            if not len(retained):
                continue
            if not new:
                raise ValueError(f"新整包缺少 {code} 的历史行情，已保留原有数据")
            available = packed_rows(candidate, code, new)[:, 0]
            missing = set(retained.tolist()).difference(available.tolist())
            if missing:
                raise ValueError(f"新整包缺少 {code} 在 {day_string(min(missing))} 的行情，已保留原有数据")
    return old["latest"]


def report(folder, stocks, index):
    from ..core.file_io import write_json
    write_json(folder / "coverage.json", {k: v for k, v in index.items() if k != "feeds"})
    with (folder / "coverage.csv").open("w", newline="", encoding="utf-8-sig") as out:
        writer = csv.writer(out)
        writer.writerow(["交易所", "代码", "简称", "日线根数", "起始日", "末日", "状态"])
        for code, stock in stocks.items():
            meta = index["feeds"].get(code, {})
            status = "未取得日线" if not meta else "止于更早日期" if meta["end"] < index["latest"] else "已核验"
            name = stock.name
            writer.writerow([code[:2].upper(), code[2:], name if name[0] not in "=+-@" else "'" + name,
                             meta.get("count", 0), meta.get("start", ""), meta.get("end", ""), status])


@contextmanager
def stage_update(root, progress, stop):
    """Build a private market view for reports and examples, then publish once."""
    from . import adjust

    folder = (root / PACK).parent
    folder.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder.parent, prefix=".stage-") as scratch:
        stage = Path(scratch)
        prepared = (stage / PACK).parent
        prepared.mkdir(parents=True)
        references = ("suspensions.csv", "universe.csv", "benchmarks.csv")
        for name in ("suspensions.csv", "universe.csv", "calendar.csv"):
            if (folder / name).is_file():
                link_or_copy(folder / name, prepared / name)
        yield stage
        check_cancel(stop)
        paths = (PACK, adjust.ADJ_FILE)
        files = {path.name: stage / path for path in paths if (stage / path).is_file()}
        for name in references:
            dest, src = prepared / name, folder / name
            if dest.is_file() and (not src.exists() or dest.read_bytes() != src.read_bytes()):
                files[name] = dest
        if not files:
            return
        if PACK.name in files or adjust.ADJ_FILE.name in files:
            for path in paths:
                if path.name not in files and (root / path).is_file():
                    link_or_copy(root / path, stage / path)
            if adjust.ADJ_FILE.name in files:
                try:
                    previous = adjust.load(root)[0]
                except ValueError:
                    previous = {}  # A valid archive can replace an unreadable local file.
                adjust.check_history(previous, adjust.load(stage)[0], installed(stage)[1]["latest"])
            if PACK.name in files:
                report(prepared, *installed(stage))
                for name in ("coverage.json", "coverage.csv"):
                    files[name] = prepared / name
            update_examples(stage, progress)
            files["examples.json"] = prepared / "examples.json"
        check_cancel(stop)
        publish(folder, files)
        cached_header.cache_clear()
        adjust.clear_cache()


@writer("ashares")
def import_all(root, source=None, progress=silent, stop=None, *, hithink_key=None):
    """Download or stage a local ZIP. A failed or interrupted job cannot replace active data."""
    from . import adjust

    root = Path(root)
    target = root / PACK
    with stage_update(root, progress, stop) as folder:
        src = folder / "input.zip"
        ready = folder / "out.qlpack"
        if hithink_key is not None:
            from .hithink_pack import stage_market
            stage_market(root, src, hithink_key, progress, stop)
        elif source:
            path = Path(source)
            if not path.is_file():
                raise ValueError("找不到行情文件，请检查路径")
            with path.open("rb") as response, src.open("wb") as dest:
                stream(response, dest, path.stat().st_size, progress, stop)
        else:
            download_daily(src, progress, stop)
        if not zipfile.is_zipfile(src):
            raise ValueError("文件格式不正确，请使用 .qlpack 或 hsjday.zip")
        with zipfile.ZipFile(src) as archive:
            packed = "index.json" in archive.namelist()
        if packed:
            ready = src
        else:
            progress("载入巨潮 A 股名录", 0, 0)
            listing = root / "market/cn/directory.json"
            if source and listing.exists():
                from ..core.file_io import read_json
                local = read_json(listing)
                directory = local["data"].encode("utf8")
                stamp = local["date"]
                if sha256(directory).hexdigest() != local["sha256"]:
                    raise ValueError("当前名录校验失败，请先更新")
            else:
                directory = fetch(DIRECTORY_URL)
                stamp = datetime.now(CST).date().isoformat()
            build_pack(src, ready, directory, stamp, progress, stop)
        ready, stocks, index = prepare_pack(ready, progress, stop)
        check_cancel(stop)
        ready.replace(folder / PACK)
        if hithink_key is not None:
            adjust.sync_from_hithink(folder, hithink_key, progress=progress, stop=stop)
        previous = None
        if target.exists():
            try:
                previous = _protect_history(target, folder / PACK, index, progress, stop)
            except (KeyError, TypeError, AttributeError, zipfile.BadZipFile) as exc:
                raise ValueError("原整包无法核对，已停止覆盖并保留原有数据") from exc
        if previous != index["latest"]:
            require_latest_coverage(stocks, index["latest_count"])
            if previous:
                check_sessions(root, folder / PACK, stocks, index, previous, stop)
            if (root / adjust.ADJ_FILE).is_file() and not (folder / adjust.ADJ_FILE).is_file():
                raise ValueError("本地已安装复权因子，请使用配套的每日更新或同花顺整包，原行情已保留。")
    return index


def update_examples(root, progress=silent):
    from .stocks import SEEDS
    from ..strategy.tape import record
    from ..core.file_io import write_json
    from ..strategy.results import Result, TEMPLATES
    result = {}
    for i, code in enumerate(SEEDS):
        meta = daily(root, code)
        if meta and meta["count"] > max(spec.slow for spec in TEMPLATES):
            progress("计算双均线示例", i, len(SEEDS))
            result[code] = [asdict(Result.measure(record(spec, code, root))) for spec in TEMPLATES]
    write_json((root / PACK).with_name("examples.json"), result)


def export_all(root, progress=silent, stop=None):
    root = Path(root)
    source = root / PACK
    if not source.exists():
        raise ValueError("请先导入全市场日线")
    folder = root / "exports"
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as scratch:
        temp = Path(scratch) / "daily.qlpack"
        with snapshot(source.parent), source.open("rb") as infile, temp.open("wb") as dest:
            stream(infile, dest, source.stat().st_size, progress, stop)
        temp, _, index = prepare_pack(temp, progress, stop)
        target = folder / ("A股日线-" + index["latest"] + ".qlpack")
        check_cancel(stop)
        temp.replace(target)
    return target
