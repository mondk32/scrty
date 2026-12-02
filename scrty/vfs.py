"""Virtual filesystem stored inside the sandbox container (a SQLite file).

All paths are virtual and relative to the sandbox root. Paths are
case-insensitive and stored in lower case. Every entry costs ENTRY_COST bytes
plus its path length plus its data length against the disk quota.
"""

import re

from .errors import ScrtyError

ENTRY_COST = 64
MAX_PATH_CHARS = 240
MAX_SEGMENT_CHARS = 64
MAX_PATH_DEPTH = 16
RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)
_SEGMENT = re.compile(r"[a-z0-9_](?:[a-z0-9_.-]*[a-z0-9_-])?")

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    parent TEXT NOT NULL,
    kind INTEGER NOT NULL,   -- 0 = file, 1 = directory
    data BLOB
);
CREATE INDEX IF NOT EXISTS files_parent ON files(parent);
"""


def _bad(message):
    return ScrtyError("E_PATH", f"invalid path: {message}")


def normalize(path):
    """Validate a virtual path and return its canonical form ('' means the root)."""
    if type(path) is not str:
        raise _bad("path must be a string")
    if len(path) > MAX_PATH_CHARS:
        raise _bad("path is too long")
    if path in ("", "."):
        return ""
    if not path.isascii():
        raise _bad("only ASCII characters are allowed")
    if "\\" in path:
        raise _bad("backslashes are not allowed; use '/'")
    if ":" in path:
        raise _bad("drive letters and ':' are not allowed")
    if path.startswith("/"):
        raise _bad("absolute paths are not allowed")
    segments = path.lower().split("/")
    if len(segments) > MAX_PATH_DEPTH:
        raise _bad("path is nested too deeply")
    for seg in segments:
        if seg == "..":
            raise _bad("'..' is not allowed")
        if seg in ("", "."):
            raise _bad("empty or '.' path segments are not allowed")
        if len(seg) > MAX_SEGMENT_CHARS:
            raise _bad("a path segment is too long")
        if not _SEGMENT.fullmatch(seg):
            raise _bad(f"segment {seg!r} may only use a-z, 0-9, '_', '-', '.' and must not end with '.'")
        if seg.split(".")[0] in RESERVED_NAMES:
            raise _bad(f"{seg!r} is a reserved name")
    return "/".join(segments)


def _parent(p):
    return p.rpartition("/")[0]


class VirtualFS:
    def __init__(self, db, quota):
        self.db = db
        self.quota = quota
        self.entries, self.used = self._measure("1=1", ())

    # ---- internals --------------------------------------------------------
    def _measure(self, where, params):
        row = self.db.execute(
            "SELECT COUNT(*), COALESCE(SUM(? + length(path) + COALESCE(length(data), 0)), 0) "
            f"FROM files WHERE {where}",
            (ENTRY_COST, *params),
        ).fetchone()
        return row[0], row[1]

    def _kind(self, p):
        if p == "":
            return 1
        row = self.db.execute("SELECT kind FROM files WHERE path = ?", (p,)).fetchone()
        return None if row is None else row[0]

    def _size(self, p):
        row = self.db.execute("SELECT COALESCE(length(data), 0) FROM files WHERE path = ?", (p,)).fetchone()
        return row[0]

    def _missing_dirs(self, p):
        segs, missing = p.split("/"), []
        for i in range(1, len(segs)):
            anc = "/".join(segs[:i])
            k = self._kind(anc)
            if k == 0:
                raise ScrtyError("E_IO", f"'{anc}' is a file, not a directory")
            if k is None:
                missing.append(anc)
        return missing

    def _reserve(self, delta):
        if delta > 0 and self.used + delta > self.quota:
            raise ScrtyError(
                "E_STORAGE",
                f"disk quota exceeded: need {delta} more bytes, "
                f"{max(self.quota - self.used, 0)} available (quota {self.quota})",
            )

    @staticmethod
    def _subtree(p):
        return "path = ? OR (path >= ? AND path < ?)", (p, p + "/", p + "0")

    # ---- public API -------------------------------------------------------
    def kind(self, path):
        """Return 0 (file), 1 (directory) or None (missing)."""
        return self._kind(normalize(path))

    def read(self, path, max_bytes=None):
        p = normalize(path)
        k = self._kind(p)
        if k is None:
            raise ScrtyError("E_NOTFOUND", f"no such file: '{p}'")
        if k == 1:
            raise ScrtyError("E_IO", f"'{p}' is a directory")
        if max_bytes is not None and self._size(p) > max_bytes:
            raise ScrtyError("E_LIMIT", f"file is larger than the allowed read size ({max_bytes} bytes)")
        return bytes(self.db.execute("SELECT data FROM files WHERE path = ?", (p,)).fetchone()[0])

    def write(self, path, data, append=False):
        p = normalize(path)
        if not p:
            raise ScrtyError("E_PATH", "invalid path: a file path is required")
        data = bytes(data)
        kind = self._kind(p)
        if kind == 1:
            raise ScrtyError("E_IO", f"'{p}' is a directory")
        old_size, missing = 0, []
        if kind == 0:
            old_size = self._size(p)
            if append:
                data = self.read(p) + data
        else:
            missing = self._missing_dirs(p)
        delta = len(data) - old_size + sum(ENTRY_COST + len(m) for m in missing)
        if kind is None:
            delta += ENTRY_COST + len(p)
        self._reserve(delta)
        for m in missing:
            self.db.execute("INSERT INTO files(path, parent, kind, data) VALUES (?, ?, 1, NULL)", (m, _parent(m)))
        self.db.execute("INSERT OR REPLACE INTO files(path, parent, kind, data) VALUES (?, ?, 0, ?)", (p, _parent(p), data))
        self.used += delta
        self.entries += len(missing) + (1 if kind is None else 0)

    def mkdir(self, path):
        p = normalize(path)
        if not p:
            return
        k = self._kind(p)
        if k == 1:
            return
        if k == 0:
            raise ScrtyError("E_IO", f"'{p}' is a file, not a directory")
        todo = self._missing_dirs(p) + [p]
        self._reserve(sum(ENTRY_COST + len(m) for m in todo))
        for m in todo:
            self.db.execute("INSERT INTO files(path, parent, kind, data) VALUES (?, ?, 1, NULL)", (m, _parent(m)))
            self.used += ENTRY_COST + len(m)
            self.entries += 1

    def list(self, path):
        p = normalize(path)
        k = self._kind(p)
        if k is None:
            raise ScrtyError("E_NOTFOUND", f"no such directory: '{p}'")
        if k == 0:
            raise ScrtyError("E_IO", f"'{p}' is a file, not a directory")
        rows = self.db.execute("SELECT path, kind FROM files WHERE parent = ? ORDER BY path", (p,)).fetchall()
        return [r[0].rpartition("/")[2] + ("/" if r[1] == 1 else "") for r in rows]

    def remove(self, path):
        p = normalize(path)
        if not p:
            raise ScrtyError("E_PATH", "invalid path: the sandbox root cannot be removed")
        if self._kind(p) is None:
            raise ScrtyError("E_NOTFOUND", f"no such file or directory: '{p}'")
        where, params = self._subtree(p)
        count, freed = self._measure(where, params)
        self.db.execute(f"DELETE FROM files WHERE {where}", params)
        self.used -= freed
        self.entries -= count

    def walk(self, p):
        """All (path, kind) pairs under normalized path `p` (including `p`), parents first."""
        if p == "":
            rows = self.db.execute("SELECT path, kind FROM files ORDER BY path")
        else:
            where, params = self._subtree(p)
            rows = self.db.execute(f"SELECT path, kind FROM files WHERE {where} ORDER BY path", params)
        return rows.fetchall()

    def total_bytes(self, p):
        """Sum of file data sizes under normalized path `p`."""
        if p == "":
            where, params = "1=1", ()
        else:
            where, params = self._subtree(p)
        return self.db.execute(
            f"SELECT COALESCE(SUM(COALESCE(length(data), 0)), 0) FROM files WHERE {where}", params
        ).fetchone()[0]
