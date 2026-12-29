"""One validation disclosure policy for runs, stored attempts, reports and comparisons."""
from datetime import date


MIN_BARS = 20


def _validation_dates(spec, study):
    split = int(spec["dev_end"].replace("-", ""))
    return [date.fromisoformat(str(row[0])).isoformat() for row in study["main"] if row[0] > split]


def freeze_windows(spec, study, windows):
    """Only the operator sets windows. Do not expose a tiny residual via full minus subperiods."""
    dates = _validation_dates(spec, study)
    chosen = []
    for pair in windows or ():
        if not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(isinstance(x, str) for x in pair):
            raise ValueError("请提供验证窗口的起止日期")
        start, end = pair
        if (not spec["dev_end"] < start < end <= spec["cutoff"]
                or any(date.fromisoformat(d).isoformat() != d for d in pair)):
            raise ValueError("预设窗口须在研究验证期内")
        chosen.append([start, end])
    chosen.sort()
    cursor, previous_end = 0, spec["dev_end"]
    for start, end in chosen:
        if start <= previous_end:
            raise ValueError("预设验证窗口不能重叠")
        first = sum(d < start for d in dates)
        last = sum(d <= end for d in dates)
        if last - first < MIN_BARS or last - first == len(dates):
            raise ValueError(f"预设子窗口至少 {MIN_BARS} 根日线，完整验证期无需重复指定")
        if 0 < first - cursor < MIN_BARS or 0 < len(dates) - last < MIN_BARS:
            raise ValueError(f"预设窗口之间及首尾的剩余区间不能少于 {MIN_BARS} 根日线")
        cursor, previous_end = last, end
    spec["validation_windows"] = chosen


def allowed(spec, window, bars):
    return (window is None or window in spec.get("validation_windows", ())) and bars >= MIN_BARS


def check_request(spec, study, window):
    dates = _validation_dates(spec, study)
    count = len(dates) if window is None else sum(window[0] <= d <= window[1] for d in dates)
    if not allowed(spec, window, count):
        raise ValueError(f"研究令牌仅可使用完整验证期或管理员预设窗口，至少 {MIN_BARS} 根日线")


def _pick(data, fields):
    return {k: data[k] for k in fields.split() if k in data}


def research_attempts(spec, records):
    """Filter history and the closed report using the exact same validated split."""
    return [dict(item, result=research_view(spec, item["phase"], item.get("window"), item["result"]))
            for item in records]


def _selection(data):
    return _pick(data, "runs failed pending probes n dsr threshold_daily reason")


def research_report(spec, report):
    """Use the selected attempt's visibility, but the statistics frozen at submission."""
    attempts = research_attempts(spec, report["attempts"])
    manifest = report["manifest"].copy()
    selected = next((a["result"] for a in attempts if a["id"] == manifest["attempt"]), None)
    if not selected or "metrics" not in selected:
        manifest.pop("research_selection", None)
        manifest.pop("selection_inputs_id", None)
    elif "research_selection" in manifest:
        manifest["research_selection"] = _selection(manifest["research_selection"])
    # The close before the first final open still belongs to validation. Keep the
    # operator's sealed report intact and redact just that record in this view.
    final = report["final"]
    tape = final.get("tape")
    if tape and "prior_signal" in tape["days"][0]:
        first = tape["days"][0].copy()
        del first["prior_signal"]
        final = dict(final, tape=dict(tape, days=[first, *tape["days"][1:]]))
    return dict(report, manifest=manifest, attempts=attempts, final=final)


def research_view(spec, phase, window, result):
    """Never pass free-form validation summaries, daily path identifiers or nested tapes through."""
    if phase == "dev" or result is None:
        return result
    if "metrics" not in result:
        return {"error": "研究验证未完成"}
    if not allowed(spec, window, result.get("stats", {}).get("bars", 0)):
        return {"error": "此验证窗口仅限人工查看"}
    fields = "code engine trades blocked execution final_equity final_cash fees_paid max_dd return_pct sharpe"
    view = _pick(result, "id phase information_ratio excess_pct execution_issue")
    view["metrics"] = _pick(result["metrics"], fields)
    view["benchmark"] = _pick(result["benchmark"], fields)
    view["stats"] = _pick(result["stats"], "bars daily_sr sharpe skew kurtosis")
    view["benchmarks"] = {
        key: _pick(ref, "codes bars covered sessions covered_sessions leading_sessions tail_sessions "
                        "return_pct excess_pct max_dd sharpe information_ratio reason")
        for key, ref in result.get("benchmarks", {}).items()
    }
    if "selection" in result:
        view["selection"] = _selection(result["selection"])
    if "plateau" in result:
        plateau = result["plateau"]
        view["plateau"] = dict(_pick(plateau, "valid unique_paths unique_win_rate cash unready "
                                     "median_excess_pct min_excess_pct win_rate worst_drop_pp"),
                               total=plateau.get("total", len(plateau.get("trials", ()))), trials=[])
    m = view["metrics"]
    title = "演练 · " if spec["rehearsal"] else ""
    view["summary"] = (f"{title}研究验证 · {view['stats']['bars']} 日   收益 {m['return_pct']:+.2f}%"
                       f"   成交 {m['trades']} 次   最大回撤 {m['max_dd']:.2f}%")
    return view
