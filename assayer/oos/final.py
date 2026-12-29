"""Bind a final worker response to its frozen inputs, without replaying the strategy."""
from datetime import date
from math import isfinite
from statistics import median

from ..strategy.diagnostics import fingerprint as digest, index_metrics
from .coverage import blind_warmup, coverage, primary_warmup, require_primary
from .evidence import analysis_keys, check_tape, require as _require, scored_references, task_identity


INTERRUPTED = "终测未完成，该留出集仍视为已使用"
ABANDONED = "管理员对中断的终测结案，留出集已使用"


def evidence_id(spec, sealed_id, plan, result, *, full_spec=True):
    # Created inside the worker, before transport or assembly of the stored report.
    data = {k: v for k, v in result.items() if k != "evidence_id"}
    identity = task_identity(spec, full_spec)
    return digest([*identity, sealed_id, plan, data])


def blind_inputs(spec, hidden, name):
    listed = hidden["warmup"]["listed"].get(name, 0)
    rows = [r for r in hidden["blind"][name] if r[0] >= listed]
    cutoff = int(spec["cutoff"].replace("-", ""))
    start = sum(row[0] <= cutoff for row in rows)
    check = coverage(spec, hidden, name)
    entry = dict(symbol=name, bars=len(rows) - start, coverage=check,
                 warmup_coverage=blind_warmup(hidden, name, rows[:start]))
    for field in ("delisted_on", "relisted_on"):
        if field in check:
            entry[field] = check[field]
    if len(rows) > start:
        entry["last_day"] = date.fromisoformat(str(rows[-1][0])).isoformat()
    return entry, rows, start, listed


def blind_summary(spec, scores):
    xs = [s["excess_pct"] for s in scores if "error" not in s]
    return dict(total=len(scores), tested=len(xs), members=scores, universe=spec["universe"],
                median_excess_pct=median(xs) if xs else None,
                win_rate=sum(x > 0 for x in xs) / len(xs) if xs else None)


def _blind(spec, hidden, blind, *, check_indices):
    scores = blind["members"]
    names = [s["symbol"] for s in scores]
    _require(len(scores) == spec["blind_count"] and sorted(names) == sorted(hidden["blind"]))
    for score in scores:
        name = score["symbol"]
        expected, rows, start, _ = blind_inputs(spec, hidden, name)
        _require(all(score[k] == v for k, v in expected.items()))
        error = expected["coverage"].get("error") or expected["warmup_coverage"].get("error")
        if error or "metrics" not in score:
            allowed = (error,) if error else ("预热数据不足", "盲测回测失败")
            _require(score["error"] in allowed)
            _require(set(score) == set(expected) | {"error"})
        else:
            keys = analysis_keys(score, name, expected["bars"])
            if check_indices:
                refs = scored_references(spec, hidden, name, rows[start:], "final")
                dates = [date.fromisoformat(str(r[0])).isoformat() for r in rows[start:]]
                indices = index_metrics(dates, refs, score["metrics"]["final_equity"])
                # The information ratio depends on the undisclosed daily strategy path.
                _require(score["benchmarks"].keys() == indices.keys())
                for level, entry in indices.items():
                    observed = dict(score["benchmarks"][level])
                    if entry["return_pct"] is not None:
                        ratio = observed.pop("information_ratio")
                        _require(ratio is None or isfinite(ratio))
                    _require(observed == entry)
            if "execution_issue" in score:
                _require(score["error"] == score["execution_issue"])
                keys.add("error")
            _require(set(score) == set(expected) | keys)
    _require(blind == blind_summary(spec, scores))


def _check(manifest, study, hidden, result):
    spec, candidate = manifest["spec"], manifest["candidate"]
    symbol = spec["symbol"]
    _require(result["coverage"] == require_primary(spec, hidden))
    warm, actions = primary_warmup(spec, study, hidden, 0)
    keys = check_tape(spec, candidate, "final", warm, hidden["main"], actions + hidden["actions"][symbol],
                      result, result["tape"], snapshot=hidden)
    _require(result["passed"] is ("execution_issue" not in result and result["excess_pct"] > 0))
    runtime = candidate["runtime"]
    full_spec = runtime.get("task_evidence", False)
    _blind(spec, hidden, result["blind"], check_indices=full_spec or runtime.get("research_evidence"))
    if spec.get("final_evidence"):
        _require(result["evidence_id"] == evidence_id(spec, manifest["sealed_id"], candidate["plan"],
                                                     result, full_spec=full_spec))
        keys.add("evidence_id")
    _require(set(result) == keys | {"phase", "summary", "coverage", "passed", "blind", "tape"})


def validate(manifest, study, hidden, result):
    """Return completion only for a consistent result. Never echo sealed worker details."""
    if result in ({"error": INTERRUPTED}, {"error": ABANDONED}):
        return False
    try:
        _check(manifest, study, hidden, result)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, ArithmeticError):
        raise ValueError("终测结果、回放或盲测与冻结证据不一致") from None
    return True
