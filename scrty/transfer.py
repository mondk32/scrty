"""Host-controlled bridge: import (host -> sandbox) and export (sandbox -> host).

These functions are never reachable from scrty code. Both are size-checked
against the sandbox quotas, and both refuse symbolic links and junctions.
"""

import os
import shutil
import stat

from .errors import ScrtyError
from .vfs import ENTRY_COST, normalize


def _is_link(path):
    """True for symlinks and Windows reparse points (junctions, mount points)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    return stat.S_ISLNK(st.st_mode) or bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def import_path(vfs, host_path, dest=None, progress=None):
    """Copy a host file or folder into the sandbox. Existing files are overwritten."""
    src = os.path.abspath(host_path)
    if not os.path.lexists(src):
        raise ScrtyError("E_IMPORT", f"source does not exist: {host_path}")
    if _is_link(src):
        raise ScrtyError("E_IMPORT", "symbolic links and junctions are not allowed")
    base = normalize(dest) if dest is not None else normalize(os.path.basename(src))

    plan, seen, need = [], set(), 0

    def add(vpath, kind, hpath, size):
        nonlocal need
        if vpath in seen:
            raise ScrtyError("E_IMPORT", f"two source names map to the same sandbox path '{vpath}'")
        seen.add(vpath)
        need += ENTRY_COST + len(vpath) + size
        if vfs.used + need > vfs.quota:
            raise ScrtyError(
                "E_STORAGE",
                f"import does not fit: needs at least {need} bytes, "
                f"{max(vfs.quota - vfs.used, 0)} available (quota {vfs.quota})",
            )
        plan.append((vpath, kind, hpath, size))

    if os.path.isfile(src):
        add(base, 0, src, os.lstat(src).st_size)
    elif os.path.isdir(src):
        if base:
            add(base, 1, None, 0)
        stack = [(src, base)]
        while stack:
            folder, vbase = stack.pop()
            with os.scandir(folder) as it:
                children = sorted(it, key=lambda e: e.name)
            for e in children:
                if _is_link(e.path):
                    raise ScrtyError("E_IMPORT", f"symbolic links and junctions are not allowed: {e.path}")
                vp = normalize((vbase + "/" if vbase else "") + e.name)
                if e.is_dir(follow_symlinks=False):
                    add(vp, 1, None, 0)
                    stack.append((e.path, vp))
                elif e.is_file(follow_symlinks=False):
                    add(vp, 0, e.path, e.stat(follow_symlinks=False).st_size)
                else:
                    raise ScrtyError("E_IMPORT", f"unsupported file type: {e.path}")
                if progress:
                    progress()
    else:
        raise ScrtyError("E_IMPORT", "source is neither a regular file nor a folder")

    files = dirs = nbytes = 0
    for vpath, kind, hpath, size in plan:
        if kind == 1:
            vfs.mkdir(vpath)
            dirs += 1
        else:
            with open(hpath, "rb") as f:
                data = f.read(size + 1)
            if len(data) != size:
                raise ScrtyError("E_IMPORT", f"file changed while importing: {hpath}")
            vfs.write(vpath, data)
            files += 1
            nbytes += size
        if progress:
            progress()
    return {"dest": base, "files": files, "dirs": dirs, "bytes": nbytes}


def _write_new(path, data):
    with open(path, "xb") as f:  # "x": never overwrite, never follow an existing link
        f.write(data)


def export_path(vfs, sandbox_path, host_path, max_bytes, progress=None):
    """Copy a sandbox file or folder out to a NEW host path (never overwrites)."""
    p = normalize(sandbox_path)
    kind = vfs.kind(p)
    if kind is None:
        raise ScrtyError("E_NOTFOUND", f"no such file or directory: '{p}'")
    total = vfs.total_bytes(p)
    if total > max_bytes:
        raise ScrtyError("E_EXPORT", f"export is {total} bytes, which exceeds the limit of {max_bytes} bytes")
    dest = os.path.abspath(host_path)
    if not os.path.isdir(os.path.dirname(dest)):
        raise ScrtyError("E_EXPORT", "the destination's parent folder does not exist")
    if os.path.lexists(dest):
        raise ScrtyError("E_EXPORT", f"destination already exists: {host_path}")

    if kind == 0:
        _write_new(dest, vfs.read(p))
        return {"files": 1, "dirs": 0, "bytes": total}

    files = dirs = 0
    os.mkdir(dest)
    try:
        for vpath, k in vfs.walk(p):
            if vpath == p:
                continue
            if normalize(vpath) != vpath:  # defense in depth against a tampered container
                raise ScrtyError("E_EXPORT", f"refusing to export unsafe path '{vpath}'")
            rel = vpath[len(p) + 1 :] if p else vpath
            target = os.path.join(dest, *rel.split("/"))
            if k == 1:
                os.mkdir(target)
                dirs += 1
            else:
                _write_new(target, vfs.read(vpath))
                files += 1
            if progress:
                progress()
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)  # remove the partial export we created
        raise
    return {"files": files, "dirs": dirs, "bytes": total}
