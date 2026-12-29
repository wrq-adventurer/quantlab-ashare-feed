"""Trial accounting shared by the workspace and the isolated evaluator, in separate databases."""
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from . import trial_journal
from ..strategy.diagnostics import deflated, fingerprint

SCHEMA = trial_journal.SCHEMA + """
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY, task TEXT NOT NULL, created TEXT NOT NULL,
    request TEXT NOT NULL, result TEXT
);
CREATE INDEX IF NOT EXISTS attempts_task ON attempts(task,id);
"""


def begin(db, task, request):
    created = datetime.now(timezone.utc).isoformat()
    raw = json.dumps(request, allow_nan=False)
    attempt = db.execute("INSERT INTO attempts(task,created,request) VALUES(?,?,?)",
                         (task, created, raw)).lastrowid
    trial_journal.append(db, task, attempt, "started", fingerprint([attempt, created, raw]))
    return attempt


def window_bounds(spec, study, phase, window):
    """Return [first, stop) in the immutable input. All earlier rows warm up the rule."""
    dates = [r[0] for r in study["main"]]
    split = int(spec["dev_end"].replace("-", ""))
    dev_count = sum(d <= split for d in dates)
    if phase == "dev" and window is None:
        return 0, dev_count
    if phase != "validation":
        raise ValueError("只有研究验证可以选择子窗口")
    if window is None:
        return dev_count, len(dates)
    a, b = window
    if (not spec["dev_end"] < a <= b <= spec["cutoff"]
            or any(date.fromisoformat(d).isoformat() != d for d in window)):
        raise ValueError("滚动窗口须在研究验证期内")
    lo, hi = (int(d.replace("-", "")) for d in window)
    return sum(d < lo for d in dates), sum(d <= hi for d in dates)


def scoring_start(spec, phase, window=None):
    if phase == "dev":
        return spec["start"]
    if window:
        return window[0]
    boundary = spec["cutoff" if phase == "final" else "dev_end"]
    return (date.fromisoformat(boundary) + timedelta(days=1)).isoformat()


def identify_window(spec, study, request):
    """Preserve the operator's dates for access control. Group by actual scored rows instead."""
    phase = request["phase"]
    first, stop = window_bounds(spec, study, phase, request["window"])
    if first >= stop:
        raise ValueError("窗口没有可计分交易日")
    # study_id covers the full ordered main/peer rows, warm-up data and reference series.
    request["window_id"] = fingerprint([spec["study_id"], phase, first, stop])
    request["benchmark_start"] = scoring_start(spec, phase, request["window"])
    full = (first, stop) == window_bounds(spec, study, phase, None)
    if full and request["window"]:
        # DSR groups by stock returns. Submission additionally needs every index session.
        split = int(spec["dev_end"].replace("-", ""))
        start = int(request["window"][0].replace("-", ""))
        end = int(request["window"][1].replace("-", ""))
        full = not any(d > end or split < d < start
                       for d in study.get("calendar", {}).get("sessions", ()))
    request["effective_window"] = None if full else [
        date.fromisoformat(str(study["main"][i][0])).isoformat() for i in (first, stop - 1)]


def same_group(a, b):
    if a.get("phase") != b.get("phase") or a.get("runtime") != b.get("runtime"):
        return False
    if "window_id" in a or "window_id" in b:
        return a.get("window_id") == b.get("window_id")
    return a.get("window") == b.get("window")


def selection_inputs(attempts, selected):
    """Only the moments and trial counts needed to independently recompute the frozen DSR."""
    rows = []
    for trial in attempts:
        if not same_group(trial, selected):
            continue
        result = trial["result"]
        if not result or "stats" not in result:
            rows.append({})
            continue
        probes = [dict(stats=x["stats"]) if "stats" in x else {}
                  for x in result.get("plateau", {}).get("trials", [])]
        rows.append(dict(stats=result["stats"], plateau=dict(trials=probes)))
    return rows


def selection(db, task, request, selected):
    runs = failed = pending = probes = 0
    variants = []
    rows = db.execute("SELECT request,result FROM attempts WHERE task=? ORDER BY id", (task,))
    for raw, result in rows:
        other = json.loads(raw)
        if not same_group(other, request):
            continue
        runs += 1
        if not result:
            pending += 1
            continue
        data = json.loads(result)
        if "stats" not in data:
            failed += 1
            continue
        variants.append(data["stats"])
        trials = data.get("plateau", {}).get("trials", [])
        probes += len(trials)
        variants.extend(t["stats"] for t in trials if "stats" in t)
    return dict(runs=runs, failed=failed, pending=pending, probes=probes,
                **deflated(selected["stats"], variants))


def finish(db, task, request, attempt, data):
    changed = db.execute("""UPDATE attempts SET result=?
                            WHERE id=? AND task=? AND request=? AND result IS NULL""",
                         (json.dumps(data, allow_nan=False), attempt, task, json.dumps(request, allow_nan=False)))
    if not changed.rowcount:
        raise ValueError("该研究尝试已中断或请求记录已变更")
    if "stats" in data:
        data["selection"] = selection(db, task, request, data)
        db.execute("UPDATE attempts SET result=? WHERE id=?", (json.dumps(data, allow_nan=False), attempt))


def _ordinary_checks(db, task, *, new_group=False):
    checks = dict(db.execute("SELECT attempt,checksum FROM ordinary_checks WHERE task=?", (task,)))
    expected = {}
    for row in db.execute("SELECT id,created,request,result FROM attempts WHERE task=?", (task,)):
        saved = checks.pop(row[0], None)
        if saved != trial_journal.expect(expected, row):
            raise ValueError("普通回测试验记录校验失败，无法计算试错统计")
    if checks:
        raise ValueError("普通回测试验记录缺失，无法计算试错统计")
    trial_journal.verify(db, task, expected, new_group=new_group)


def _record_ordinary(db, task, attempt):
    row = db.execute("SELECT id,created,request,result FROM attempts WHERE task=? AND id=?",
                     (task, attempt)).fetchone()
    checksum = fingerprint(row)
    db.execute("INSERT OR REPLACE INTO ordinary_checks VALUES(?,?,?)", (task, attempt, checksum))
    if row[3] is not None:
        trial_journal.append(db, task, attempt, trial_journal.outcome(row[3]), checksum)


@contextmanager
def ordinary(root, plan, code, frame, mode, *, raw=None, actions=(), references=None):
    # Never create files in a public workspace for a standalone library call.
    from .engine import runtime
    window = dict(symbol=code, adjust=mode, first=str(frame.date.min()), last=str(frame.date.max()),
                  data=fingerprint(frame.to_json(orient="values", index=False, date_format="iso")))
    if raw is not None:
        window["execution"] = fingerprint([raw.to_json(orient="values", index=False, date_format="iso"), actions])
    if references is not None:
        window["reference_id"] = fingerprint(references)
    request = dict(plan=plan.to_dict(), phase="ordinary", window=window, runtime=runtime())
    # The same grouping as selection(). Never certify records from older engines retroactively.
    task = fingerprint([window, request["runtime"]])
    path = ":memory:"
    if root is not None:
        Path(root).mkdir(exist_ok=True, parents=True)
        path = Path(root) / "research.sqlite3"
    with closing(sqlite3.connect(path, timeout=20)) as db:
        with db:
            db.executescript(SCHEMA)
            db.execute("""CREATE TABLE IF NOT EXISTS ordinary_checks (
                        task TEXT, attempt INTEGER, checksum TEXT NOT NULL, PRIMARY KEY(task,attempt))""")
            db.execute("BEGIN IMMEDIATE")
            _ordinary_checks(db, task, new_group=True)
            attempt = begin(db, task, request)
            _record_ordinary(db, task, attempt)
        data = dict(id=attempt, comparison_id=task)
        if "reference_id" in window:
            data["reference_id"] = window["reference_id"]
        try:
            yield data
        except Exception as exc:
            with db:
                finish(db, task, request, attempt, {"error": str(exc)})
                _record_ordinary(db, task, attempt)
            raise
        with db:
            db.execute("BEGIN IMMEDIATE")
            try:
                _ordinary_checks(db, task)
            except ValueError as exc:
                data = {"error": str(exc)}
            finish(db, task, request, attempt, data)
            _record_ordinary(db, task, attempt)
        if "error" in data:
            raise ValueError(data["error"])
