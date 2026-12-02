"""Sandbox lifecycle: create, run, import, export, info, delete.

A sandbox is ONE container file (<home>/<name>.box, a SQLite database) holding
the virtual filesystem, the audit log, and the metadata. Deleting a sandbox is a
single os.remove of that file. Short-lived sidecar files exist only while
something is running: <name>.box.lock (heartbeat) and <name>.box.stop (stop request).
"""

import contextlib
import hashlib
import json
import os
import re
import signal
import sqlite3
import time
from datetime import datetime, timezone

from . import audit as audit_mod
from . import transfer, vfs as vfs_mod
from .brand import CONTAINER_EXT, HOME_DIR, HOME_ENV
from .errors import ScrtyError
from .interpreter import execute
from .limits import Limits, Meter
from .tools import NAME_RE as PERMISSION_RE
from .tools import ToolContext, ToolHost, ToolRegistry, fs_tools

NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
STALE_AFTER = 5.0  # a lock whose heartbeat is older than this is considered abandoned

META_SCHEMA = "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"


def default_home(explicit=None):
    return os.path.abspath(explicit or os.environ.get(HOME_ENV) or os.path.join(os.getcwd(), HOME_DIR))


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _meta_get(db, key, default=None):
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return default if row is None else json.loads(row[0])


def _meta_set(db, key, value):
    db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, json.dumps(value)))


def _remove_file(path, retries=20):
    """Direct os-level removal (never the Recycle Bin), retrying briefly on Windows sharing errors."""
    for _ in range(retries):
        try:
            os.remove(path)
            return
        except FileNotFoundError:
            return
        except PermissionError:
            time.sleep(0.05)
    try:
        os.remove(path)
    except FileNotFoundError:
        return
    except OSError as e:
        raise ScrtyError("E_SANDBOX", f"cannot remove {path}: {e.strerror}") from None


def _wipe_file(path):
    """Overwrite a file with zeros (best effort; SSD wear-levelling may keep old blocks)."""
    size = os.path.getsize(path)
    chunk = bytes(1 << 20)
    with open(path, "r+b") as f:
        left = size
        while left > 0:
            n = min(left, len(chunk))
            f.write(chunk[:n])
            left -= n
        f.flush()
        os.fsync(f.fileno())


class Sandbox:
    def __init__(self, home, name):
        if type(name) is not str or not NAME_RE.fullmatch(name) or name in vfs_mod.RESERVED_NAMES:
            raise ScrtyError(
                "E_SANDBOX", "invalid sandbox name (use 1-32 chars of a-z, 0-9, '_', '-'; not a reserved name)"
            )
        self.home = os.path.abspath(home)
        self.name = name
        self.box = os.path.join(self.home, name + CONTAINER_EXT)
        self.lock_path = self.box + ".lock"
        self.stop_path = self.box + ".stop"

    # ---- creation ---------------------------------------------------------
    @classmethod
    def create(cls, home, name, limits=None, grants=()):
        sb = cls(home, name)
        limits = (limits or Limits()).validate()
        grants = sorted(set(grants))
        for g in grants:
            if not PERMISSION_RE.fullmatch(g):
                raise ScrtyError("E_CONFIG", f"invalid permission name '{g}'")
        os.makedirs(sb.home, exist_ok=True)
        if os.path.exists(sb.box):
            raise ScrtyError("E_SANDBOX", f"sandbox '{name}' already exists")
        db = sqlite3.connect(sb.box)
        try:
            db.executescript(META_SCHEMA + vfs_mod.SCHEMA + audit_mod.SCHEMA)
            for k, v in {
                "format": 1, "name": name, "created": _now(), "limits": limits.to_dict(),
                "grants": grants, "runs": 0, "last_run": None,
            }.items():
                _meta_set(db, k, v)
            db.commit()
        except BaseException:
            db.close()
            _remove_file(sb.box)
            raise
        db.close()
        return sb

    def exists(self):
        return os.path.exists(self.box)

    # ---- locking ----------------------------------------------------------
    def _lock_fresh(self):
        try:
            return time.time() - os.path.getmtime(self.lock_path) < STALE_AFTER
        except OSError:
            return False

    def _acquire(self, op):
        for _ in range(2):
            try:
                fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if self._lock_fresh():
                    raise ScrtyError("E_SANDBOX", f"sandbox '{self.name}' is busy; '{op}' refused") from None
                _remove_file(self.lock_path)  # abandoned lock from a crashed process
                continue
            with os.fdopen(fd, "w") as f:
                json.dump({"pid": os.getpid(), "op": op}, f)
            _remove_file(self.stop_path)  # a stop request only applies to a holder that already exists
            return
        raise ScrtyError("E_SANDBOX", f"sandbox '{self.name}' is busy; '{op}' refused")

    def _beat(self):
        """Called periodically by whatever holds the lock: refresh heartbeat, honor stop requests."""
        if os.path.exists(self.stop_path):
            raise ScrtyError("E_STOPPED", "the sandbox is being deleted; execution was stopped")
        try:
            os.utime(self.lock_path, None)
        except OSError:
            raise ScrtyError("E_STOPPED", "the sandbox lock was lost; execution was stopped") from None

    @contextlib.contextmanager
    def _session(self, op):
        if not self.exists():
            raise ScrtyError("E_SANDBOX", f"sandbox '{self.name}' does not exist")
        self._acquire(op)
        db = None
        try:
            if not self.exists():
                raise ScrtyError("E_SANDBOX", f"sandbox '{self.name}' does not exist")
            db = sqlite3.connect(self.box, timeout=5)
            yield db
        finally:
            if db is not None:
                try:
                    db.rollback()  # no-op after commit; discards work when stopped or failed
                except sqlite3.Error:
                    pass
                db.close()
            _remove_file(self.lock_path)

    # ---- operations -------------------------------------------------------
    def run(self, source, script_name="<script>", extra_tools=()):
        """Run a script. Script errors are returned in the result; host errors are raised."""
        with self._session("run") as db:
            limits = Limits.from_dict(_meta_get(db, "limits"))
            grants = set(_meta_get(db, "grants"))
            audit = audit_mod.Audit(db)
            vfs = vfs_mod.VirtualFS(db, limits.disk_bytes)
            registry = ToolRegistry()
            for tool in list(fs_tools()) + list(extra_tools):
                registry.register(tool)
            host = ToolHost(registry, grants, audit, ToolContext(vfs, limits))
            meter = Meter(limits, hook=self._beat)

            raw = source.encode("utf-8", "replace")
            audit.record("run.start", force=True, script=script_name, bytes=len(raw),
                         sha256=hashlib.sha256(raw).hexdigest())
            result = execute(source, meter, host)
            err = result["error"]
            if err is not None and err["code"] == "E_STOPPED":
                return result  # the session rolls back; the sandbox is being deleted
            if err is not None:
                audit.record("error", force=True, **err)
            audit.record("run.end", force=True, ok=result["ok"], steps=result["steps"])
            _meta_set(db, "runs", _meta_get(db, "runs", 0) + 1)
            _meta_set(db, "last_run", {
                "ok": result["ok"], "steps": result["steps"],
                "peak_mem_bytes": result["peak_mem_bytes"], "elapsed_ms": result["elapsed_ms"],
            })
            db.commit()
            result["disk_used"] = vfs.used
            return result

    def _transfer(self, op, fields, action):
        with self._session(op) as db:
            limits = Limits.from_dict(_meta_get(db, "limits"))
            audit = audit_mod.Audit(db)
            vfs = vfs_mod.VirtualFS(db, limits.disk_bytes)
            try:
                try:
                    summary = action(vfs, limits)
                except OSError as e:
                    raise ScrtyError("E_" + op.upper(), str(e.strerror or e)) from None
            except ScrtyError as e:
                if e.code == "E_STOPPED":
                    raise
                db.rollback()  # undo partial changes, keep the error record
                audit.record("error", force=True, op=op, code=e.code, message=e.message, **fields)
                db.commit()
                raise
            audit.record(op, force=True, **fields, **summary)
            db.commit()
            return summary

    def import_path(self, host_path, dest=None):
        """Copy a host file/folder into the sandbox (host-only operation)."""
        return self._transfer(
            "import", {"host_path": str(host_path)},
            lambda vfs, limits: transfer.import_path(vfs, host_path, dest, self._beat),
        )

    def export_path(self, sandbox_path, host_path):
        """Copy a sandbox file/folder out to a new host path (host-only operation)."""
        return self._transfer(
            "export", {"host_path": str(host_path), "sandbox_path": str(sandbox_path)},
            lambda vfs, limits: transfer.export_path(vfs, sandbox_path, host_path, limits.disk_bytes, self._beat),
        )

    def info(self):
        if not self.exists():
            raise ScrtyError("E_SANDBOX", f"sandbox '{self.name}' does not exist")
        db = sqlite3.connect(self.box, timeout=5)
        try:
            limits = Limits.from_dict(_meta_get(db, "limits"))
            vfs = vfs_mod.VirtualFS(db, limits.disk_bytes)
            return {
                "name": self.name,
                "path": self.box,
                "created": _meta_get(db, "created"),
                "running": self._lock_fresh(),
                "grants": _meta_get(db, "grants"),
                "limits": limits.to_dict(),
                "usage": {
                    "disk_used": vfs.used,
                    "disk_entries": vfs.entries,
                    "audit_entries": audit_mod.Audit(db).count,
                    "runs": _meta_get(db, "runs", 0),
                    "last_run": _meta_get(db, "last_run"),
                },
            }
        finally:
            db.close()

    def audit_log(self):
        if not self.exists():
            raise ScrtyError("E_SANDBOX", f"sandbox '{self.name}' does not exist")
        db = sqlite3.connect(self.box, timeout=5)
        try:
            rows = db.execute("SELECT seq, ts, event, detail FROM audit ORDER BY seq").fetchall()
        finally:
            db.close()
        return [{"seq": r[0], "ts": r[1], "event": r[2], "detail": json.loads(r[3])} for r in rows]

    # ---- deletion ---------------------------------------------------------
    def delete(self, wipe=False, stop_timeout=5.0):
        """Stop anything running in the sandbox, then permanently remove the container file."""
        if not self.exists() and not os.path.exists(self.lock_path):
            raise ScrtyError("E_SANDBOX", f"sandbox '{self.name}' does not exist")

        deadline = time.monotonic() + stop_timeout
        while self._lock_fresh():
            with open(self.stop_path, "w") as f:  # rewritten every loop: survives a racing lock acquire
                f.write("stop")
            if time.monotonic() > deadline:
                break
            time.sleep(0.02)

        if self._lock_fresh():  # cooperative stop failed: terminate the holder process
            pid = None
            try:
                with open(self.lock_path) as f:
                    pid = json.load(f).get("pid")
            except (OSError, ValueError):
                pass
            if isinstance(pid, int) and pid != os.getpid():
                try:
                    os.kill(pid, signal.SIGTERM)  # TerminateProcess on Windows
                except OSError:
                    pass
                time.sleep(0.2)
            else:
                raise ScrtyError("E_SANDBOX", "the sandbox is still running and could not be stopped")

        _remove_file(self.lock_path)
        if wipe and self.exists():
            _wipe_file(self.box)
        for suffix in ("", "-journal", "-wal", "-shm"):
            _remove_file(self.box + suffix)
        _remove_file(self.stop_path)
