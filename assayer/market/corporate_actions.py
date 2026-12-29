"""Ex-date adjustments for an independent, fully funded, long-only cash account."""
from bisect import bisect_left
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite, prod


def parse_event(row):
    """Check each source row before combining entitlements on the same date."""
    if not isinstance(row, (list, tuple)) or len(row) != 5:
        raise ValueError("公司行动记录须包含日期和四个数值")
    day, *terms = row
    if type(day) is not int or len(str(day)) != 8:
        raise ValueError("公司行动日期须为 YYYYMMDD 整数")
    date.fromisoformat(str(day))
    if any(type(x) not in (int, float) or not isfinite(x) for x in terms):
        raise ValueError("公司行动参数必须为有限数值")
    dividend, bonus, ratio, price = map(float, terms)
    if min(dividend, ratio, price) < 0 or bonus <= -1 or (ratio and not price):
        raise ValueError(f"{day} 公司行动参数无效")
    return day, dividend, bonus, ratio, price


def group_events(events):
    """Same-date records share a base. Different dates compound in effective order."""
    grouped = {}
    for row in events:
        day, *values = parse_event(row)
        dividend, bonus, ratio, price = map(lambda x: Decimal(str(x)), values)
        d, b, r, cost = grouped.get(day, (Decimal(0),) * 4)
        grouped[day] = d + dividend, b + bonus, r + ratio, cost + ratio * price
    for day, (dividend, bonus, ratio, cost) in sorted(grouped.items()):
        if bonus <= -1:
            raise ValueError(f"{day} 合并后的送转比例无效")
        yield day, (dividend, bonus, ratio, cost / ratio if ratio else Decimal(0))


def schedule(dates, events):
    """The caller includes only events after the last warm-up close."""
    result = {}
    for day, terms in group_events(events):
        i = bisect_left(dates, day)
        if i == len(dates):
            break
        result.setdefault(i, []).append((day, *terms))
    return result


def reference(previous, terms):
    if previous is None:
        return None
    value = Decimal(str(previous))
    for day, dividend, bonus, ratio, price in terms:
        value = (value - dividend + ratio * price) / (1 + bonus + ratio)
        if not isfinite(float(value)) or float(value) <= 0:
            raise ValueError(f"{day} 除权参考价无效")
    return float(value)


def factors(previous, terms):
    """Price and volume multipliers across one or more ex-dates before reopening."""
    if not isfinite(previous) or previous <= 0:
        raise ValueError("缺少有效的除权前收盘价")
    price = reference(previous, terms) / previous
    volume = float(prod(1 + bonus + ratio for _, _, bonus, ratio, _ in terms))
    if not all(isfinite(x) and x > 0 for x in (price, volume)):
        raise ValueError("公司行动复权因子无效")
    return price, volume


def settle(shares, cash, terms):
    """Pay gross dividends, round shares down, subscribe only with available cash."""
    journal = []
    money = Decimal(str(cash))
    cent = Decimal("0.01")
    for day, dividend, bonus, ratio, price in terms:
        if not shares:
            break
        paid = (shares * dividend).quantize(cent, rounding=ROUND_HALF_UP)
        money += paid
        converted = int(shares * (1 + bonus))
        entitled = int(shares * ratio)
        subscribed = min(entitled, int(money // price)) if entitled else 0
        cost = (subscribed * price).quantize(cent, rounding=ROUND_HALF_UP)
        money -= cost
        journal.append(dict(ex_day=day, before=shares, dividend=float(paid),
                            bonus=converted - shares, rights=subscribed,
                            declined=entitled - subscribed, cost=float(cost),
                            after=converted + subscribed))
        shares = converted + subscribed
    return journal
