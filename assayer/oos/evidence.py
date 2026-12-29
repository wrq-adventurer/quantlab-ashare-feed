"""Checks shared by scored research windows and the sealed final replay."""
from datetime import date

from ..strategy.diagnostics import fingerprint as digest, index_results, moments
from ..market.history import align_references
from .coverage import listing_stop
from .research_log import scoring_start
from ..strategy.signals import check_prior


def require(condition):
    if not condition:
        raise ValueError("计分结果与回放证据不一致")


def analysis_keys(data, symbol, bars):
    metrics, base = data["metrics"], data["benchmark"]
    require(metrics["code"] == base["code"] == symbol[2:] and data["stats"]["bars"] == bars)
    require(data["excess_pct"] == metrics["return_pct"] - base["return_pct"])
    require(("execution_issue" in data) == (metrics["execution"] == "unfilled" or not base["trades"]))
    keys = {"metrics", "benchmark", "benchmarks", "information_ratio", "excess_pct", "stats"}
    if "execution_issue" in data:
        keys.add("execution_issue")
    return keys


def check_bars(days, rows):
    for day, row in zip(days, rows, strict=True):
        require(day["date"] == date.fromisoformat(str(row[0])).isoformat() and day["volume"] == row[5])
        require(all(day[k] == row[i] / 100 for i, k in enumerate(("open", "high", "low", "close"), 1)))


def task_identity(spec, full_spec):
    """Previously frozen runs recorded just the task and study identifiers."""
    return [spec] if full_spec else [spec["task"], spec["study_id"]]


def comparison_id(spec, phase, first, stop, bounds, runtime):
    identity = task_identity(spec, runtime.get("task_evidence"))
    return digest([*identity, phase, first, stop, bounds, runtime])


def scored_references(spec, snapshot, symbol, rows, phase, window=None):
    """Derive index sessions from the operator's task, never from the reported bar range."""
    start = scoring_start(spec, phase, window)
    end = window[1] if window else spec[{"dev": "dev_end", "validation": "cutoff", "final": "end"}[phase]]
    refs = (snapshot["blind_references"][symbol] if symbol in snapshot.get("blind", {})
            else snapshot["references"])
    dates = [date.fromisoformat(str(r[0])).isoformat() for r in rows]
    stop = listing_stop(snapshot, symbol)
    calendar = snapshot["calendar"]
    listed = calendar.get("listed", {}).get(symbol, 0)
    suspended = set(calendar["suspended"].get(symbol, ()))
    leading = []
    daily = {}
    for stamp in calendar["sessions"]:
        day = date.fromisoformat(str(stamp)).isoformat()
        if day > end or (stop and day >= stop):
            break
        if day < start or stamp < listed:
            continue
        if day < dates[0]:
            if stamp not in suspended:
                raise ValueError("计分期初缺少停牌确认")
            leading.append(day)
        daily[day] = refs.get(day, {})
    # Earlier snapshots stored intervening sessions on the next stock bar.
    for row in refs.values():
        for gap in row.get("gap", ()):
            if gap["date"] in daily:
                daily[gap["date"]] = gap
    return align_references(daily, dates, leading=leading)


def check_tape(spec, candidate, phase, warm, rows, actions, result, tape, *, snapshot):
    symbol, runtime = spec["symbol"], candidate["runtime"]
    title = {"dev": "样本内开发", "validation": "研究型 OOS", "final": "裁决型 OOS"}[phase]
    if spec["rehearsal"]:
        title = "演练 · " + title
    require(result["phase"] == phase and result["summary"].startswith(title + "  "))
    require(set(tape) == {"format", "market", "plan", "span", "days", "checks",
                          "dataset", "starting_cash", "version", "analysis"})
    require(tape["format"] == 1 and tape["market"] == symbol and tape["plan"] == candidate["plan"])
    require(tuple(tape["checks"][0]) == (title, spec["task"]) and tape["version"] == runtime["engine"]
            and tape["starting_cash"] == runtime["cash"])
    days = tape["days"]
    check_prior(days, warm[-1][0] if warm else None, runtime)
    require(tape["dataset"] == digest([warm + rows, actions, spec["adjust"]]))
    check_bars(days, rows)
    last = days[-1]
    require(tape["span"] == dict(period="1d", start=days[0]["date"], end=last["date"]))
    keys = analysis_keys(result, symbol, len(rows)) | {"comparison_id"}
    if phase != "final":
        keys.add("plateau")
        if "selection" in result:
            keys.add("selection")
    require(tape["analysis"] == {k: result[k] for k in keys})
    if runtime.get("research_evidence") or runtime.get("task_evidence"):
        window = candidate.get("window") if phase == "validation" else None
        refs = scored_references(spec, snapshot, symbol, rows, phase, window)
        require(result["benchmarks"] == index_results(days, refs))
    market = result["benchmarks"]["market"]
    bounds = [market.get("index_start", days[0]["date"]), market["index_end"]]
    require(result["comparison_id"] == comparison_id(
        spec, phase, len(warm), len(warm) + len(rows), bounds, runtime))
    path = moments([d["equity"] for d in days], runtime["cash"])["path"]
    metrics = result["metrics"]
    require(result["stats"]["path"] == path and metrics["final_equity"] == last["equity"]
            and metrics["final_cash"] == last["cash"]
            and result["benchmark"]["final_equity"] == last["benchmark_equity"])
    require(all(metrics[k] == last[k] for k in ("trades", "fees_paid", "blocked", "max_dd")))
    return keys


def research_id(spec, plan, runtime, window, result, tape):
    # Selection statistics are appended by the journal after the worker returns.
    body = {k: v for k, v in result.items() if k not in ("evidence_id", "selection", "tape")}
    analysis = {k: v for k, v in tape["analysis"].items() if k != "selection"}
    identity = task_identity(spec, runtime.get("task_evidence"))
    return digest([*identity, plan, runtime, window, body, dict(tape, analysis=analysis)])


def wallet_reply(job, simulate):
    """Bind the exact request read by the worker to its complete set of marks."""
    request_id = digest(job)
    args = {k: v for k, v in job.items() if k not in ("runtime", "forward", "registration")}
    marks = simulate(**args)
    return dict(marks=marks, evidence_id=digest([request_id, marks]))


def run_wallet(run, config, candidate, rows, start, **execution):
    """Verify before using any returned mark, including the very first batch."""
    job = dict(forward=True, runtime=candidate["runtime"], registration=digest(config),
               symbol=config["symbol"], plan_data=candidate["plan"], rows=rows, start=start, **execution)
    expected = digest(job)
    reply = run(job)
    try:
        require(isinstance(reply, dict) and set(reply) == {"marks", "evidence_id"})
        marks = reply["marks"]
        require(isinstance(marks, list) and digest(job) == expected)
        require(reply["evidence_id"] == digest([expected, marks]))
        check_bars(marks, execution.get("raw", rows)[start:])
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError):
        raise ValueError("前向复算与冻结策略、账户、行情或返回记录不一致，未写入") from None
    return marks
