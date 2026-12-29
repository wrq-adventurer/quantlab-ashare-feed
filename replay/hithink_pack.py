"""Stream a HiThink daily Parquet dump into a checked local A-share pack."""
from datetime import date, datetime, time, timedelta
from pathlib import Path
import zipfile

from . import bulk, hithink
from .hithink import ServiceError
from .series import CST
from .stocks import parse_directory


_QUERY = """
    SELECT thscode, currency, "interval", adjusted, date_ms,
           strftime(make_timestamp_ms(CAST(date_ms AS BIGINT) + 28800000), '%Y%m%d')::INTEGER AS day,
           open_price, high_price, low_price, close_price, volume
    FROM read_parquet(?)
    WHERE date_ms IS NULL OR (date_ms >= ? AND date_ms < ?)
    ORDER BY thscode, date_ms
"""


def _feeds(db, path, symbols, lower_ms, upper_ms, stop):
    """Stream sorted groups across chunk boundaries without loading the entire market."""
    import numpy as np
    cursor = db.execute(_QUERY, [str(path), lower_ms, upper_ms])
    current, buf = None, bytearray()
    while True:
        bulk.check_cancel(stop)
        chunk = cursor.fetch_df_chunk(32)
        if chunk.empty:
            break
        chunk = chunk[chunk["thscode"].isin(symbols)]
        if chunk.empty:
            continue
        if (chunk.isna().any().any() or (chunk["currency"] != "CNY").any()
                or (chunk["interval"] != "1d").any() or (chunk["adjusted"] != "none").any()
                or ((chunk["date_ms"] + 28800000) % 86400000 != 0).any()):
            raise ServiceError("同花顺日线的币种、周期、复权方式、日期或字段不符合约定")
        prices = chunk[["open_price", "high_price", "low_price", "close_price"]].to_numpy(dtype="float64") * 100
        cents = np.rint(prices)
        volume = chunk["volume"].to_numpy(dtype="float64")
        if (not np.isfinite(prices).all() or (np.abs(prices - cents) > 0.0001).any()
                or (cents <= 0).any() or (cents > 4294967295).any()
                or not np.isfinite(volume).all() or (volume != np.floor(volume)).any()
                or (volume < 0).any() or (volume >= 2**53).any()):
            raise ServiceError("同花顺价格或成交量异常，已停止导入")
        rows = np.empty((len(chunk), 6), dtype="<u8")
        rows[:, 0], rows[:, 1:5], rows[:, 5] = chunk["day"], cents, volume
        codes = chunk["thscode"].to_numpy()
        ends = [*(np.flatnonzero(codes[1:] != codes[:-1]) + 1), len(codes)]
        begin = 0
        for end in ends:
            code = symbols[codes[begin]]
            if current is not None and code != current:
                yield current, bytes(buf)
                buf.clear()
            current = code
            buf.extend(rows[begin:end].tobytes())
            if len(buf) > bulk.MAX_ROWS * bulk.THS_ROW.size:
                raise ServiceError("单股日线条数异常")
            begin = end
    if current:
        yield current, bytes(buf)


def _next_midnight_ms(day):
    midnight = datetime.combine(day + timedelta(days=1), time.min, tzinfo=CST)
    return int(midnight.timestamp()) * 1000


def parquet_feeds(path, stocks, stop, *, after=None):
    """Stream the full market or just the sessions after the published cutoff."""
    try:
        import duckdb
    except ImportError:
        raise ServiceError("缺少 DuckDB，请安装项目依赖。") from None
    symbols = {c[2:] + "." + c[:2].upper(): c for c in stocks}
    now = datetime.now(CST)
    end = now.date() if now.hour >= 16 else now.date() - timedelta(days=1)
    cutoff = int(end.strftime("%Y%m%d"))
    lower_ms = _next_midnight_ms(date.fromisoformat(after)) if after is not None else -(2**63)
    config = {"threads": "2", "memory_limit": "768MB", "temp_directory": str(Path(path).parent / "sort")}
    try:
        with duckdb.connect(config=config) as db:
            # Textual owns the terminal. Only its progress callback should draw here.
            db.execute("SET enable_progress_bar_print = false")
            for code, raw in _feeds(db, path, symbols, lower_ms, _next_midnight_ms(end), stop):
                bulk.check_cancel(stop)
                raw, meta = bulk.normalize(raw, code, cutoff, False, "THS")
                yield code, raw, meta
    except duckdb.Error:
        raise ServiceError("同花顺 Parquet 文件解析失败，请检查文件格式和磁盘空间。") from None


def convert(path, target, directory, stamp, progress=bulk.silent, stop=None):
    stocks = parse_directory(directory)
    entries = {}
    progress("整理同花顺全市场日线", 0, len(stocks))
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2) as out:
        for code, raw, meta in parquet_feeds(path, stocks, stop):
            out.writestr(code + ".bin", raw)
            entries[code] = meta
            if len(entries) % 50 == 0:
                progress("转换同花顺日线", len(entries), len(stocks))
        bulk.write_index(out, directory, stamp, stocks, entries, "THS")


def stage_market(root, target, key, progress, stop):
    parquet = target.with_name("daily.parquet")
    hithink._download(parquet, key, progress, stop)
    bulk.check_cancel(stop)
    progress("核对巨潮 A 股名录", 0, 0)
    directory, stamp = hithink._directory(root)
    bulk.check_cancel(stop)
    convert(parquet, target, directory, stamp, progress, stop)
