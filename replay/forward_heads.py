"""Append-only witnesses for the physical journals, including writes from frozen evaluators."""
import json


_STREAMS = (("marks", "day"), ("benchmark_updates", "seq"))
_ERROR = "前向账本检查点与日账或指数补录不符，请核对原始备份"
SCHEMA = """
-- Capture schema presence under the vault's write lock, before CREATE IF NOT EXISTS.
-- A SQL dump retains this schema even when it loses the header's user_version.
CREATE TEMP TABLE forward_install AS
    SELECT NOT EXISTS (SELECT 1 FROM sqlite_master
                       WHERE name IN ('forward_heads','forward_heads_register',
                                      'forward_heads_marks','forward_heads_benchmark_updates')) AS no_heads,
           NOT EXISTS (SELECT 1 FROM sqlite_master WHERE name='forward_head_starts') AS no_starts;
CREATE TABLE IF NOT EXISTS forward_heads (
    task TEXT NOT NULL, stream TEXT NOT NULL, n INTEGER NOT NULL, last_key TEXT, entry_id TEXT,
    PRIMARY KEY(task,stream,n)
);
CREATE TABLE IF NOT EXISTS forward_head_starts (
    task TEXT NOT NULL, stream TEXT NOT NULL, n INTEGER NOT NULL, PRIMARY KEY(task,stream)
);
CREATE TRIGGER IF NOT EXISTS immutable_forward_head_starts_UPDATE BEFORE UPDATE ON forward_head_starts
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_forward_head_starts_DELETE BEFORE DELETE ON forward_head_starts
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_forward_head_starts_INSERT BEFORE INSERT ON forward_head_starts
    WHEN EXISTS (SELECT 1 FROM forward_head_starts WHERE task=NEW.task AND stream=NEW.stream)
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS forward_heads_start AFTER INSERT ON forward_heads
    WHEN NEW.n=0
    BEGIN INSERT INTO forward_head_starts VALUES(NEW.task,NEW.stream,0); END;
CREATE TRIGGER IF NOT EXISTS immutable_forward_heads_UPDATE BEFORE UPDATE ON forward_heads
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_forward_heads_DELETE BEFORE DELETE ON forward_heads
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS immutable_forward_heads_INSERT BEFORE INSERT ON forward_heads
    WHEN EXISTS (SELECT 1 FROM forward_heads WHERE task=NEW.task AND stream=NEW.stream AND n=NEW.n)
    BEGIN SELECT RAISE(ABORT, 'append only'); END;
CREATE TRIGGER IF NOT EXISTS forward_heads_register AFTER INSERT ON registrations
    BEGIN
        INSERT INTO forward_heads VALUES(NEW.task,'marks',0,NULL,NULL);
        INSERT INTO forward_heads VALUES(NEW.task,'benchmark_updates',0,NULL,NULL);
    END;
"""
for table, key in _STREAMS:
    SCHEMA += f"""
    CREATE TRIGGER IF NOT EXISTS forward_heads_{table} AFTER INSERT ON {table}
        BEGIN
            INSERT INTO forward_heads VALUES(
                NEW.task,'{table}',
                (SELECT MAX(n)+1 FROM forward_heads WHERE task=NEW.task AND stream='{table}'),
                NEW.{key},json_extract(NEW.entry,'$.id'));
        END;
    """


def _entry_id(raw):
    try:
        head = json.loads(raw)["id"]
        if not isinstance(head, str) or not head:
            raise ValueError(_ERROR)
    except (KeyError, TypeError, ValueError):
        raise ValueError(_ERROR) from None
    return head


def _physical(db, task, table, key):
    count = db.execute(f"SELECT COUNT(*) FROM {table} WHERE task=?", (task,)).fetchone()[0]
    if not count:
        return 0, None, None
    last, raw = db.execute(f"SELECT {key},entry FROM {table} WHERE task=? ORDER BY {key} DESC LIMIT 1",
                           (task,)).fetchone()
    return count, str(last), _entry_id(raw)


def initialize(db):
    """Record only what survives the first upgrade. Never re-seed a missing checkpoint."""
    no_heads, no_starts = db.execute("SELECT no_heads,no_starts FROM temp.forward_install").fetchone()
    db.execute("DROP TABLE temp.forward_install")
    header = db.execute("PRAGMA user_version").fetchone()[0]
    if no_heads and no_starts and not header:
        for (task,) in db.execute("SELECT task FROM registrations"):
            for table, key in _STREAMS:
                db.execute("INSERT INTO forward_heads VALUES(?,?,?,?,?)",
                           (task, table, *_physical(db, task, table, key)))
    if no_starts:
        # Pin the first existing receipt of each older stream, never the current
        # physical row count. An absent stream must remain absent.
        db.execute("""INSERT INTO forward_head_starts
                      SELECT task,stream,MIN(n) FROM forward_heads GROUP BY task,stream HAVING MIN(n)>0""")
        if not no_heads:
            db.execute("INSERT INTO forward_head_starts SELECT task,stream,0 FROM forward_heads WHERE n=0")
    if not header:
        db.execute("PRAGMA user_version=1")


def check(db, task, registered):
    starts = dict(db.execute("SELECT stream,n FROM forward_head_starts WHERE task=?", (task,)))
    if not registered:
        if starts or db.execute("SELECT 1 FROM forward_heads WHERE task=?", (task,)).fetchone():
            raise ValueError(_ERROR)
        return
    streams = {row[0] for row in db.execute("SELECT DISTINCT stream FROM forward_heads WHERE task=?", (task,))}
    if set(starts) != streams or streams != {table for table, _ in _STREAMS}:
        raise ValueError(_ERROR)
    for table, key in _STREAMS:
        first = starts[table]
        if type(first) is not int or first < 0:
            raise ValueError(_ERROR)
        heads = db.execute("""SELECT n,last_key,entry_id FROM forward_heads
                              WHERE task=? AND stream=? ORDER BY n""", (task, table))
        # The zero receipt represents an empty journal. A migrated journal starts
        # at its original count, with no individual receipts for the earlier prefix.
        if first == 0 and tuple(next(heads, ())) != (0, None, None):
            raise ValueError(_ERROR)
        rows = db.execute(f"SELECT {key},entry FROM {table} WHERE task=? ORDER BY {key}", (task,))
        count = 0
        for count, (value, raw) in enumerate(rows, 1):
            if key == "seq" and value != count:
                raise ValueError(_ERROR)
            if count >= first and tuple(next(heads, ())) != (count, str(value), _entry_id(raw)):
                raise ValueError(_ERROR)
        if count < first or next(heads, None) is not None:
            raise ValueError(_ERROR)
