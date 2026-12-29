"""Keep the close that determined the first scored open outside the account ledger."""
from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite

from ..market.series import CST


def _readings(rows):
    for buy, sell in zip(*rows, strict=True):
        yield tuple((float(left) if isfinite(left) else None,
                     float(right) if isfinite(right) else None, bool(met))
                    for left, right, met in (buy, sell))


def record_signals(days, signals, dates, start):
    # Take exactly one extra close. It is never an account day, event or return.
    offset = max(0, start - 1)
    readings = _readings([zip(left.iloc[offset:], right.iloc[offset:], met.iloc[offset:], strict=True)
                          for left, right, met in signals])
    if start:
        days[0]["prior_signal"] = dict(date=dates.iloc[start-1].date().isoformat(), signal=next(readings))
    for day, signal in zip(days, readings, strict=True):
        day["signal"] = signal


@dataclass(frozen=True, slots=True)
class PriorClose:
    time: datetime
    signal: tuple

    @classmethod
    def read(cls, days):
        if not days:
            raise ValueError("回放缺少计分日")
        if any("prior_signal" in d for d in days[1:]):
            raise ValueError("预热信号仅能出现在计分首日")
        if "prior_signal" not in days[0]:
            return None
        raw = days[0]["prior_signal"]
        try:
            stamp = date.fromisoformat(raw["date"])
            signals = tuple(map(tuple, raw["signal"]))
            valid = (set(raw) == {"date", "signal"} and stamp.isoformat() == raw["date"]
                     and raw["date"] < days[0]["date"] and len(signals) == 2
                     and all(len(row) == 3 and type(row[2]) is bool
                             and all(v is None or (type(v) in (float, int) and isfinite(v)) for v in row[:2])
                             for row in signals))
        except (KeyError, TypeError, ValueError, OverflowError):
            valid = False
        if not valid:
            raise ValueError("首日开盘信号日期或指标值无效")
        return cls(datetime(stamp.year, stamp.month, stamp.day, 15, tzinfo=CST), signals)

    def snapshot(self):
        return dict(date=self.time.date().isoformat(), signal=self.signal)


def check_prior(days, previous_stamp, runtime):
    if not runtime.get("prior_signal"):
        raise ValueError("评估环境缺少首日信号契约")
    stored = PriorClose.read(days)
    actual = stored.time.date() if stored else None
    expected = date.fromisoformat(str(previous_stamp)) if previous_stamp else None
    if actual != expected:
        raise ValueError("首日信号与计分前最后一根日线不一致")
