"""Command-line interface. Exit codes: 0 ok, 1 script error, 2 host/usage error."""

import argparse
import json
import os
import sys

from . import winjob
from .brand import NAME, VERSION
from .errors import ScrtyError, format_error
from .limits import GB, KB, MB, Limits, parse_duration, parse_size
from .sandbox import Sandbox, default_home


def fmt_bytes(n):
    for unit, size in (("GB", GB), ("MB", MB), ("KB", KB)):
        if n >= size and n % size == 0:
            return f"{n // size}{unit}"
    return f"{n} B"


def _box(args):
    return Sandbox(default_home(args.home), args.name)


def cmd_new(args):
    limits = Limits(
        mem_bytes=parse_size(args.mem),
        disk_bytes=parse_size(args.disk),
        cpu_steps=args.cpu_steps,
        timeout_s=parse_duration(args.timeout),
    )
    grants = [g.strip() for g in args.grant.split(",") if g.strip()]
    sb = Sandbox.create(default_home(args.home), args.name, limits, grants)
    print(f"created sandbox '{sb.name}' at {sb.box}")
    print(f"granted permissions: {', '.join(grants) if grants else '(none)'}")
    return 0


def cmd_import(args):
    s = _box(args).import_path(args.host_path, args.dest)
    print(f"imported {s['files']} file(s), {s['dirs']} folder(s), {s['bytes']} bytes into '{s['dest'] or '/'}'")
    return 0


def cmd_export(args):
    s = _box(args).export_path(args.sandbox_path, args.host_path)
    print(f"exported {s['files']} file(s), {s['dirs']} folder(s), {s['bytes']} bytes to {args.host_path}")
    return 0


def cmd_run(args):
    try:
        try:
            with open(args.script, "r", encoding="utf-8-sig") as f:
                source = f.read()
        except OSError as e:
            raise ScrtyError("E_HOST", f"cannot read script: {e.strerror}") from None
        except UnicodeDecodeError:
            raise ScrtyError("E_HOST", "script is not valid UTF-8") from None
        box = _box(args)
        if args.hard_mem:
            mem = box.info()["limits"]["mem_bytes"]
            winjob.apply_memory_limit(2 * mem + winjob.HEADROOM)
        result = box.run(source, script_name=os.path.basename(args.script))
    except ScrtyError as e:
        if args.json:
            print(json.dumps({"ok": False, "output": "", "error": e.to_dict()}, indent=2))
        else:
            print(e.format(), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        sys.stdout.write(result["output"])
        if result["error"]:
            print(format_error(result["error"]), file=sys.stderr)
    return 0 if result["ok"] else 1


def cmd_delete(args):
    box = _box(args)
    if not box.exists() and not os.path.exists(box.lock_path):
        raise ScrtyError("E_SANDBOX", f"sandbox '{box.name}' does not exist")
    if not args.force:
        try:
            answer = input(f"Permanently delete sandbox '{box.name}' and everything in it? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("aborted")
            return 1
    box.delete(wipe=args.wipe)
    print(f"deleted sandbox '{box.name}'")
    return 0


def cmd_info(args):
    i = _box(args).info()
    lim, use = i["limits"], i["usage"]
    last = use["last_run"]
    print(f"sandbox:   {i['name']}  ({'running' if i['running'] else 'idle'})")
    print(f"container: {i['path']}")
    print(f"created:   {i['created']}")
    print(f"grants:    {', '.join(i['grants']) if i['grants'] else '(none)'}")
    print("limits:")
    print(f"  memory budget:   {fmt_bytes(lim['mem_bytes'])}")
    print(f"  disk quota:      {fmt_bytes(lim['disk_bytes'])}")
    print(f"  cpu steps:       {lim['cpu_steps']}")
    print(f"  timeout:         {lim['timeout_s']:g} s")
    print(f"  max call depth:  {lim['max_depth']}")
    print(f"  max string:      {lim['max_string']} chars")
    print(f"  max collection:  {lim['max_collection']} items")
    print(f"  max output:      {lim['max_output']} chars")
    print("usage:")
    print(f"  disk:            {use['disk_used']} / {lim['disk_bytes']} bytes ({use['disk_entries']} entries)")
    print(f"  audit entries:   {use['audit_entries']}")
    print(f"  runs:            {use['runs']}")
    if last:
        print(f"  last run:        ok={last['ok']} steps={last['steps']} "
              f"peak_mem={last['peak_mem_bytes']} bytes, {last['elapsed_ms']} ms")
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog=NAME, description=f"{NAME}: a deny-by-default language for sandboxed agents.")
    p.add_argument("--version", action="version", version=f"{NAME} {VERSION}")
    p.add_argument("--home", help="folder that holds sandboxes (default: ./.%s or $%s_HOME)" % (NAME, NAME.upper()))
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("new", help="create a sandbox")
    s.add_argument("name")
    s.add_argument("--mem", default="64MB", help="memory budget (default 64MB)")
    s.add_argument("--disk", default="128MB", help="disk quota (default 128MB)")
    s.add_argument("--cpu-steps", type=int, default=10_000_000, help="max steps per run")
    s.add_argument("--timeout", default="30s", help="max wall-clock time per run")
    s.add_argument("--grant", default="", help="comma-separated permissions, e.g. fs.read,fs.write (default: none)")
    s.set_defaults(func=cmd_new)

    s = sub.add_parser("import", help="copy a host file/folder into a sandbox")
    s.add_argument("name")
    s.add_argument("host_path")
    s.add_argument("dest", nargs="?", default=None, help="virtual destination (default: the source name)")
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("run", help="run a script in a sandbox")
    s.add_argument("name")
    s.add_argument("script")
    s.add_argument("--json", action="store_true", help="print the result as JSON")
    s.add_argument("--hard-mem", action="store_true", help="Windows only: also apply a Job Object memory cap")
    s.set_defaults(func=cmd_run)

    s = sub.add_parser("export", help="copy a sandbox file/folder out to a new host path")
    s.add_argument("name")
    s.add_argument("sandbox_path")
    s.add_argument("host_path")
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("delete", help="stop and permanently delete a sandbox")
    s.add_argument("name")
    s.add_argument("--force", action="store_true", help="do not ask for confirmation")
    s.add_argument("--wipe", action="store_true", help="overwrite the container with zeros before removing it")
    s.set_defaults(func=cmd_delete)

    s = sub.add_parser("info", help="show limits and current usage")
    s.add_argument("name")
    s.set_defaults(func=cmd_info)
    return p


def main(argv=None):
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure:
        reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ScrtyError as e:
        print(e.format(), file=sys.stderr)
        return 2
