"""A registered account may observe only one listing of a stock code."""
from datetime import date, timedelta
import json

from .market_history import History
from .oos_coverage import sealed_listing
from .oos_engine import digest, encode


SCHEMA = """
CREATE TABLE IF NOT EXISTS listing_stops (task TEXT PRIMARY KEY, entry TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS listing_revisions (
    task TEXT NOT NULL, effective TEXT NOT NULL, entry TEXT NOT NULL, PRIMARY KEY(task,effective)
);
CREATE TRIGGER IF NOT EXISTS immutable_listing_revisions_INSERT BEFORE INSERT ON listing_revisions
    WHEN EXISTS (SELECT 1 FROM listing_revisions WHERE task=NEW.task AND effective=NEW.effective)
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
"""


def registration_start(start, sealed, live):
    """Only a strictly later, effective listing can supersede a known delisting."""
    events = (sealed, live)
    delisted = max((day for day, kind in events if kind == "delist"), default=None)
    listed = max((day for day, kind in events if kind == "list"), default=None)
    if delisted and (not listed or listed <= delisted):
        raise ValueError("前向登记时已确认退市，缺少之后已生效且已披露的重新上市记录")
    return max(start, listed) if listed else start


def check_registration(db, config, context):
    """Reject unsafe historical registrations without rewriting their original accounts."""
    coverage = config.get("warmup_coverage", {})
    sealed = coverage.get("sealed_listing")
    if sealed is None or sealed[1] == "list":
        # Check the original stop even when an old receipt retained only a same-day listing.
        row = db.execute("SELECT data,fingerprint FROM sealed WHERE task=?", (config["task"],)).fetchone()
        if not row or digest(hidden := json.loads(row[0])) != row[1]:
            raise ValueError("前向登记缺少可信的封存上市记录")
        sealed = sealed_listing(hidden, config["symbol"])
    listed = coverage.get("listed_on")
    first = date.fromisoformat(str(context[0][0])).isoformat()
    start = config.get("warmup_start", first)
    floor = registration_start(start, sealed, (listed, "list") if listed else (None, None))
    if start < floor or first < floor:
        raise ValueError("前向登记的预热行情跨越已确认的上市轮次，暂停记账")


def _previous_day(effective):
    return (date.fromisoformat(effective) - timedelta(days=1)).isoformat()


def read(db, config):
    task = config["task"]
    row = db.execute("SELECT entry FROM listing_stops WHERE task=?", (task,)).fetchone()
    check = db.execute("SELECT checksum FROM integrity WHERE task=? AND item='listing_stop'", (task,)).fetchone()
    done = db.execute("SELECT checksum FROM integrity WHERE task=? AND item='listing_complete'", (task,)).fetchone()
    revisions = db.execute("SELECT effective,entry FROM listing_revisions WHERE task=? ORDER BY effective DESC",
                           (task,)).fetchall()
    stamps = dict(db.execute("SELECT item,checksum FROM integrity WHERE task=? AND item GLOB 'listing_revision/*'",
                             (task,)))
    if not row and not check and not done and not revisions and not stamps:
        return None
    item = json.loads(row[0]) if row else None
    if not item or not check or digest(item) != check[0] or item["registration"] != digest(config):
        raise ValueError("前向上市轮次终止记录校验失败")
    if len(revisions) != len(stamps):
        raise ValueError("前向上市边界修订凭证缺失或状态不符")
    # Completion can refer to the original stop or to a shortened catch-up period.
    # A subsequent revision must never reopen an already stopped wallet.
    completed = done[0] if done else None
    pending = "catchup_through" in item
    if pending and item["catchup_through"] != _previous_day(item["effective"]):
        raise ValueError("前向上市边界补记日期不符")
    if pending and completed == check[0]:
        pending, completed = False, None
    for effective, raw in revisions:
        revision = json.loads(raw)
        if (not isinstance(revision, dict) or revision.get("effective") != effective
                or effective >= item["effective"] or revision.get("registration") != item["registration"]
                or revision.get("previous") != digest(item)
                or digest(revision) != stamps.get("listing_revision/" + effective)):
            raise ValueError("前向上市边界修订校验失败")
        if "catchup_through" in revision and (
                not pending or revision["catchup_through"] != _previous_day(effective)):
            raise ValueError("前向上市边界修订不能延长或重新开启补记")
        item = revision
        pending = "catchup_through" in item
        if pending and completed == digest(item):
            pending, completed = False, None
    if completed is not None:
        raise ValueError("前向退市前补记凭证不一致")
    if pending:
        return dict(item, pending=True)
    return item


def transition(root, config, start, available, *, known_by=None):
    """A historical correction can observe disclosures later than the last ledger day."""
    history = History(root, prices=False)
    symbol = config["symbol"]
    boundary = history.listing_boundary(symbol, start, available, known_by=known_by)
    effective, kind = history.listing(symbol, available, known_by=known_by)
    if boundary:
        return (*boundary, effective if kind == "list" and effective > boundary[0] else None)
    coverage = config.get("warmup_coverage", {})
    sealed, state = coverage.get("sealed_listing", (None, None))
    if state == "list" and effective and effective < sealed and not coverage.get("listed_on"):
        # The independent feed can lag behind the cycle confirmed at final close.
        return None
    if kind == "delist":
        return effective, kind, None
    original = coverage.get("listed_on")
    if original and effective != original:
        raise ValueError("登记时的上市记录缺失或已变更，暂停前向记账")
    return None


REVIEW = "前向预热、登记或历史日账跨越上市轮次，暂停更正和记账，请管理员人工核查"


def registration_conflict(history, config, start, known_by):
    """Reconstruct the original warm-up at today's disclosure horizon, before looking ahead."""
    symbol = config["symbol"]
    effective, kind = history.listing(symbol, start, known_by=known_by)
    sealed, state = config.get("warmup_coverage", {}).get("sealed_listing", (None, None))
    # An independent feed can lag a newer listing already sealed before warm-up.
    if kind == "delist" and not (state == "list" and effective < sealed <= start):
        return True
    through = min(config["registered"][:10], known_by)
    return history.listing_boundary(symbol, start, through, known_by=known_by) is not None


def requires_review(db, config, last, stop, source, known_by, *, check_marks=False):
    """Pinned holds cover even an empty account. Corrections also require every past mark."""
    task = config["task"]
    pinned = db.execute("SELECT checksum FROM integrity WHERE task=? AND item='listing_review'",
                        (task,)).fetchone()
    if pinned:
        if pinned[0] != digest([config, last["id"] if last else None]):
            raise ValueError("上市轮次核查记录与登记或日账不一致")
        return True
    through = last["account"]["date"] if check_marks and last else None
    if through and stop and stop["effective"] <= through:
        return True
    if source is None:
        return False
    start = config.get("warmup_start")
    if not start:
        start = json.loads(db.execute("SELECT spec FROM tasks WHERE id=?", (task,)).fetchone()[0])["start"]
    if registration_conflict(History(source, prices=False), config, start, known_by):
        return True
    return through is not None and transition(source, config, start, through, known_by=known_by) is not None


def pin_review(db, config, last):
    # A removed feed row must never silently re-authorize a rejected correction.
    db.execute("INSERT OR IGNORE INTO integrity VALUES(?,'listing_review',?)",
               (config["task"], digest([config, last["id"] if last else None])))


def block_advance(vault, state):
    """Remember a late disclosure across withdrawal and restart."""
    from . import forward

    with vault._db(True) as db:
        task = state["task"]
        current = forward.read(db, task, source=vault.forward_source)
        if current["days"] == state["days"]:
            config = json.loads(db.execute("SELECT config FROM registrations WHERE task=?", (task,)).fetchone()[0])
            pin_review(db, config, state["days"][-1] if state["days"] else None)
    raise ValueError(REVIEW)


def _stop(config, now, effective, kind, relisted=None):
    event = "退市" if kind == "delist" else "重新上市"
    if relisted:
        event += f"，{relisted} 重新上市"
    return dict(registration=digest(config), observed=now.isoformat(), effective=effective,
                event=kind, message=f"{effective} {event}，原上市轮次的影子账本停止推进，保留原账目")


def _pin(db, config, change, now, through):
    """Serialize all observed breaks against the latest durable limit."""
    current = read(db, config)
    if through is None and (not current or current.get("pending")):
        raise ValueError("前向上市轮次终止记录缺失或尚未完成")
    if not change or (current and change[0] >= current["effective"]):
        return current
    task = config["task"]
    item = _stop(config, now, *change)
    last = _previous_day(change[0])
    if (not current or current.get("pending")) and through < last:
        item["catchup_through"] = last
    if current:
        # pending is a read-time projection, never part of the signed record.
        item["previous"] = digest({k: v for k, v in current.items() if k != "pending"})
        db.execute("INSERT INTO listing_revisions VALUES(?,?,?)", (task, change[0], encode(item)))
        key = "listing_revision/" + change[0]
    else:
        db.execute("INSERT INTO listing_stops VALUES(?,?)", (task, encode(item)))
        key = "listing_stop"
    db.execute("INSERT INTO integrity VALUES(?,?,?)", (task, key, digest(item)))
    return read(db, config)


def recheck_stopped(vault, config, start, available, now, stop, *, db=None):
    """Only index supplements remain possible after stopping."""
    history = History(vault.forward_source, prices=False)
    change = history.listing_boundary(config["symbol"], start, available)
    if not change or change[0] >= stop["effective"]:
        return stop
    if db is not None:
        return _pin(db, config, change, now, None)
    with vault._db(True) as conn:
        return _pin(conn, config, change, now, None)


def observe(vault, config, start, available, now, through, *, db=None):
    """Pin disclosures before catch-up and again in the transaction that commits it."""
    change = transition(vault.forward_source, config, start, available)
    if db is not None:
        return _pin(db, config, change, now, through)
    with vault._db(write=bool(change)) as conn:
        if not change:
            conn.execute("BEGIN")
        return _pin(conn, config, change, now, through)


def complete(db, task, boundary):
    """Commit completion together with the last valid pre-boundary observations."""
    item = dict(boundary)
    del item["pending"]
    db.execute("INSERT INTO integrity VALUES(?,'listing_complete',?)", (task, digest(item)))
