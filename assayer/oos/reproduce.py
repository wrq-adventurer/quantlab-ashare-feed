"""Standalone operator runner for a trusted, closed Assayer evaluation. Standard library only."""
import argparse
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha256(encode(value).encode()).hexdigest()


def _sections(data):
    return {key: digest(value) for key, value in data.items()}


def trial_history(task, events, *, allow_pending=False):
    """Check a task-local stream in commit order. Workers may finish out of order."""
    head = digest(["trial_history", task])
    started, pending = set(), set()
    for index, event in enumerate(events, 1):
        seq, attempt, state, checksum = event
        if seq != index or not isinstance(checksum, str) or len(checksum) != 64:
            raise ValueError("试错事件编号或摘要无效")
        if state == "started" and attempt not in started:
            started.add(attempt)
            pending.add(attempt)
        elif state in ("completed", "failed", "interrupted") and attempt in pending:
            pending.remove(attempt)
        else:
            raise ValueError("试错事件缺失、重复或顺序错误")
        head = digest([head, event])
    if pending and not allow_pending:
        raise ValueError("冻结时试错记录未完成")
    return dict(attempts=len(started), events=len(events), head=head)


def export_closed(vault, task, destination):
    """Never exposed to a research endpoint. Include no tokens, live database or source paths."""
    from . import integrity as oos_integrity, runtime as oos_runtime, research_log, trial_journal

    with vault._db() as db:
        db.execute("BEGIN")
        check, _, study, hidden = oos_integrity.inspect_task(vault, db, task)
        if not check["verified"] or not check.get("completed"):
            raise ValueError("需完整校验通过的已结案任务才能导出")
        manifest = oos_runtime._manifest(db, task)
        image_id, _, image = oos_runtime._load(db, task, manifest)
        report = json.loads(db.execute("SELECT report FROM tasks WHERE id=?", (task,)).fetchone()[0])
        events = trial_journal.events(db, task)
        tape = json.loads(db.execute("SELECT tape FROM replays WHERE attempt=?", (manifest["attempt"],)).fetchone()[0])
    selected = next(x for x in report["attempts"] if x["id"] == manifest["attempt"])
    validation = {k: v for k, v in selected["result"].items() if k != "selection"}
    if tape.get("analysis"):
        tape["analysis"].pop("selection", None)
    validation["tape"] = tape
    if "research_selection" in manifest:
        validation["frozen_selection"] = manifest["research_selection"]
    expected = dict(validation=_sections(validation), final=_sections(report["final"]))
    payload = dict(manifest=manifest, manifest_id=report["manifest_id"], image=image, image_id=image_id,
                   study=study, hidden=hidden, trial_events=events,
                   selection_inputs=research_log.selection_inputs(report["attempts"], manifest["candidate"]),
                   expected=expected, final_id=digest(report["final"]))
    _check(payload)
    raw = gzip.compress(encode(payload).encode(), compresslevel=5, mtime=0)
    with Path(destination).open("xb") as stream:
        stream.write(raw)
    return dict(task=task, sha256=sha256(raw).hexdigest(), manifest_id=report["manifest_id"],
                final_id=payload["final_id"], bytes=len(raw))


def _check(bundle):
    manifest = bundle["manifest"]
    candidate = manifest["candidate"]
    if (digest(manifest) != bundle["manifest_id"] or digest(candidate["plan"]) != manifest["plan_id"]
            or digest(bundle["image"]) != bundle["image_id"]
            or manifest.get("runtime_id") != bundle["image_id"]
            or digest(bundle["study"]) != manifest["spec"]["study_id"]
            or digest(bundle["hidden"]) != manifest["sealed_id"]
            or candidate["phase"] != "validation" or candidate.get("effective_window", candidate.get("window"))):
        raise ValueError("冻结清单、源码或数据快照校验失败")
    events, inputs = bundle.get("trial_events"), bundle.get("selection_inputs")
    if (not isinstance(events, list) or not isinstance(inputs, list)
            or trial_history(manifest["spec"]["task"], events) != manifest.get("trial_history")
            or digest(inputs) != manifest.get("selection_inputs_id")
            or len(inputs) != manifest.get("research_selection", {}).get("runs")):
        raise ValueError("试错历史或入选组统计与冻结清单不一致")
    for name, checksum in candidate["runtime"]["code"].items():
        key = "assayer/" + name
        if key not in bundle["image"]["files"] or sha256(bytes.fromhex(bundle["image"]["files"][key])).hexdigest() != checksum:
            raise ValueError("归档源码与冻结代码不一致")


def restore_sources(files, folder):
    root = Path(folder).resolve()
    pkg_root = root / "assayer"
    for key, data in files.items():
        parts = key.split("/")
        if (not 2 <= len(parts) <= 4 or parts[0] != "assayer"
                or not parts[-1].endswith(".py")
                or not parts[-1][:-3].isidentifier()
                or any(not seg.isidentifier() for seg in parts[1:-1])):
            raise ValueError("归档模块名无效")
        dest = (root / Path(*parts)).resolve()
        if not dest.is_relative_to(pkg_root):
            raise ValueError("归档模块路径越界")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(bytes.fromhex(data))


_BOOT = """
import sys, os, json, sqlite3
if [sys.implementation.name, *sys.version_info[:3]] != sys.argv[1:2] + [int(s) for s in sys.argv[2:]]:
    raise SystemExit('Python mismatch')
sys.path.insert(0, os.getcwd())
from assayer.oos.engine import runtime, evaluate, encode
job = json.load(sys.stdin.buffer)
if job.pop('runtime') != runtime():
    raise SystemExit('runtime mismatch')
inputs = job.pop('selection_inputs', None)
result = evaluate(**job)
if inputs is not None:
    from assayer.oos import research_log
    db = sqlite3.connect(':memory:')
    try:
        db.executescript(research_log.SCHEMA)
        db.executemany("INSERT INTO attempts(task,created,request,result) VALUES('selected','','{}',?)",
                       [(encode(x),) for x in inputs])
        result['frozen_selection'] = research_log.selection(db, 'selected', {}, result)
    finally:
        db.close()
sys.stdout.buffer.write(encode(result).encode())
"""


def reproduce(path, checksum, python=sys.executable, inspect=False):
    raw = Path(path).read_bytes()
    if sha256(raw).hexdigest() != checksum.strip().lower():
        raise ValueError("文件与管理员提供的 SHA-256 不一致，未执行")
    bundle = json.loads(gzip.decompress(raw))
    _check(bundle)
    manifest, image = bundle["manifest"], bundle["image"]
    runtime = manifest["candidate"]["runtime"]
    out = dict(task=manifest["spec"]["task"], manifest_id=bundle["manifest_id"],
               trial_history="passed",
               python=image["python"], dependencies=runtime.get("dependencies", {}),
               rehearsal=manifest["spec"]["rehearsal"], verified=True, reproduced=None)
    if inspect:
        return out
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ASSAYER_", "PYTHON"))}
    differences = {}
    with TemporaryDirectory(prefix="assayer-reproduce-") as folder:
        restore_sources(image["files"], folder)
        for phase in ("validation", "final"):
            job = dict(spec=manifest["spec"], study=bundle["study"], plan_data=manifest["candidate"]["plan"],
                       phase=phase, runtime=runtime)
            if phase == "final":
                job["hidden"] = bundle["hidden"]
            else:
                if runtime.get("research_evidence"):
                    job["window"] = manifest["candidate"]["window"]
                if "research_selection" in manifest:
                    job["selection_inputs"] = bundle["selection_inputs"]
            proc = subprocess.run([str(Path(python).absolute()), "-I", "-B", "-c", _BOOT, *map(str, image["python"])],
                                  cwd=folder, env=env, input=encode(job).encode(), timeout=330,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if proc.returncode:
                raise ValueError(f"{phase} 复跑失败，请核对 Python、冻结依赖及运行环境")
            result = json.loads(proc.stdout)
            if phase == "final":
                out["final_id"] = digest(result)
            actual, expected = _sections(result), bundle["expected"][phase]
            differences[phase] = sorted(k for k in actual.keys() | expected.keys()
                                        if actual.get(k) != expected.get(k))
    out.update(differences=differences, expected_final_id=bundle["final_id"],
               reproduced=not any(differences.values()) and out["final_id"] == bundle["final_id"])
    return out


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description="仅运行来源可信并经独立渠道核对摘要的结案复现包")
    parser.add_argument("package", type=Path)
    parser.add_argument("--sha256", required=True, help="管理员在导出时另行提供的可信文件摘要")
    parser.add_argument("--python", default=sys.executable, help="目标环境的 Python 解释器")
    parser.add_argument("--inspect", action="store_true", help="只核对摘要、清单和依赖，不执行归档代码")
    args = parser.parse_args(argv)
    try:
        result = reproduce(args.package, args.sha256, args.python, args.inspect)
    except (OSError, ValueError, KeyError, TypeError, EOFError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(encode(result))
    if result["reproduced"] is False:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
