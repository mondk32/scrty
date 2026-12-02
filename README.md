# scrty

A tiny programming language for AI agents that run untrusted tasks inside a hard sandbox.
Pure Python 3.11+ standard library. Runs on plain Windows (no WSL, Docker, or VM).

- Small, unambiguous grammar; no implicit conversions; deterministic.
- Deny by default: no network, processes, environment, or host filesystem. Scripts can only call **tools** the host
  registered, and only if the permission was granted when the sandbox was created.
- Hard limits: memory budget, disk quota, step count, wall-clock time, call depth, string and collection sizes.
- Every runtime error is structured JSON: `{"code", "message", "line", "column"}`.
- A sandbox is one container file. Deleting it is one `os.remove` (never the Recycle Bin).

See [SPEC.md](SPEC.md) for the full grammar, types, errors, capability model, and limits.

## Windows setup

1. Install Python 3.11 or newer from <https://www.python.org/downloads/> (tick "Add python.exe to PATH").
2. Open PowerShell or Command Prompt in this folder and check: `py -3 --version`
3. Nothing else to install. Run the CLI with `py -m scrty ...` (or `python -m scrty ...`).
   Optional shortcut in Command Prompt: `doskey scrty=py -m scrty $*`

Linux and macOS work the same way with `python3 -m scrty ...`.

## Usage

```
scrty new <name> --mem 64MB --disk 128MB --cpu-steps 10000000 --timeout 30s [--grant fs.read,fs.write]
scrty import <name> <host_path> [dest]
scrty run <name> <script.scrty> [--json] [--hard-mem]
scrty export <name> <sandbox_path> <host_path>
scrty delete <name> [--force] [--wipe]
scrty info <name>
```

Global option: `--home DIR` (default `./.scrty` or `%SCRTY_HOME%`).

Assumption: a new sandbox has **no permissions**, so `new` accepts `--grant` to give it the ones it needs.

### Example session (PowerShell)

```powershell
py -m scrty new demo --mem 64MB --disk 16MB --timeout 10s --grant fs.read,fs.write
py -m scrty import demo examples\app.log logs/app.log
py -m scrty run demo examples\agent_report.scrty
py -m scrty run demo examples\agent_report.scrty --json
py -m scrty export demo out/report.txt report.txt
py -m scrty info demo
py -m scrty delete demo --force
```

`run` exit codes: `0` success, `1` script error, `2` host or usage error. With `--json` the result looks like:

```json
{
  "ok": false,
  "output": "",
  "error": {"code": "E_NAME", "message": "undefined variable 'y'", "line": 2, "column": 7},
  "steps": 12,
  "peak_mem_bytes": 0,
  "elapsed_ms": 1
}
```

### Optional Windows hard memory cap

`scrty run demo job.scrty --hard-mem` also wraps the process in a Windows Job Object capped at
`2 * mem + 256MB` (see `scrty/winjob.py`, `ctypes` only). On other systems the flag fails with a clear error.

## Sample agent-style script

`examples/agent_report.scrty` reads an imported log, counts levels, tolerates malformed lines with `try/catch`,
and writes a report:

```
fn parse_line(line) {
    let parts = split(line, " ");
    if len(parts) < 2 {
        throw "malformed log line: " + line;
    }
    return {"level": parts[0], "text": join(slice(parts, 1, len(parts)), " ")};
}

let raw = tool("fs.read", {"path": "logs/app.log"});
let counts = {};
for line in split(trim(raw), "\n") {
    try {
        let entry = parse_line(line);
        if contains(counts, entry["level"]) {
            counts[entry["level"]] = counts[entry["level"]] + 1;
        } else {
            counts[entry["level"]] = 1;
        }
    } catch e {
        print("skipped:", e["message"]);
    }
}
tool("fs.write", {"path": "out/summary.txt", "content": str(counts)});
print(counts);
```

## Using it from Python (host-registered tools)

```python
from scrty import Limits, Sandbox, Tool

box = Sandbox.create("boxes", "agent1", Limits(cpu_steps=1_000_000), grants=["fs.read", "text.shout"])
shout = Tool("text.shout", {"text": "string"}, "text.shout", lambda ctx, a: a["text"].upper())
result = box.run('print(tool("text.shout", {"text": "hello"}));', extra_tools=[shout])
print(result["output"])      # HELLO
box.delete()
```

## Tests

```
py -m unittest discover -s tests -t . -v
```

The suite includes escape attempts: path traversal, huge allocations, infinite loops, deep recursion, reaching Python
internals, writing past the quota, unauthorized tools, symlink imports, and deleting a sandbox while it is running.

## Layout

| File | Role |
|------|------|
| `scrty/brand.py` | the language name (rename here) |
| `scrty/lexer.py`, `parser.py`, `nodes.py` | source to tokens to AST |
| `scrty/interpreter.py`, `stdlib.py`, `values.py` | tree-walking interpreter and built-ins |
| `scrty/limits.py` | limits and the resource `Meter` |
| `scrty/vfs.py`, `audit.py`, `transfer.py` | virtual filesystem, audit log, import/export |
| `scrty/tools.py` | tool declarations, permission checks, built-in `fs.*` tools |
| `scrty/sandbox.py` | create / run / import / export / info / delete |
| `scrty/winjob.py` | optional Windows Job Object memory cap |
| `scrty/cli.py` | command line |

## Assumptions

- Paths inside a sandbox are case-insensitive, lower-cased, and limited to `a-z 0-9 _ - .`; other names are rejected on import.
- The memory limit is a cumulative allocation budget, not a live-memory measurement.
- Export never overwrites an existing host file or folder.
- Scripts and tools handle UTF-8 text; binary files can be imported and exported but not read as text.
- Renaming the language: change `scrty/brand.py` and rename the `scrty/` folder.
