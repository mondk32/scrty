"""Tools: the only way a script can reach anything outside the interpreter.

A tool is declared by the host with a name, typed named arguments, and a
required permission. A script can call a tool only if the sandbox was created
with that permission granted. Every call is written to the audit log.
"""

import re
from dataclasses import dataclass
from typing import Callable

from .errors import ScrtyError
from .values import type_name

TYPE_CHECKS = {"string": str, "int": int, "float": float, "bool": bool, "list": list, "map": dict}
NAME_RE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*")


@dataclass(frozen=True)
class Tool:
    name: str           # for example "fs.read"
    params: dict        # argument name -> "string" | "int" | "float" | "bool" | "list" | "map" | "any"
    permission: str     # permission required to call it, for example "fs.read"
    fn: Callable        # fn(ctx, args_dict) -> None/bool/int/float/str/list/dict
    doc: str = ""

    def __post_init__(self):
        if not NAME_RE.fullmatch(self.name):
            raise ScrtyError("E_CONFIG", f"invalid tool name '{self.name}'")
        if not NAME_RE.fullmatch(self.permission):
            raise ScrtyError("E_CONFIG", f"invalid permission name '{self.permission}'")
        for pname, ptype in self.params.items():
            if ptype != "any" and ptype not in TYPE_CHECKS:
                raise ScrtyError("E_CONFIG", f"tool '{self.name}': unknown type '{ptype}' for argument '{pname}'")


class ToolRegistry:
    def __init__(self):
        self._tools = {}

    def register(self, tool):
        if tool.name in self._tools:
            raise ScrtyError("E_CONFIG", f"tool '{tool.name}' is already registered")
        self._tools[tool.name] = tool

    def get(self, name):
        return self._tools.get(name)


class ToolContext:
    """What a tool function receives from the host."""

    def __init__(self, vfs, limits):
        self.vfs = vfs
        self.limits = limits


def _clip(s, n=60):
    return s if len(s) <= n else s[: n - 3] + "..."


def _brief(v):
    t = type_name(v)
    if t == "string":
        return _clip(v)
    if t in ("list", "map"):
        return f"<{t} of {len(v)}>"
    return repr(v)


class ToolHost:
    """Checks permissions and argument types, audits, then runs the tool."""

    def __init__(self, registry, granted, audit, ctx):
        self.registry = registry
        self.granted = frozenset(granted)
        self.audit = audit
        self.ctx = ctx

    def call(self, name, args):
        tool = self.registry.get(name)
        if tool is None:
            self.audit.record("tool.unknown", tool=_clip(name))
            raise ScrtyError("E_TOOL", f"unknown tool '{_clip(name)}'")
        if tool.permission not in self.granted:
            self.audit.record("capability.denied", tool=tool.name, permission=tool.permission)
            raise ScrtyError(
                "E_DENIED", f"tool '{tool.name}' requires permission '{tool.permission}', which was not granted"
            )
        missing = [p for p in tool.params if p not in args]
        extra = [_clip(k) for k in args if k not in tool.params]
        if missing or extra:
            raise ScrtyError("E_TOOL", f"tool '{tool.name}' arguments mismatch: missing {missing}, unexpected {extra}")
        for pname, ptype in tool.params.items():
            if ptype != "any" and type(args[pname]) is not TYPE_CHECKS[ptype]:
                raise ScrtyError(
                    "E_TOOL", f"argument '{pname}' of tool '{tool.name}' must be {ptype}, got {type_name(args[pname])}"
                )
        self.audit.record(
            "capability.use",
            tool=tool.name,
            permission=tool.permission,
            args={k: _brief(v) for k, v in args.items()},
        )
        try:
            return tool.fn(self.ctx, args)
        except ScrtyError as e:
            self.audit.record("tool.error", force=True, tool=tool.name, code=e.code)
            raise
        except Exception as e:  # never leak host exception text to the script
            self.audit.record("tool.error", force=True, tool=tool.name, code="E_TOOL", exception=type(e).__name__)
            raise ScrtyError("E_TOOL", f"tool '{tool.name}' failed internally") from None


# ---- built-in filesystem tools (operate on the virtual filesystem only) -------
def _fs_read(ctx, a):
    data = ctx.vfs.read(a["path"], max_bytes=ctx.limits.max_string * 4)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ScrtyError("E_DECODE", "file is not valid UTF-8 text") from None


def _encode(text):
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        raise ScrtyError("E_DECODE", "string cannot be encoded as UTF-8") from None


def _fs_write(ctx, a):
    ctx.vfs.write(a["path"], _encode(a["content"]))


def _fs_append(ctx, a):
    ctx.vfs.write(a["path"], _encode(a["content"]), append=True)


def _fs_list(ctx, a):
    return ctx.vfs.list(a["path"])


def _fs_exists(ctx, a):
    return ctx.vfs.kind(a["path"]) is not None


def _fs_remove(ctx, a):
    ctx.vfs.remove(a["path"])


def fs_tools():
    p = {"path": "string"}
    pc = {"path": "string", "content": "string"}
    return [
        Tool("fs.read", p, "fs.read", _fs_read, "Read a UTF-8 text file."),
        Tool("fs.list", p, "fs.read", _fs_list, "List a directory (directories end with '/')."),
        Tool("fs.exists", p, "fs.read", _fs_exists, "Check whether a path exists."),
        Tool("fs.write", pc, "fs.write", _fs_write, "Create or replace a text file (parents are created)."),
        Tool("fs.append", pc, "fs.write", _fs_append, "Append text to a file (created if missing)."),
        Tool("fs.remove", p, "fs.write", _fs_remove, "Remove a file or a directory tree."),
    ]
