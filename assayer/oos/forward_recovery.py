"""Operator-only corrections for invalid historical forward bars.

The physical journal is immutable. A correction binds each replacement to the
original entry id and re-chains the affected suffix, including index supplements.
"""
from datetime import date
import json

from ..market import corporate_actions
from ..strategy import diagnostics, nautilus_ashare as engine
from . import forward_listing
from ..market.bulk import market_snapshot
from .coverage import require_forward_warmup
from .engine import digest, encode
from .evidence import run_wallet
from ..market.trading_days import stamp


SCHEMA = """
CREATE TABLE IF NOT EXISTS forward_recoveries (
    task TEXT PRIMARY KEY, receipt TEXT NOT NULL
);
"""


def _schedule(raw, start, actions):
    return corporate_actions.schedule(
        [r[0] for r in raw[start:]], [e for e in actions if e[0] > raw[start - 1][0]])


def references_for_marks(raw, start, actions):
    """Effective reference in yuan for each mark, including actions during a halt."""
    schedule = _schedule(raw, start, actions)
    return [corporate_actions.reference(raw[start + i - 1][4] / 100, schedule.get(i, ()))
            for i in range(len(raw) - start)]


def _verified_schedule(db, config, context, days, source):
    """Only trust reconstructed ex-date terms if the original input digest agrees."""
    from . import forward

    past = context + days[0]["warm"]
    raw = past + [day["raw"] for day in days]
    key = days[-1]["input_id"]
    actions = []
    if key != forward.input_id(raw, []) and key != digest(raw):
        if source is None:
            raise ValueError("旧账本缺少除权参考价，请提供登记时的前向行情源")
        spec = json.loads(db.execute("SELECT spec FROM tasks WHERE id=?", (config["task"],)).fetchone()[0])
        actions = forward._actions(source, spec, raw)
        adjusted = forward._adjust(source, spec, raw, actions)
        if forward.input_id(adjusted, actions) != key:
            raise ValueError("无法核对旧账本的原始公司行动，暂停前向记账")
    return _schedule(raw, len(past), actions)


def _valid_bar(row, rate, prior):
    _, opening, high, low, close, volume = row
    if not all(type(x) is int for x in row) or volume <= 0:
        return False
    try:
        engine.trading_band(prior, rate, opening / 100, high / 100, low / 100, close / 100)
    except ValueError:
        return False
    return True


def invalid_days(db, config, context, days, source):
    """Use the execution band's rules without mistaking the following day for a bad quote."""
    invalid = []
    rate = engine.limit_pct(config["symbol"])
    schedule = possible = None
    for i, item in enumerate(days):
        row = item["raw"]
        label = item["account"]["date"]
        if stamp(label) != row[0]:
            raise ValueError("前向账目日期与原始日线不一致")
        if schedule is None and ("price_reference" not in item or possible):
            schedule = _verified_schedule(db, config, context, days, source)
        if possible:
            # The bad close also contaminates a saved next-day reference. Propagate
            # the feasible interval, including ex-dates, until exact prices are supplied.
            terms = schedule.get(i, ())
            hi = corporate_actions.reference(possible[1], terms)
            try:
                lo = corporate_actions.reference(possible[0], terms)
            except ValueError:
                # A dividend can exceed the lower end of the hypothetical range.
                lo = 0.01
            # Bound a long uncertain suffix by the signed int64 cent representation.
            possible = (engine.price_limits(lo, rate)[0], engine.price_limits(min(hi, (2**63-1)/100), rate)[1])
            if not _valid_bar(row, rate, None) or row[3] / 100 < possible[0] or row[2] / 100 > possible[1]:
                invalid.append(label)
            continue
        if "price_reference" in item:
            prior = item["price_reference"]
        else:
            anchor = days[i-1]["raw"] if i else (days[0]["warm"] or context)[-1]
            prior = corporate_actions.reference(anchor[4] / 100, schedule.get(i, ()))
        if not _valid_bar(row, rate, prior):
            invalid.append(label)
            possible = engine.price_limits(prior, rate)
    return invalid


def _correction_dates(original, raw, start, actions, symbol):
    """Only a provably invalid original may change, against the corrected prefix."""
    rate = engine.limit_pct(symbol)
    references = references_for_marks(raw, start, actions)
    changed = []
    for i, prior in enumerate(references, start):
        if original[i] == raw[i]:
            continue
        if _valid_bar(original[i], rate, prior):
            raise ValueError("更正只能替换无效日线，不能修改其他有效行情")
        changed.append(date.fromisoformat(str(raw[i][0])).isoformat())
    if not changed:
        raise ValueError("更正行情未修复无效日线")
    return changed


def load(db, task):
    row = db.execute("SELECT receipt FROM forward_recoveries WHERE task=?", (task,)).fetchone()
    check = db.execute("SELECT checksum FROM integrity WHERE task=? AND item='forward_recovery'", (task,)).fetchone()
    if not row and not check:
        return None, {}
    receipt = json.loads(row[0]) if row else None
    if not receipt or not check or digest(receipt) != check[0] or receipt["task"] != task:
        raise ValueError("前向更正记录校验失败")
    replacements = receipt.pop("replacements")
    return dict(receipt, checksum=check[0]), replacements


def project(raw, replacements):
    item = json.loads(raw)
    corrected = replacements.pop(item["id"], None)
    if corrected is None:
        return item
    original = item.pop("id")
    if digest(item) != original:
        raise ValueError("前向更正所依据的原账目已损坏")
    return corrected


def _rebuild(state, config, rows, raw, actions, accounts, start, now):
    from .forward import input_id

    previous = update_id = digest(config)
    replacements, references, supplements = {}, {}, {}
    for update in state["benchmark_updates"]:
        supplements.setdefault(update["through"], []).append(update)
        if update["through"] is None:
            update_id = update["id"]

    def replace(old, **fields):
        item = dict(old, **fields, corrected_at=now)
        key = item.pop("id")
        item["id"] = digest(item)
        replacements[key] = item
        return item["id"]

    first = state["invalid_days"][0]
    prices = references_for_marks(raw, start, actions)
    for i, (mark, account) in enumerate(zip(state["days"], accounts, strict=True)):
        day = mark["account"]["date"]
        if account["date"] != day or (day < first and mark["account"] != account):
            raise ValueError("更正前的有效日账复算不一致")
        references[day] = mark["references"]
        previous = mark["id"] if day < first else replace(
            mark, previous=previous, raw=raw[start + i], price_reference=prices[i], account=account,
            input_id=input_id(rows[:start + i + 1], actions),
            benchmarks=diagnostics.index_results(accounts[:i + 1], references))
        for update in supplements.get(day, ()):
            references.update(update["references"])
            update_id = update["id"] if day < first else replace(
                update, previous=update_id, mark_id=previous,
                benchmarks=diagnostics.index_results(accounts[:i + 1], references))
    return replacements, previous


def recover(vault, task, reason):
    """Rebuild only the affected suffix, without allocating another task or final ticket."""
    receipt = _recover(vault, task, reason)
    if receipt is None:
        # Raise only after committing the review hold, without a correction receipt.
        raise ValueError(forward_listing.REVIEW)
    return receipt


def _recover(vault, task, reason):
    from . import forward, integrity as oos_integrity, intervals as oos_intervals, runtime as oos_runtime

    if not reason.strip() or len(reason) > 300 or not reason.isprintable():
        raise ValueError("请提供 1–300 字符的更正原因")
    with vault._db(True) as db:
        oos_integrity.require_completed(vault, db, task)
        oos_intervals.require_registry(db)
        state = forward.read(db, task, source=vault.forward_source)
        if not state.get("review_required") and (not state.get("invalid_days") or state.get("recovery")):
            raise ValueError("仅允许更正已确认存在无效原价日线且未更正过的前向账本")
        config, context = map(json.loads, db.execute(
            "SELECT config,context FROM registrations WHERE task=?", (task,)).fetchone())
        if state["review_required"]:
            forward_listing.pin_review(db, config, state["days"][-1] if state["days"] else None)
            return None
        manifest = oos_runtime._manifest(db, task)
        if digest(manifest) != config["manifest_id"] or digest(context) != config["source_id"]:
            raise ValueError("冻结清单或登记预热已损坏")
        spec = manifest["spec"]
        spec = dict(spec, start=config.get("warmup_start", spec["start"]))
        days = state["days"]
        past = context + days[0]["warm"]
        original = past + [m["raw"] for m in days]
        end = days[-1]["account"]["date"]
        with market_snapshot(vault.forward_source):
            raw = forward._source(vault, spec, end)
            if (len(original) != len(raw) or raw[:len(past)] != past
                    or any(a[0] != b[0] for a, b in zip(original, raw))):
                raise ValueError("更正只能替换无效日线，不能修改日期、预热或其他有效行情")
            actions = forward._actions(vault.forward_source, spec, raw)
        require_forward_warmup(vault.forward_source, spec, end, raw, actions)
        before = forward._adjust(vault.forward_source, spec, original, actions)
        if forward.input_id(before, actions) != days[-1]["input_id"]:
            raise ValueError("公司行动或冻结输入已变更，不能更正")
        dates = _correction_dates(original, raw, len(past), actions, spec["symbol"])
        rows = forward._adjust(vault.forward_source, spec, raw, actions)
        candidate = manifest["candidate"]
        simulate = oos_runtime.frozen_simulator(db, task, manifest)
        accounts = run_wallet(simulate, config, candidate, rows, len(past), raw=raw, actions=actions)
        now = forward._now().isoformat()
        changes, head = _rebuild(state, config, rows, raw, actions, accounts, len(past), now)
        if forward_listing.requires_review(db, config, days[-1], state["listing_stop"] or state["listing_pending"],
                                           vault.forward_source, forward._now().date().isoformat(), check_marks=True):
            forward_listing.pin_review(db, config, days[-1])
            return None
        receipt = dict(task=task, corrected_at=now, reason=reason, dates=dates,
                       original_head=days[-1]["id"], corrected_head=head, replacements=changes)
        db.execute("INSERT INTO forward_recoveries VALUES(?,?)", (task, encode(receipt)))
        oos_integrity.record(db, task, "forward_recovery", receipt)
        db.execute("DELETE FROM forward_health WHERE task=?", (task,))
        result = forward.read(db, task, source=vault.forward_source)
        if result["review_required"]:
            raise ValueError(forward_listing.REVIEW)
        if result.get("invalid_days") or result["days"][-1]["id"] != head:
            raise ValueError("更正后前向记录复核失败")
        return result["recovery"]
