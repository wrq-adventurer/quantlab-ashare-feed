"""Operator-side ledger. No research endpoint accepts a database path, symbol or split."""
from contextlib import contextmanager, closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import BoundedSemaphore
import json
import sqlite3
import subprocess
import sys
from uuid import uuid4

from . import (
    forward, forward_heads, final as oos_final, integrity as oos_integrity, intervals as oos_intervals,
    policy as oos_policy, runtime as oos_runtime, research_log, trial_journal,
)
from ..strategy.rules import parse_plan
from ..market.bulk import market_snapshot
from .. import ROOT
from ..market.history import History, MARKET, archived_bars
from .coverage import preflight_inputs, primary_warmup
from .engine import blind_snapshot, digest, encode, freeze_references, prepare, runtime
from ..market.series import cn_metadata


_SCHEMA = research_log.SCHEMA + forward.SCHEMA + oos_runtime.SCHEMA + oos_integrity.SCHEMA + oos_intervals.SCHEMA + """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, spec TEXT NOT NULL, phase TEXT NOT NULL,
    manifest TEXT, report TEXT
);
CREATE TABLE IF NOT EXISTS research (task TEXT PRIMARY KEY, snapshot TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sealed (task TEXT PRIMARY KEY, data TEXT NOT NULL, fingerprint TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS replays (attempt INTEGER PRIMARY KEY, tape TEXT NOT NULL);
"""
_WORKERS = BoundedSemaphore(2)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _run(payload):
    # Fresh interpreter per run. Native output, warnings and tracebacks stay off the client channel.
    with _WORKERS:
        proc = subprocess.run([sys.executable, "-B", "-m", "assayer.oos.worker"],
                              cwd=Path(__file__).resolve().parents[2], input=encode(payload).encode(),
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=300, check=True)
    return json.loads(proc.stdout)


class Vault:
    def __init__(self, directory, forward_source=ROOT):
        self.forward_source = Path(forward_source).resolve()
        directory = Path(directory).resolve()
        if directory.is_relative_to(ROOT.resolve()):
            raise ValueError("评估库必须位于工作台 workspace 之外")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / "oos.sqlite3"
        with self._db() as db:
            db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + forward_heads.SCHEMA)
            forward_heads.initialize(db)

    @contextmanager
    def _db(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=20)) as db, db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    def create(self, source, goal, symbol, peer, start, dev_end, cutoff, end, *,
               adjust="hfq", rehearsal=False, blind=None, blind_count=5, universe_index=None,
               market_index=MARKET, industry_index=None, validation_windows=None):
        source = Path(source).resolve()
        if not goal.strip() or len(goal) > 120 or not goal.isprintable():
            raise ValueError("请填写任务目标（1–120 字符）")
        if not rehearsal and source.is_relative_to(ROOT.resolve()):
            raise ValueError("公开工作台行情只能用于演练，请提供评估端私有行情")
        with market_snapshot(source):
            history = History(source)
            study, hidden = prepare(source, symbol, peer, start, dev_end, cutoff, end, adjust, history=history)
            task = uuid4().hex
            spec = dict(task=task, created=_now(), goal=goal, symbol=symbol, peer=peer, trial_journal=True,
                        final_evidence=True, start=start, dev_end=dev_end, cutoff=cutoff, end=end, adjust=adjust,
                        rehearsal=rehearsal, market_index=market_index, industry_index=industry_index)
            oos_policy.freeze_windows(spec, study, validation_windows)
            universe = history.snapshot(cutoff, universe_index)
            spec["universe"] = {k: v for k, v in universe.items() if k != "members"}
            pool = blind_snapshot(source, spec, blind, blind_count, universe, history=history)
            spec.update(blind_count=len(pool), blind_method="指定" if blind is not None else "随机")
            hidden = {"main": hidden, "blind": pool, "universe": universe}
            freeze_references(history, spec, study, hidden)
        with self._db(True) as db:
            oos_intervals.require_registry(db)
            spans = oos_intervals.reserve(db, spec, pool)
            if not rehearsal:
                self._check_public(db, spec)
            db.execute("INSERT INTO tasks VALUES(?,?,'open',NULL,NULL)", (task, encode(spec)))
            trial_journal.initialize(db, task)
            db.execute("INSERT INTO research VALUES(?,?)", (task, encode(study)))
            key = digest(hidden)
            db.execute("INSERT INTO sealed VALUES(?,?,?)", (task, encode(hidden), key))
            oos_integrity.record(db, task, "inputs", [spec, key])
            oos_integrity.record(db, task, "intervals", spans)
        return task

    @staticmethod
    def _check_public(db, spec):
        data = cn_metadata(ROOT, spec["symbol"])
        first = (date.fromisoformat(spec["cutoff"]) + timedelta(days=1)).isoformat()
        if (any(m["end"] > spec["cutoff"] and m["start"] <= spec["end"] for m in data.values())
                or archived_bars(ROOT, spec["symbol"], first, spec["end"])):
            raise ValueError("留出期已在普通工作台公开，不能用于严格终测")
        for (name,) in db.execute("SELECT symbol FROM intervals WHERE task=? AND role='blind'", (spec["task"],)):
            if (any(m["end"] >= spec["start"] and m["start"] <= spec["end"]
                    for m in cn_metadata(ROOT, name).values())
                    or archived_bars(ROOT, name, spec["start"], spec["end"])):
                raise ValueError("盲测数据已在普通工作台公开，不能用于严格终测")

    @staticmethod
    def _row(db, task):
        row = db.execute("SELECT spec,phase FROM tasks WHERE id=?", (task,)).fetchone()
        if not row:
            raise ValueError("找不到任务")
        return row

    @staticmethod
    def _study(db, task):
        return json.loads(db.execute("SELECT snapshot FROM research WHERE task=?", (task,)).fetchone()[0])

    def tasks(self):
        with self._db() as db:
            db.execute("BEGIN")
            return [dict(oos_integrity.public_spec(db, task, raw), phase=phase)
                    for task, raw, phase in db.execute("SELECT id,spec,phase FROM tasks ORDER BY rowid DESC")]

    def status(self, task, report=False):
        with self._db() as db:
            db.execute("BEGIN")
            row = self._row(db, task)
            out = dict(oos_integrity.public_spec(db, task, row["spec"]), phase=row["phase"])
            if report and row["phase"] == "closed":
                oos_integrity.inspect_disclosure(self, db, task)
                out["report"] = json.loads(db.execute("SELECT report FROM tasks WHERE id=?", (task,)).fetchone()[0])
            return out

    def history(self, task, *, restricted=False):
        with self._db() as db:
            db.execute("BEGIN")
            spec, _ = oos_integrity.inspect_disclosure(self, db, task, audit=not restricted)
            records = self._history(db, task)
            return oos_policy.research_attempts(spec, records) if restricted else records

    def replay(self, task, attempt, *, allow_validation=True):
        # Only research attempts have records here. A final tape lives solely in the closed report.
        with self._db() as db:
            db.execute("BEGIN")
            oos_integrity.inspect_disclosure(self, db, task, audit=allow_validation)
            row = db.execute("""SELECT r.tape, a.request, a.result FROM replays r JOIN attempts a ON a.id=r.attempt
                                WHERE a.task=? AND a.id=? AND a.result IS NOT NULL""", (task, attempt)).fetchone()
            if not row or "metrics" not in json.loads(row[2]):
                raise ValueError("找不到这次研究回放")
            if not allow_validation and json.loads(row[1]).get("phase") != "dev":
                raise ValueError("研究令牌仅可读取开发期 (dev) 逐日回放，验证期仅返回汇总指标")
            return {"tape": json.loads(row[0])}

    @staticmethod
    def _history(db, task):
        rows = db.execute("SELECT id,created,request,result FROM attempts WHERE task=? ORDER BY id", (task,))
        return [dict(id=r[0], created=r[1], **json.loads(r[2]),
                     result=json.loads(r[3]) if r[3] else None) for r in rows]

    def research(self, task, plan, phase="validation", window=None, origin=None, *, restricted=False):
        if phase not in ("dev", "validation"):
            raise ValueError("研究入口不接受终测")
        if window is not None and (not isinstance(window, list) or len(window) != 2
                                   or not all(isinstance(v, str) for v in window)):
            raise ValueError("请提供验证起止日期")
        parsed = parse_plan(encode(plan))
        origin = origin or {}
        if (not isinstance(origin, dict) or set(origin) - {"model", "prompt_sha256"}
                or any(not isinstance(x, str) or len(x) > 128 for x in origin.values())):
            raise ValueError("请仅提供模型名和提示词摘要")
        request = dict(plan=parsed.to_dict(), phase=phase, window=window, origin=origin, runtime=runtime())
        with self._db(True) as db:
            spec, study = oos_integrity.require_research(self, db, task)
            if restricted and phase == "validation":
                oos_policy.check_request(spec, study, window)
            research_log.identify_window(spec, study, request)
            attempt = research_log.begin(db, task, request)
        try:
            result = _run(dict(spec=spec, study=study, plan_data=request["plan"], phase=phase,
                               window=window, runtime=request["runtime"]))
            oos_integrity.check_trial_window(spec, study, request, result, result["tape"])
            if "selection" in result:
                raise ValueError("研究选择统计只能由试错账本生成")
        except Exception:
            result = {"error": "研究回测失败，请检查研究窗口、预热长度和策略参数"}
        with self._db(True) as db:
            # The worker ran outside the write lock. A concurrent trial may have
            # committed or a prior record may have changed in the meantime.
            try:
                current, _ = oos_integrity.require_research(self, db, task)
                if current != spec:
                    raise ValueError("研究边界已变化")
            except ValueError:
                result = {"error": "任务或试验记录校验失败，未计算或保存本次研究指标"}
            summary = {k: v for k, v in result.items() if k != "tape"}
            research_log.finish(db, task, request, attempt, summary)
            if "tape" in result:
                result["selection"] = summary["selection"]
                result["tape"]["analysis"]["selection"] = summary["selection"]
                db.execute("INSERT INTO replays VALUES(?,?)", (attempt, encode(result["tape"])))
            oos_integrity.record_trial(db, task, attempt)
        if "error" in result:
            raise ValueError(result["error"])
        reply = dict(id=attempt, **result)
        return oos_policy.research_view(spec, phase, window, reply) if restricted else reply

    def submit(self, task, attempt):
        """Durably spend the only ticket before any final computation, even across processes."""
        with self._db(True) as db:
            row = self._row(db, task)
            if row["phase"] != "open":
                return {"task": task, "phase": row["phase"]}
            check, spec, study, hidden = oos_integrity.inspect_task(self, db, task)
            oos_intervals.require_registry(db)
            if not spec["rehearsal"]:
                self._check_public(db, spec)
            if db.execute("SELECT 1 FROM attempts WHERE task=? AND result IS NULL", (task,)).fetchone():
                raise ValueError("请等待研究回测完成")
            candidate = db.execute("SELECT request,result FROM attempts WHERE task=? AND id=?",
                                   (task, attempt)).fetchone()
            if not candidate or not candidate[1] or "metrics" not in json.loads(candidate[1]):
                raise ValueError("请选择本任务已验证的候选")
            request = json.loads(candidate[0])
            if (request["phase"] != "validation" or request.get("effective_window", request["window"])
                    or request["runtime"] != runtime()):
                raise ValueError("请用当前引擎完成整个研究验证期后再提交")
            # Check the sealed inputs before spending the ticket. No strategy runs in this step.
            if not check["verified"]:
                raise ValueError("缺少完整的原始校验记录，未提交终测")
            preflight_inputs(spec, study, hidden)
            primary_warmup(spec, study, hidden, parse_plan(encode(request["plan"])).min_bars)
            if "trial_history" not in check:
                raise ValueError("缺少独立试错凭证，未提交终测")
            inputs = research_log.selection_inputs(self._history(db, task), request)
            manifest = dict(spec=spec, attempt=attempt, frozen=_now(), candidate=request,
                            trial_history=check["trial_history"], selection_inputs_id=digest(inputs),
                            runtime_id=oos_runtime.freeze(db, task, request["runtime"]),
                            research_selection=research_log.selection(db, task, request, json.loads(candidate[1])),
                            sealed_id=digest(hidden), plan_id=digest(request["plan"]))
            oos_intervals.spend(db, manifest)
            oos_integrity.record(db, task, "manifest", manifest)
            db.execute("UPDATE tasks SET phase='running',manifest=? WHERE id=?", (encode(manifest), task))
        try:
            result = _run(dict(spec=spec, study=study, plan_data=request["plan"], phase="final",
                               hidden=hidden, runtime=request["runtime"]))
        except Exception:
            result = {"error": oos_final.INTERRUPTED}
        self._close(task, result)
        return {"task": task, "phase": "closed"}

    def abandon(self, task):
        """Operator recovery after a crash. A spent ticket can never be issued again."""
        with self._db(True) as db:
            phase = self._row(db, task)["phase"]
            if phase == "open":
                check, *_ = oos_integrity.inspect_task(self, db, task)
                interrupted = db.execute("SELECT id FROM attempts WHERE task=? AND result IS NULL",
                                         (task,)).fetchall()
                db.execute("UPDATE attempts SET result=? WHERE task=? AND result IS NULL",
                           (encode({"error": "研究回测中断"}), task))
                for (attempt,) in interrupted:
                    oos_integrity.record_trial(db, task, attempt)
                return
        self._close(task, {"error": oos_final.ABANDONED})

    def _close(self, task, result):
        with self._db(True) as db:
            row = db.execute("SELECT manifest FROM tasks WHERE id=? AND phase='running'", (task,)).fetchone()
            if not row:
                raise ValueError("任务未运行或已结案")
            manifest = json.loads(row[0])
            _, _, study, hidden = oos_integrity.inspect_task(self, db, task)
            oos_final.validate(manifest, study, hidden, result)
            history = self._history(db, task)
            report = dict(closed=_now(), manifest=manifest, manifest_id=digest(manifest),
                          attempts=history, final=result, final_id=digest(result))
            # Publish the entire report and close in the very same commit.
            db.execute("UPDATE tasks SET phase='closed',report=? WHERE id=?", (encode(report), task))
            oos_integrity.record(db, task, "report", report)
