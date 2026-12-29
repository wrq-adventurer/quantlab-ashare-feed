"""Check stored evidence without executing a strategy or disclosing sealed observations."""
import json
import zlib

from . import (
    final as oos_final, intervals as oos_intervals, runtime as oos_runtime, research_log, trial_journal,
)
from .coverage import require_primary, require_study, sealed_listing
from .engine import digest
from .evidence import check_tape, research_id, require


SCHEMA = """
CREATE TABLE IF NOT EXISTS integrity (
    task TEXT NOT NULL, item TEXT NOT NULL, checksum TEXT NOT NULL, PRIMARY KEY(task, item)
);
"""
_TRIALS = """SELECT a.id,a.created,a.request,a.result,r.tape FROM attempts a
             LEFT JOIN replays r ON r.attempt=a.id WHERE a.task=?"""


def record(db, task, item, value):
    db.execute("INSERT INTO integrity VALUES(?,?,?)", (task, item, digest(value)))


def record_trial(db, task, attempt):
    row = db.execute(_TRIALS + " AND a.id=?", (task, attempt)).fetchone()
    checksum = digest(tuple(row))
    db.execute("INSERT INTO integrity VALUES(?,?,?)", (task, f"trial/{attempt}", checksum))
    trial_journal.append(db, task, attempt, trial_journal.outcome(row[3]), checksum)


def public_spec(db, task, raw):
    """Check even the public split dates before displaying them or filtering history."""
    spec = json.loads(raw)
    row = db.execute("""SELECT s.fingerprint,i.checksum FROM sealed s
                        LEFT JOIN integrity i ON i.task=s.task AND i.item='inputs'
                        WHERE s.task=?""", (task,)).fetchone()
    if (not row or not isinstance(spec, dict) or spec.get("task") != task
            or (row[1] is not None and row[1] != digest([spec, row[0]]))):
        raise ValueError("任务配置或封存快照损坏")
    return spec


def _inputs(db, task, spec, study, stamps):
    sealed = db.execute("SELECT fingerprint,data FROM sealed WHERE task=?", (task,)).fetchone()
    if not sealed or spec["task"] != task or digest(study) != spec["study_id"]:
        raise ValueError("研究或封存快照缺失、损坏")
    key, hidden = sealed[0], json.loads(sealed[1])
    if digest(hidden) != key or ("inputs" in stamps and stamps["inputs"] != digest([spec, key])):
        raise ValueError("任务配置或封存快照损坏")
    if "inputs" in stamps or "calendar" in hidden:
        try:
            require_primary(spec, hidden)
            if "calendar" in study and require_study(spec, study) != spec["study_coverage"]:
                raise ValueError("研究覆盖与登记记录不一致")
        except ValueError:
            raise ValueError("封存行情覆盖校验失败") from None
    return key, hidden


def check_trial_window(spec, study, request, result, tape):
    """Validate the phase against the actual scored sessions, including interior dates."""
    phase = request["phase"]
    if (phase not in ("dev", "validation") or result.get("phase") != phase
            or "metrics" not in result or "error" in result):
        raise ValueError("研究请求与结果阶段不一致")
    first, stop = research_log.window_bounds(spec, study, phase, request.get("window"))
    if not 0 <= first < stop <= len(study["main"]):
        raise ValueError("试验计分窗口无效")
    if "window_id" in request or "effective_window" in request:
        canonical = dict(request)
        research_log.identify_window(spec, study, canonical)
        if any(request[field] != canonical[field] for field in ("window_id", "effective_window", "benchmark_start")
               if field in request):
            raise ValueError("试验窗口标识与研究阶段不一致")
    try:
        runtime = request["runtime"]
        keys = check_tape(spec, request, phase, study["main"][:first], study["main"][first:stop],
                          study["actions"][spec["symbol"]], result, tape, snapshot=study)
        if runtime.get("research_evidence") or runtime.get("task_evidence"):
            require(result["evidence_id"] == research_id(
                spec, request["plan"], runtime, request["window"], result, tape))
            keys.add("evidence_id")
        if "tape" in result:
            require(result["tape"] == tape)
            keys.add("tape")
        require(set(result) == keys | {"phase", "summary"})
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, ArithmeticError):
        raise ValueError("研究结果或回放与任务、行情、策略或执行环境不一致") from None


def _trials(db, task, stamps, spec, study):
    pending = False
    stored = {k for k in stamps if k.startswith("trial/")}
    expected = {}
    for row in db.execute(_TRIALS, (task,)):
        checksum = trial_journal.expect(expected, row)
        key = f"trial/{row[0]}"
        if row[3] is None:
            if row[4] is not None:
                raise ValueError("进行中的试验不能存在回放")
            pending = True
            continue
        if ("inputs" in stamps or key in stamps) and stamps.get(key) != checksum:
            raise ValueError("试验记录或回放摘要校验失败")
        stored.discard(key)
        result = json.loads(row[3])
        if ("metrics" in result) != (row[4] is not None):
            raise ValueError("试验结果和回放不匹配")
        if row[4] is not None:
            check_trial_window(spec, study, json.loads(row[2]), result, json.loads(row[4]))
    if stored:
        raise ValueError("试验记录缺失")
    proof = trial_journal.verify(db, task, expected)
    return pending, proof


def inspect_disclosure(vault, db, task, *, audit=False):
    """Only the operator may audit consistent records without original input evidence."""
    check, spec, study, _ = inspect_task(vault, db, task)
    if not audit and check["integrity"]["checkpoints"] != "passed":
        raise ValueError("缺少原始校验记录，研究端不能读取试验内容，请由管理员核查")
    return spec, study


def require_research(vault, db, task):
    """Only the operator checks sealed evidence. Never pass it to the research worker."""
    check, spec, study, _ = inspect_task(vault, db, task)
    if check["phase"] != "open":
        raise ValueError("任务已冻结，不能继续试验")
    # Other in-flight trials are allowed. Missing original evidence is not.
    if check["integrity"]["checkpoints"] != "passed" or "actions" not in study or "calendar" not in study:
        raise ValueError("缺少原始校验记录或研究快照，请用完整数据重新登记")
    if check["integrity"]["trial_history"] != "passed":
        raise ValueError("旧任务缺少独立试错凭证，不能继续试验")
    return spec, study


def _inspect(vault, db, task):
    row = db.execute("SELECT spec,phase,manifest,report FROM tasks WHERE id=?", (task,)).fetchone()
    if not row:
        raise ValueError("找不到任务")
    spec, phase = json.loads(row[0]), row[1]
    if phase not in ("open", "running", "closed") or (phase == "open") != (row[2] is None) or (
            phase == "closed") != (row[3] is not None):
        raise ValueError("任务阶段、冻结清单与报告不一致")
    stamps = dict(db.execute("SELECT item,checksum FROM integrity WHERE task=?", (task,)))
    study = vault._study(db, task)
    key, hidden = _inputs(db, task, spec, study, stamps)
    oos_intervals.check_task(db, spec, blind=hidden["blind"], checkpoint=stamps.get("intervals"))
    pending, proof = _trials(db, task, stamps, spec, study)
    anchored = "inputs" in stamps
    for field, present in (("manifest", row[2] is not None), ("report", row[3] is not None)):
        if anchored and (field in stamps) != present:
            raise ValueError("冻结或结案记录缺失")
    checks = dict(study="passed", sealed="passed", intervals="passed", trials="pending" if pending else "passed",
                  trial_history="passed",
                  checkpoints="passed" if anchored else "unrecorded", manifest="not_applicable",
                  archive="not_applicable", final="not_applicable")
    out = dict(task=task, phase=phase, study_id=spec["study_id"], integrity=checks,
               verified=anchored and not pending and phase != "running",
               trial_history=proof)
    if phase == "open":
        oos_intervals.check_use(db, task, key, None, stamps.get("manifest"))
        return out, spec, study, hidden
    manifest = json.loads(row[2])
    oos_intervals.check_use(db, task, key, manifest, stamps.get("manifest"))
    candidate = manifest["candidate"]
    inputs = research_log.selection_inputs(vault._history(db, task), candidate)
    if (manifest.get("trial_history") != proof
            or manifest.get("selection_inputs_id") != digest(inputs)
            or len(inputs) != manifest["research_selection"]["runs"]):
        raise ValueError("试错历史或入选组统计与冻结清单不一致")
    manifest_id = digest(manifest)
    trial = db.execute("SELECT request,result FROM attempts WHERE task=? AND id=?",
                       (task, manifest["attempt"])).fetchone()
    if (pending or manifest["spec"] != spec or manifest["sealed_id"] != key
            or digest(candidate["plan"]) != manifest["plan_id"] or candidate["phase"] != "validation"
            or candidate.get("effective_window", candidate.get("window")) is not None
            or not trial or candidate != json.loads(trial[0]) or "metrics" not in json.loads(trial[1])
            or anchored and stamps["manifest"] != manifest_id):
        raise ValueError("冻结清单或入选试验校验失败")
    checks["manifest"] = "passed"
    oos_runtime._load(db, task, manifest)
    checks["archive"] = "passed"
    if phase == "running":
        checks["final"] = "pending"
        return out, spec, study, hidden
    report = json.loads(row[3])
    if (report["manifest"] != manifest or report["manifest_id"] != manifest_id
            or report["attempts"] != vault._history(db, task)
            or ("final_id" in report and digest(report["final"]) != report["final_id"])
            or anchored and (not report.get("final_id") or stamps["report"] != digest(report))):
        raise ValueError("结案报告、验证记录或终测结果不一致")
    completed = oos_final.validate(manifest, study, hidden, report["final"])
    checks["final"] = "passed" if completed and report.get("final_id") else "incomplete"
    out.update(manifest_id=manifest_id, final_id=report.get("final_id"), completed=completed,
               verified=out["verified"] and checks["final"] == "passed")
    return out, spec, study, hidden


def require_completed(vault, db, task):
    """Carry the sealed listing state across the handoff to a separate live feed."""
    check, spec, _, hidden = inspect_task(vault, db, task)
    if not check["verified"] or not check.get("completed"):
        raise ValueError("前向账户要求结案任务校验通过且终测完整")
    return sealed_listing(hidden, spec["symbol"])


def inspect_task(vault, db, task):
    """Read one consistent transaction. The caller must never expose the private inputs."""
    try:
        return _inspect(vault, db, task)
    except (KeyError, IndexError, TypeError, AttributeError, json.JSONDecodeError, zlib.error):
        raise ValueError("评估记录缺失或损坏") from None
