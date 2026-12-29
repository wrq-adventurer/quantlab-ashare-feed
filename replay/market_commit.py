"""Serialize market updates and publish related files as a recoverable group."""
from contextlib import closing, contextmanager
from functools import wraps
import json
import os
from pathlib import Path
from shutil import copyfile
import sqlite3
from threading import local


_locks = local()


@contextmanager
def _lock(path, timeout):
    # An empty SQLite file provides a process lock released even on abrupt exit.
    # Nested calls from the same update (batch -> symbol -> file) share it.
    held = getattr(_locks, "held", set())
    if path in held:
        yield
        return
    with closing(sqlite3.connect(path, timeout=timeout)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise ValueError("行情正在更新，请稍后重试") from exc
            raise
        _locks.held = held | {path}
        try:
            yield
        finally:
            _locks.held = held


def writer(market):
    """Hold the writer lock from the first baseline read through the last write."""
    def decorate(func):
        @wraps(func)
        def run(root, *args, **kwargs):
            parent = Path(root).resolve() / "market"
            parent.mkdir(parents=True, exist_ok=True)
            lock = parent / f".{market}-update.lock"
            with _lock(lock, 0):
                if market == "ashares":
                    # Importers may open the previous pack directly to get its directory.
                    with _lock(parent / ".market-commit.lock", 15):
                        _recover(parent / market)
                return func(root, *args, **kwargs)
        return run
    return decorate


def link_or_copy(source, target):
    try:
        target.hardlink_to(source)
    except OSError:
        copyfile(source, target)


def _recover(folder):
    prior = folder / ".assayer-pending"
    if not prior.is_dir():
        return
    marker = prior / "pending.json"
    if marker.exists():
        original = json.loads(marker.read_bytes())
        for name, existed in original.items():
            if not name or Path(name).name != name or type(existed) is not bool:
                raise ValueError("行情更新恢复清单无效")
            dest = folder / name
            backup = prior / (name + ".bak")
            if (prior / (name + ".new")).exists():
                continue  # This file had not yet been switched.
            if not existed:
                dest.unlink(missing_ok=True)
            elif backup.exists():
                backup.replace(dest)  # Idempotent if recovery itself was interrupted.
        marker.unlink()
    for path in prior.iterdir():
        if path.suffix in (".bak", ".new"):
            path.unlink()
    (prior / "pending.tmp").unlink(missing_ok=True)
    prior.rmdir()


@contextmanager
def snapshot(folder, *, writing=False):
    """Exclude only the brief publish phase, leaving downloads concurrent with reads."""
    lock = folder.parent / ".market-commit.lock"
    if not writing and not lock.exists() and not (folder / ".assayer-pending").exists():
        # Reading an untouched data source must not create files in it.
        yield
        if lock.exists():
            raise ValueError("读取期间行情开始更新，请重试")
        return
    with _lock(lock.resolve(), 15):
        _recover(folder)
        yield


def publish(folder, files):
    """Switch staged files. The pending marker is removed only after the last replace."""
    folder.mkdir(parents=True, exist_ok=True)
    with snapshot(folder, writing=True):
        prior = folder / ".assayer-pending"
        prior.mkdir()
        try:
            original = {}
            for name, staged in files.items():
                if not name or Path(name).name != name:
                    raise ValueError("行情文件名无效")
                staged.replace(prior / (name + ".new"))
                dest = folder / name
                original[name] = dest.is_file()
                if original[name]:
                    link_or_copy(dest, prior / (name + ".bak"))
            temp = prior / "pending.tmp"
            with temp.open("w", encoding="utf8") as out:
                json.dump(original, out)
                out.flush()
                os.fsync(out.fileno())
            marker = prior / "pending.json"
            temp.replace(marker)
            for name in files:
                (prior / (name + ".new")).replace(folder / name)
            marker.unlink()
        except BaseException:
            _recover(folder)
            raise
        # The marker is gone and the new data is active. A busy backup may be
        # cleaned on the next access without reporting an already committed write as failed.
        try:
            _recover(folder)
        except OSError:
            return
