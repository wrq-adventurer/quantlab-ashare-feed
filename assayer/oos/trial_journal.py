"""Append-only receipts independent of the trial rows, replays and per-trial checksums."""
import json

from .reproduce import digest, trial_history


SCHEMA = """
CREATE TABLE IF NOT EXISTS trial_events (
    task TEXT NOT NULL, seq INTEGER NOT NULL, attempt INTEGER NOT NULL,
    state TEXT NOT NULL, checksum TEXT NOT NULL, PRIMARY KEY(task,seq)
);
CREATE TABLE IF NOT EXISTS trial_heads (
    task TEXT PRIMARY KEY, seq INTEGER NOT NULL, head TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS immutable_trial_events_UPDATE BEFORE UPDATE ON trial_events
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_trial_events_DELETE BEFORE DELETE ON trial_events
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_trial_events_INSERT BEFORE INSERT ON trial_events
    WHEN EXISTS (SELECT 1 FROM trial_events WHERE task=NEW.task AND seq=NEW.seq)
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_trial_heads_DELETE BEFORE DELETE ON trial_heads
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_trial_heads_INSERT BEFORE INSERT ON trial_heads
    WHEN EXISTS (SELECT 1 FROM trial_heads WHERE task=NEW.task)
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_trial_heads_UPDATE BEFORE UPDATE ON trial_heads
    WHEN NEW.task!=OLD.task OR NEW.seq!=OLD.seq+1 OR NOT EXISTS (
        SELECT 1 FROM trial_events WHERE task=NEW.task AND seq=NEW.seq)
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
"""


def initialize(db, task):
    db.execute("INSERT INTO trial_heads VALUES(?,0,?)", (task, trial_history(task, [])["head"]))


def _head(db, task):
    return db.execute("SELECT seq,head FROM trial_heads WHERE task=?", (task,)).fetchone()


def append(db, task, attempt, state, checksum):
    current = _head(db, task)
    if current is None:
        raise ValueError("缺少试错历史凭证")
    event = (current[0] + 1, attempt, state, checksum)
    db.execute("INSERT INTO trial_events VALUES(?,?,?,?,?)", (task, *event))
    db.execute("UPDATE trial_heads SET seq=?,head=? WHERE task=?",
               (event[0], digest([current[1], event]), task))


def events(db, task):
    return [tuple(r) for r in db.execute(
        "SELECT seq,attempt,state,checksum FROM trial_events WHERE task=? ORDER BY seq", (task,))]


def outcome(raw):
    result = json.loads(raw)
    if result.get("error") == "研究回测中断":
        return "interrupted"
    return "failed" if "error" in result else "completed"


def expect(expected, row):
    """Keep only checksums in memory as the caller streams potentially large replays."""
    expected[row[0], "started"] = digest(row[:3])
    checksum = digest(tuple(row))
    if row[3] is not None:
        expected[row[0], outcome(row[3])] = checksum
    return checksum


def verify(db, task, expected, *, new_group=False):
    """Compare both ends of every attempt, even those without a result yet."""
    stream = events(db, task)
    current = _head(db, task)
    if new_group and current is None and not stream and not expected:
        initialize(db, task)
        return
    summary = trial_history(task, stream, allow_pending=True)
    if (current is None or tuple(current) != (summary["events"], summary["head"])
            or expected != {(attempt, state): checksum for _, attempt, state, checksum in stream}):
        raise ValueError("试错历史校验失败，记录与独立凭证不一致")
    return summary
