"""Independent daily sessions and full-day suspensions for snapshots and paper accounts."""
import csv
from datetime import date, timedelta
from pathlib import Path

from . import bulk
from .. import ROOT
from .stocks import is_stock


def iso_day(text):
    if date.fromisoformat(text).isoformat() != text:
        raise ValueError("日期须为 YYYY-MM-DD")
    return text


def records(path, fields):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != fields.split(","):
            raise ValueError(f"{path.name} 表头须为 {fields}")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"{path.name} 第 {reader.line_num} 行字段数量不符")
            yield [x.strip() for x in row.values()]


def stamp(day):
    return int(day.replace("-", ""))


def calendar_flags(root):
    path = Path(root) / "market" / "ashares" / "calendar.csv"
    if not path.exists():
        return None
    flags = {}
    for day, flag in records(path, "date,is_open"):
        if flag not in ("0", "1") or iso_day(day) in flags:
            raise ValueError("交易日历有重复日期或无效开市标志")
        flags[day] = flag == "1"
    return flags


def suspensions(root, start, end, symbols):
    path = Path(root) / "market" / "ashares" / "suspensions.csv"
    halted = {}
    if path.exists():
        for symbol, day in records(path, "symbol,date"):
            if not is_stock(symbol):
                raise ValueError("停牌股票代码无效")
            if start <= iso_day(day) <= end and symbol in symbols:
                days = halted.setdefault(symbol, set())
                if stamp(day) in days:
                    raise ValueError("停牌日重复")
                days.add(stamp(day))
    return halted


def _proxy(root, start, end, excluded):
    """Use other securities only for a rehearsal without an operator calendar."""
    last = date.fromisoformat(end)
    while last.weekday() >= 5:
        last -= timedelta(days=1)
    if last.isoformat() < start:
        return []
    for source in dict.fromkeys((root, ROOT)):
        feeds = bulk.installed(source)[1].get("feeds", {})
        candidates = [code for code, meta in feeds.items() if code not in excluded
                      and meta["start"] <= start and meta["end"] >= last.isoformat()]
        if len(candidates) < 3:
            continue
        sample = sorted(candidates, key=lambda code: (-feeds[code]["count"], code))[:12]
        lo, hi = stamp(start), stamp(end)
        return sorted({row[0] for code in sample for row in bulk.read_rows(source, code, feeds[code])
                       if lo <= row[0] <= hi})
    raise ValueError("缺少覆盖该时段的独立行情，请提供 calendar.csv 交易日历")


def sessions(root, flags, start, end, rehearsal, excluded):
    """Both endpoints inclusive. A calendar must explicitly identify closed days too."""
    if flags is None:
        if not rehearsal:
            raise ValueError("正式评估需提供独立交易日历 market/ashares/calendar.csv")
        return _proxy(root, start, end, excluded)
    result = []
    current = date.fromisoformat(start)
    while current.isoformat() <= end:
        key = current.isoformat()
        if key not in flags:
            raise ValueError(f"交易日历未覆盖 {key}，请显式标注开市或休市")
        if flags[key]:
            result.append(stamp(key))
        current += timedelta(days=1)
    return result
