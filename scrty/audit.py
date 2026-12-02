"""Append-only audit log stored in the sandbox container.

SQLite triggers reject UPDATE and DELETE on the table, so neither scripts nor
the interpreter can alter history. (A host with raw database access could drop
the triggers; the host is trusted. Deleting the sandbox removes the log.)
"""

import json
from datetime import datetime, timezone

from .errors import ScrtyError

MAX_ENTRIES = 50_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


class Audit:
    def __init__(self, db):
        self.db = db
        self.count = db.execute("SELECT COUNT(*) FROM audit").fetchone()[0]

    def record(self, event, force=False, **detail):
        """Append one entry. Capability uses are refused once the log is full;
        lifecycle entries (force=True) are always written."""
        if not force and self.count >= MAX_ENTRIES:
            raise ScrtyError("E_AUDIT", "the audit log is full; no further capability use is allowed")
        ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        self.db.execute(
            "INSERT INTO audit(ts, event, detail) VALUES (?, ?, ?)",
            (ts, event, json.dumps(detail, sort_keys=True)),
        )
        self.count += 1
