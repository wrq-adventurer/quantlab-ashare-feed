"""Task-scoped Agent commands shared by the HTTP, CLI and MCP front ends."""
import json

from . import forward, integrity as oos_integrity, intervals as oos_intervals, research_log
from ..strategy.checks import verify_frames
from ..strategy.rules import parse_plan
from ..strategy.ledger_tape import AssistantTape, different_fill_indices
from .coverage import preflight_inputs
from .engine import signal_frame, digest, encode
from .policy import allowed


def verify(vault, task, plan=None):
    """Check integrity and optionally exercise only the development gates. No scoring or ticket use."""
    with vault._db() as db:
        db.execute("BEGIN")
        out, spec, study, hidden = oos_integrity.inspect_task(vault, db, task)
        if out["integrity"]["checkpoints"] == "passed":
            oos_intervals.require_registry(db)
        elif plan is not None:
            raise ValueError("缺少原始校验记录，不能验证新规则")
        account = forward.read(db, task, source=vault.forward_source)
        out["integrity"]["forward"] = "passed" if account["registered"] else "not_applicable"
        if account.get("invalid_days") or account.get("review_required"):
            out["integrity"]["forward"] = "failed"
            out["verified"] = False
        if out["phase"] == "open":
            preflight_inputs(spec, study, hidden)
            out["integrity"]["preflight"] = "passed"
    if plan is not None:
        if out["phase"] != "open":
            raise ValueError("仅开放的任务可验证新规则")
        parsed = parse_plan(encode(plan))
        if "actions" not in study:
            raise ValueError("缺少原价与公司行动快照，请重新登记")
        last = int(spec["dev_end"].replace("-", ""))
        main, peer = (signal_frame([r for r in study[key] if r[0] <= last],
                                   study["actions"][spec[code]], spec["adjust"])
                      for key, code in (("main", "symbol"), ("peer", "peer")))
        peek, other = verify_frames(parsed, main, (spec["peer"][2:], peer))
        out.update(plan_id=digest(parsed.to_dict()), min_bars=parsed.min_bars, bars=len(main),
                   checks=dict(causality=peek, cross_symbol=other), through=spec["dev_end"])
    return out


def _values(result):
    data = dict(return_pct=result["metrics"]["return_pct"], excess_pct=result["excess_pct"],
                max_dd=result["metrics"]["max_dd"], trades=result["metrics"]["trades"],
                fees_paid=result["metrics"]["fees_paid"], sharpe=result.get("stats", {}).get("sharpe"),
                information_ratio=result.get("information_ratio"))
    for level, ref in result.get("benchmarks", {}).items():
        data[level + "_excess_pct"] = ref["excess_pct"]
    return data


def _rule_diff(a, b, prefix=""):
    if isinstance(a, dict) and isinstance(b, dict):
        for key in sorted(a.keys() | b.keys()):
            yield from _rule_diff(a.get(key), b.get(key), f"{prefix}.{key}" if prefix else key)
    elif a != b:
        yield dict(field=prefix, left=a, right=b)


def diff(vault, task, left, right, *, validation_replay):
    if type(left) is not int or type(right) is not int or left == right:
        raise ValueError("请选择两个不同的研究编号")
    with vault._db() as db:
        db.execute("BEGIN")
        spec, study = oos_integrity.inspect_disclosure(vault, db, task, audit=validation_replay)
        rows = db.execute("SELECT id, request, result FROM attempts WHERE task=? AND id IN (?,?)",
                          (task, left, right)).fetchall()
        records = {r[0]: (json.loads(r[1]), json.loads(r[2])) for r in rows if r[2]}
        # Derive identifiers for older trials in memory. Never rewrite frozen research history.
        if any("window_id" not in req for req, _ in records.values()):
            for req, res in records.values():
                if "window_id" not in req and "metrics" in res:
                    research_log.identify_window(spec, study, req)
    if len(records) != 2 or any("metrics" not in res for req, res in records.values()):
        raise ValueError("仅可比较本任务已成功的两次研究")
    (a, first), (b, second) = records[left], records[right]
    if not research_log.same_group(a, b) or first.get("comparison_id") != second.get("comparison_id"):
        raise ValueError("比较需要同一阶段、窗口和引擎环境")
    if not validation_replay and a["phase"] != "dev":
        if not all(allowed(spec, req["window"], r.get("stats", {}).get("bars", 0))
                   for req, r in ((a, first), (b, second))):
            raise ValueError("此验证窗口仅限人工比较")
    x, y = _values(first), _values(second)
    delta = {k: y[k] - v if v is not None and y.get(k) is not None else None for k, v in x.items()}
    out = dict(task=task, phase=a["phase"], window=a.get("effective_window", a["window"]),
               window_id=a.get("window_id"), left=left, right=right,
               changes=list(_rule_diff(a["plan"], b["plan"])),
               left_metrics=x, right_metrics=y, right_minus_left=delta)
    if a["phase"] == "dev" or validation_replay:
        tapes = [AssistantTape.from_snapshot(vault.replay(task, i, allow_validation=validation_replay)["tape"])
                 for i in (left, right)]
        indices = list(different_fill_indices(*tapes))
        out["different_fill_days"] = len(indices)
        out["first_different_fill"] = tapes[0].frames[indices[0]].time.date().isoformat() if indices else None
    return out
