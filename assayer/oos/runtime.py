"""Operator-only source snapshots for forward accounts. Never accept code or paths from a client."""
import gzip
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from . import forward, forward_ledger, intervals as oos_intervals
from .engine import digest, encode, evaluation_sources, runtime
from .reproduce import restore_sources


PROJECT = Path(__file__).resolve().parents[2]
SCHEMA = """
CREATE TABLE IF NOT EXISTS runtime_images (
    id TEXT PRIMARY KEY, source BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS runtime_bindings (
    task TEXT PRIMARY KEY, image_id TEXT NOT NULL, executable TEXT NOT NULL
);
"""
_MISSING = "缺少与冻结清单匹配的原环境，请管理员用 preserve 绑定原项目和解释器"
_INVALID = "原环境校验失败，请核对归档、Python 及依赖，未切换到当前策略"


def _python():
    return [sys.implementation.name, *sys.version_info[:3]]


def _sources(root, expected):
    """Collect only the verified evaluator modules; exclude workspace, caches and credentials."""
    if expected.get("source_scope") != "evaluation":
        raise ValueError(_MISSING)
    try:
        sources = evaluation_sources(root)
    except (OSError, SyntaxError) as exc:
        raise ValueError(_MISSING) from exc
    if {name: sha256(data).hexdigest() for name, data in sources.items()} != expected["code"]:
        raise ValueError(_MISSING)
    return {"assayer/" + name: data.hex() for name, data in sources.items()}


def _save(db, task, files, python, executable):
    image = dict(python=python, files=files)
    key = digest(image)
    packed = encode(image).encode()
    existing = db.execute("SELECT source FROM runtime_images WHERE id=?", (key,)).fetchone()
    if existing:
        if gzip.decompress(existing[0]) != packed:
            raise ValueError(_INVALID)
    else:
        db.execute("INSERT INTO runtime_images VALUES (?,?)",
                   (key, gzip.compress(packed, compresslevel=3, mtime=0)))
    db.execute("INSERT INTO runtime_bindings VALUES (?,?,?)", (task, key, str(executable)))
    return key


def freeze(db, task, expected):
    """Persist the exact local sources inside the same transaction that spends the ticket."""
    if expected != runtime():
        raise ValueError("环境已变更，请重新验证候选")
    return _save(db, task, _sources(PROJECT, expected), _python(), sys.executable)


def _load(db, task, manifest):
    row = db.execute("""SELECT b.image_id,b.executable,i.source FROM runtime_bindings b
                        LEFT JOIN runtime_images i ON i.id=b.image_id WHERE b.task=?""", (task,)).fetchone()
    if row is None or not row[2]:
        raise ValueError(_INVALID)
    key, executable, data = row
    try:
        image = json.loads(gzip.decompress(data))
    except (TypeError, ValueError, OSError, EOFError) as exc:
        raise ValueError(_INVALID) from exc
    if digest(image) != key or manifest.get("runtime_id") != key:
        raise ValueError(_INVALID)
    return key, executable, image


def _manifest(db, task):
    row = db.execute("SELECT manifest,report FROM tasks WHERE id=? AND phase='closed'", (task,)).fetchone()
    if not row:
        raise ValueError("仅已结案任务可使用前向环境")
    manifest, report = map(json.loads, row)
    if (digest(manifest) != report["manifest_id"] or manifest != report["manifest"]
            or manifest["spec"]["task"] != task or "metrics" not in report["final"]):
        raise ValueError("终测未完成或冻结清单不一致")
    return manifest


# The archived package contains the original data adjustment, ledger logic and simulation worker.
# Run only fixed operations in a fresh interpreter. Never load archived code in the HTTP service.
_CHILD = """
import json, sys, os
sys.path.insert(0, os.getcwd())
from assayer.oos.engine import runtime, encode
job = json.load(sys.stdin.buffer)
python = [sys.implementation.name, *sys.version_info[:3]]
if runtime() != job['runtime'] or job.get('python', python) != python:
    raise ValueError('runtime mismatch')
from assayer.oos import forward
from assayer.oos.vault import Vault
operation = job['operation']
try:
    if operation == 'probe':
        result = python
    elif operation == 'simulate':
        payload = job['payload']
        if payload['runtime'] != job['runtime']:
            raise ValueError('前向执行环境与归档不符')
        from assayer.oos.engine import digest
        identity = digest(payload)
        args = {k: v for k, v in payload.items() if k not in ('runtime', 'registration', 'forward')}
        marks = forward.simulate(**args)
        result = dict(marks=marks, evidence_id=digest([identity, marks]))
    elif operation == 'register':
        vault = Vault(job['directory'], job['source'])
        # Check the archived reader's actual return value on every read. Files may
        # have been replaced since the host checked the daily feed.
        from assayer.oos.engine import digest
        from datetime import datetime
        from hashlib import sha256
        from pathlib import Path
        events = Path(job['source']) / 'market' / 'ashares' / 'universe.csv'
        def check_disclosures():
            current = sha256(events.read_bytes()).hexdigest() if events.exists() else None
            if current != job['disclosures']:
                raise ValueError('归档核验后上市事件文件已变化，已停止写入')
        check_disclosures()
        source = forward._source
        def checked_source(vault, spec, end):
            if spec['start'] != job['start']:
                raise ValueError('归档环境的预热起点与已核实的上市轮次不一致，已停止登记')
            raw = source(vault, spec, end)
            check_disclosures()
            if end != job['end'] or digest(raw) != job['source_id']:
                raise ValueError('归档环境的行情与当前核验范围不一致，已停止写入')
            return raw
        forward._source = checked_source
        forward._now = lambda: datetime.fromisoformat(job['observed'])
        actions = forward._actions
        def checked_actions(root, spec, rows):
            events = actions(root, spec, rows)
            expected = [e for e in job['actions'] if rows[0][0] <= e[0] <= rows[-1][0]]
            if rows[-1][0] > job['through'] or digest(events) != digest(expected):
                raise ValueError('归档环境的公司行动与当前核验范围不一致，已停止写入')
            return events
        forward._actions = checked_actions
        result = forward.register(vault, job['task'])
    else:
        raise ValueError('unknown operation')
    reply = dict(result=result)
except ValueError as exc:
    reply = dict(error=str(exc))
sys.stdout.buffer.write(encode(reply).encode())
"""


def _invoke(files, executable, job):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("ASSAYER_", "PYTHON"))}
    try:
        with TemporaryDirectory(prefix="assayer-runtime-") as tmp:
            restore_sources(files, tmp)
            reply = subprocess.run([executable, "-I", "-B", "-c", _CHILD], cwd=tmp, env=env,
                                   input=encode(job).encode(), stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, check=True, timeout=320)
            data = json.loads(reply.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise ValueError(_INVALID) from exc
    if "error" in data:
        raise ValueError(data["error"])
    return data["result"]


def preserve(vault, task, project=None, python=None):
    """Verify and rebind a replacement Python interpreter against the frozen task archive."""
    if project is not None:
        raise ValueError("任务结案时已归档源码，不能替换冻结源码。更换解释器仅需 --python")
    with vault._db() as db:
        manifest = _manifest(db, task)
        key, current_exe, image = _load(db, task, manifest)
    expected = manifest["candidate"]["runtime"]
    executable = str(Path(python or current_exe).absolute())
    _invoke(image["files"], executable, dict(operation="probe", runtime=expected, python=image["python"]))
    with vault._db(True) as db:
        if _manifest(db, task) != manifest:
            raise ValueError(_INVALID)
        db.execute("UPDATE runtime_bindings SET executable=? WHERE task=? AND image_id=?",
                   (executable, task, key))
        return key


def frozen_simulator(db, task, manifest):
    """Run the archived wallet implementation without giving it a writable vault."""
    _, executable, image = _load(db, task, manifest)
    expected = manifest["candidate"]["runtime"]

    def simulate(payload):
        if not payload.get("forward") or payload.get("runtime") != expected:
            raise ValueError(_INVALID)
        return _invoke(image["files"], executable,
                       dict(operation="simulate", runtime=expected, python=image["python"], payload=payload))

    return simulate


def execute(vault, task, operation, run):
    from .integrity import require_completed

    if operation not in ("register", "advance"):
        raise ValueError("无效的前向操作")
    with vault._db() as db:
        db.execute("BEGIN")
        sealed = require_completed(vault, db, task)
        manifest = _manifest(db, task)
        if operation == "register" and db.execute("SELECT 1 FROM registrations WHERE task=?", (task,)).fetchone():
            return forward.read(db, task, source=vault.forward_source)
        binding = _load(db, task, manifest)
        if operation == "advance":
            state = forward.read(db, task, source=vault.forward_source)
            if not state.get("review_required"):
                if state.get("invalid_days"):
                    raise ValueError(state["warning"])
                if state.get("recovery") and not state.get("listing_stop"):
                    run = frozen_simulator(db, task, manifest)
    if operation == "advance" and state.get("review_required"):
        forward.forward_listing.block_advance(vault, state)
    expected = manifest["candidate"]["runtime"]
    if operation == "advance" and (state.get("recovery") or state.get("listing_stop")):
        # An archived reader predating corrections sees only the original physical chain.
        # A stopped account only permits operator-side index supplements.
        return forward_ledger.advance(vault, task, run, bound_runtime=expected)
    _, executable, image = binding
    if (expected == runtime() and image["python"] == _python() and executable == sys.executable
            and _sources(PROJECT, expected) == image["files"]):
        if operation == "register":
            return forward.register(vault, task)
        return forward.advance(vault, task, run)
    # An upgrade must not let a previously frozen evaluator bypass input checks.
    events = vault.forward_source / "market" / "ashares" / "universe.csv"
    job = dict(operation=operation, directory=str(vault.path.parent), source=str(vault.forward_source),
               task=task, runtime=expected, python=image["python"],
               disclosures=sha256(events.read_bytes()).hexdigest() if events.exists() else None)
    with vault._db() as db:
        db.execute("BEGIN")
        oos_intervals.require_registry(db)
    if operation == "register":
        observed = forward._now()
        end = forward._available(observed)
        spec = manifest["spec"]
        start, raw, actions, _ = forward.registration_inputs(vault, spec, sealed, end)
        job.update(observed=observed.isoformat(), start=start, end=end, source_id=digest(raw),
                   actions=actions, through=raw[-1][0])
    else:
        spec = manifest["spec"]
        guard = forward_ledger.check_archived_feed(vault, task, spec)
        if not guard:
            return False
        observed = datetime.fromisoformat(guard["observed"])
        # Archived code computes the frozen wallet. Only the current operator checks
        # the response and writes the ledger, even for pre-evidence archives.
        with vault._db() as db:
            simulate = frozen_simulator(db, task, manifest)

        def checked_wallet(payload):
            reply = simulate(payload)
            if not guard["operator_ledger"]:
                disclosures = sha256(events.read_bytes()).hexdigest() if events.exists() else None
                if disclosures != job["disclosures"]:
                    # The archive guard can reject the batch before the ledger's commit check.
                    latest = forward.status(vault, task)
                    if latest.get("review_required"):
                        forward.forward_listing.block_advance(vault, latest)
                    raise ValueError("归档核验后上市事件文件已变化，已停止写入")
                try:
                    current = forward_ledger.check_archived_feed(vault, task, spec, observed=observed)
                except ValueError:
                    current = None
                if current != guard:
                    raise ValueError("归档环境的行情或公司行动与核验范围不一致，已停止写入")
            return reply

        return forward_ledger.advance(vault, task, checked_wallet, bound_runtime=expected, now=observed)
    return _invoke(image["files"], executable, job)


def refresh(vault, run):
    with vault._db() as db:
        keys = [r[0] for r in db.execute("SELECT task FROM registrations")]
    for key in keys:
        try:
            execute(vault, key, "advance", run)
        except Exception as exc:
            warning = str(exc) if isinstance(exc, ValueError) else "前向评估异常，请核对评估环境及本地数据"
            with vault._db(True) as db:
                db.execute("INSERT OR REPLACE INTO forward_health VALUES(?,?)", (key, forward.REFRESH_ERROR + warning))
        else:
            with vault._db(True) as db:
                db.execute("DELETE FROM forward_health WHERE task=? AND message LIKE ?",
                           (key, forward.REFRESH_ERROR + "%"))
