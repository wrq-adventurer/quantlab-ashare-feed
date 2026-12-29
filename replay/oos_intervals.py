"""Operator-side coverage registry. Never return reservation details to a research client."""
from datetime import date, timedelta
import json

from . import forward_heads
from .oos_engine import digest


SCHEMA = """
CREATE TABLE IF NOT EXISTS intervals (
    symbol TEXT NOT NULL, lo TEXT NOT NULL, hi TEXT NOT NULL, role TEXT NOT NULL, task TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS coverage ON intervals(symbol,hi);
CREATE INDEX IF NOT EXISTS intervals_task ON intervals(task);
CREATE TRIGGER IF NOT EXISTS immutable_intervals_UPDATE BEFORE UPDATE ON intervals
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_intervals_DELETE BEFORE DELETE ON intervals
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TABLE IF NOT EXISTS final_uses (
    task TEXT PRIMARY KEY, sealed_id TEXT NOT NULL UNIQUE, manifest_id TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS immutable_final_uses_INSERT BEFORE INSERT ON final_uses
    WHEN EXISTS (SELECT 1 FROM final_uses WHERE task=NEW.task OR sealed_id=NEW.sealed_id)
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_final_uses_UPDATE BEFORE UPDATE ON final_uses
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_final_uses_DELETE BEFORE DELETE ON final_uses
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
"""
_ERROR = "隔离区间缺失或与登记证据不一致，请由评估端核查原始记录"
_USE_ERROR = "终测消费凭证缺失或与冻结记录不一致，请核对原始备份"


def spend(db, manifest):
    """Bind the sealed data to the frozen candidate before the worker is started."""
    task, sealed = manifest["spec"]["task"], manifest["sealed_id"]
    if db.execute("SELECT 1 FROM final_uses WHERE task=? OR sealed_id=?", (task, sealed)).fetchone():
        raise ValueError("该任务或封存数据的终测资格已使用")
    manifest["use_id"] = digest([task, sealed, manifest["attempt"], manifest["frozen"]])
    db.execute("INSERT INTO final_uses VALUES(?,?,?)", (task, sealed, digest(manifest)))


def check_use(db, task, sealed, manifest, checkpoint):
    receipt = db.execute("SELECT sealed_id,manifest_id FROM final_uses WHERE task=?", (task,)).fetchone()
    if manifest is None:
        if receipt or checkpoint:
            raise ValueError(_USE_ERROR)
        return
    key = digest(manifest)
    if manifest["spec"]["task"] != task or manifest["sealed_id"] != sealed or (
            checkpoint is not None and checkpoint != key):
        raise ValueError(_USE_ERROR)
    if "use_id" in manifest:
        if (not receipt or tuple(receipt) != (sealed, key) or checkpoint != key
                or manifest["use_id"] != digest([task, sealed, manifest["attempt"], manifest["frozen"]])):
            raise ValueError(_USE_ERROR)
    elif receipt:
        # A pre-receipt manifest stays unchanged. Never reclassify a new task as legacy.
        raise ValueError(_USE_ERROR)


def declared(spec, blind):
    """Canonical inclusive spans for a task, independent of the mutable lookup index."""
    start, cutoff, end = spec["start"], spec["cutoff"], spec["end"]
    first = (date.fromisoformat(cutoff) + timedelta(days=1)).isoformat()
    return sorted([(spec["symbol"], first, end, "final"),
                   (spec["symbol"], start, cutoff, "study"),
                   (spec["peer"], start, cutoff, "study"),
                   *((name, start, end, "blind") for name in blind)])


def reserve(db, spec, blind):
    spans = declared(spec, blind)
    for name, lo, hi, role in spans:
        if role == "study":
            if db.execute("""SELECT 1 FROM intervals i JOIN tasks t ON t.id=i.task
                             WHERE symbol=? AND hi>=? AND lo<=? AND role IN ('final','blind')
                             AND t.phase!='closed'""", (name, lo, hi)).fetchone():
                raise ValueError("研究数据与未结案任务的留出区间重叠")
        elif db.execute("SELECT 1 FROM intervals WHERE symbol=? AND hi>=? AND lo<=?",
                        (name, lo, hi)).fetchone():
            if role == "blind":
                raise ValueError("盲测池与已见或已预留区间重叠")
            raise ValueError("终测区间含已见或已预留数据，不能重复使用")
    db.executemany("INSERT INTO intervals VALUES(?,?,?,?,?)", [(*span, spec["task"]) for span in spans])
    return spans


def check_task(db, spec, *, blind=None, checkpoint=None):
    task = spec["task"]
    rows = db.execute("SELECT symbol,lo,hi,role FROM intervals WHERE task=?", (task,))
    base, forward = [], []
    for row in rows:
        (forward if row[3] == "forward" else base).append(tuple(row))
    base.sort()
    if (blind is not None and base != declared(spec, blind)) or (
            checkpoint is not None and digest(base) != checkpoint):
        raise ValueError(_ERROR)

    # A registration reserves the warm-up once. Subsequent reservations correspond
    # one-for-one to immutable account days, never to index-only supplements.
    expected = []
    row = db.execute("SELECT config FROM registrations WHERE task=?", (task,)).fetchone()
    forward_heads.check(db, task, row is not None)
    if row:
        config = json.loads(row[0])
        if config["task"] != task or config["symbol"] != spec["symbol"]:
            raise ValueError(_ERROR)
        expected.append((spec["symbol"], config.get("warmup_start", spec["start"]),
                         config["registered"][:10], "forward"))
    for (day,) in db.execute("SELECT day FROM marks WHERE task=?", (task,)):
        if not row:
            raise ValueError(_ERROR)
        expected.append((spec["symbol"], day, day, "forward"))
    if sorted(forward) != sorted(expected):
        raise ValueError(_ERROR)


def require_registry(db):
    """Check before allocating any new coverage, in the caller's transaction."""
    # A partial restore can lose a task and every corresponding interval together.
    # Look back from each surviving kind of evidence, including the independent receipt.
    for table in ("final_uses", "intervals", "sealed", "research", "integrity", "attempts",
                  "trial_events", "trial_heads",
                  "runtime_bindings", "registrations", "marks", "benchmark_updates", "forward_heads",
                  "forward_head_starts",
                  "forward_recoveries", "listing_stops", "listing_revisions", "forward_health", "benchmark_health"):
        if db.execute(f"""SELECT 1 FROM {table} e LEFT JOIN tasks t ON t.id=e.task
                          WHERE t.id IS NULL LIMIT 1""").fetchone():
            raise ValueError(_ERROR)
    if db.execute("""SELECT 1 FROM replays r LEFT JOIN attempts a ON a.id=r.attempt
                     WHERE a.id IS NULL LIMIT 1""").fetchone():
        raise ValueError(_ERROR)
    # Only a durably closed task may release its hold-out for future study.
    if db.execute("""SELECT 1 FROM tasks t WHERE t.phase NOT IN ('open','running','closed')
                     OR (t.phase='open') != (t.manifest IS NULL)
                     OR (t.phase!='open') != EXISTS (
                         SELECT 1 FROM integrity WHERE task=t.id AND item='manifest')
                     OR NOT EXISTS (SELECT 1 FROM research WHERE task=t.id)
                     OR (t.phase='closed') != (t.report IS NOT NULL)
                     OR (t.phase='closed') != EXISTS (
                         SELECT 1 FROM integrity WHERE task=t.id AND item='report')
                     LIMIT 1""").fetchone():
        raise ValueError(_ERROR)
    try:
        for task, raw, key, inputs, checkpoint, frozen, manifest_id in db.execute("""
                SELECT t.id,t.spec,s.fingerprint,a.checksum,b.checksum,t.manifest,m.checksum FROM tasks t
                LEFT JOIN sealed s ON s.task=t.id
                LEFT JOIN integrity a ON a.task=t.id AND a.item='inputs'
                LEFT JOIN integrity m ON m.task=t.id AND m.item='manifest'
                LEFT JOIN integrity b ON b.task=t.id AND b.item='intervals'"""):
            spec = json.loads(raw)
            if not key or spec["task"] != task or inputs != digest([spec, key]):
                raise ValueError(_ERROR)
            check_use(db, task, key, json.loads(frozen) if frozen else None, manifest_id)
            blind = None
            if checkpoint is None:
                # Older tasks already bound the blind pool to the original sealed digest.
                # Reconstruct from that evidence, never bless the current interval rows.
                hidden = json.loads(db.execute("SELECT data FROM sealed WHERE task=?", (task,)).fetchone()[0])
                if digest(hidden) != key or not isinstance(hidden["blind"], dict):
                    raise ValueError(_ERROR)
                blind = hidden["blind"]
            check_task(db, spec, blind=blind, checkpoint=checkpoint)
    except (KeyError, IndexError, TypeError, AttributeError, ValueError, OverflowError):
        raise ValueError(_ERROR) from None
