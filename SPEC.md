# scrty language and sandbox specification (v0.1)

The language name is defined once, in `scrty/brand.py`. Everything below uses `scrty`.

## 1. Design rules

- One obvious way to do each thing; no implicit conversions; no operator overloading.
- Deterministic: there is no clock, no randomness, no host input except granted tools.
  Maps keep insertion order. Same program + same sandbox state = same output.
- Deny by default: a program can do nothing but compute until the host grants permissions.

## 2. Lexical structure

- Source is UTF-8 text, at most 1,000,000 characters. Whitespace (including newlines) is not significant.
- Comments: `#` to the end of the line.
- Identifiers: `[A-Za-z_][A-Za-z0-9_]*` (ASCII only).
- Keywords: `let fn if else while for in return break continue try catch throw true false null and or not`.
- Integers: decimal digits, must fit a signed 64-bit integer. Floats: digits `.` digits (no exponent).
  Negative numbers are written with unary `-`.
- Strings: double-quoted, single line, escapes `\n \t \r \" \\` only.
- Operators/punctuation: `+ - * / % == != < <= > >= = ( ) [ ] { } , : ;`

## 3. Grammar (EBNF)

```ebnf
program     = { statement } ;
statement   = let_stmt | fn_stmt | if_stmt | while_stmt | for_stmt | try_stmt
            | return_stmt | break_stmt | continue_stmt | throw_stmt | simple_stmt ;

let_stmt      = "let" IDENT "=" expr ";" ;
fn_stmt       = "fn" IDENT "(" [ IDENT { "," IDENT } ] ")" block ;
if_stmt       = "if" expr block [ "else" ( if_stmt | block ) ] ;
while_stmt    = "while" expr block ;
for_stmt      = "for" IDENT "in" expr block ;
try_stmt      = "try" block "catch" IDENT block ;
return_stmt   = "return" [ expr ] ";" ;            (* only inside a function *)
break_stmt    = "break" ";" ;                       (* only inside a loop *)
continue_stmt = "continue" ";" ;                    (* only inside a loop *)
throw_stmt    = "throw" expr ";" ;
simple_stmt   = expr [ "=" expr ] ";" ;             (* left side of "=" must be a name or an index *)
block         = "{" { statement } "}" ;

expr       = or_expr ;
or_expr    = and_expr { "or" and_expr } ;
and_expr   = not_expr { "and" not_expr } ;
not_expr   = "not" not_expr | comparison ;
comparison = additive [ cmp_op additive ] ;         (* at most one comparison: no chaining *)
cmp_op     = "==" | "!=" | "<" | "<=" | ">" | ">=" ;
additive   = term { ( "+" | "-" ) term } ;
term       = unary { ( "*" | "/" | "%" ) unary } ;
unary      = "-" unary | postfix ;
postfix    = primary { "(" [ expr { "," expr } ] ")" | "[" expr "]" } ;
primary    = INT | FLOAT | STRING | "true" | "false" | "null" | IDENT
           | "(" expr ")" | list | map ;
list       = "[" [ expr { "," expr } ] "]" ;
map        = "{" [ pair { "," pair } ] "}" ;
pair       = expr ":" expr ;                        (* key must evaluate to a string *)
```

There are no trailing commas, no dot access, and no anonymous functions. Nesting deeper than 40 levels is a syntax error.

## 4. Types and semantics

| Type       | Notes |
|------------|-------|
| `null`     | the single null value |
| `bool`     | `true`, `false`; the only type allowed in conditions and with `and`/`or`/`not` |
| `int`      | signed 64-bit; overflow is `E_MATH` |
| `float`    | finite only; a non-finite result is `E_MATH` |
| `string`   | immutable; indexed by character |
| `list`     | mutable, shared by reference |
| `map`      | mutable, shared by reference, string keys, insertion-ordered |
| `function` | user functions (closures) and built-ins; opaque |

- **No implicit conversions.** `1 + 1.0`, `"a" + 1`, `if 1 {}` are `E_TYPE`. Use `int()`, `float()`, `str()`.
- Binary arithmetic needs two operands of the same type. `+` works on int, float, string, list. `- * / %` work on numbers.
- `/` and `%` on ints use floor semantics (`-7 / 2 == -4`, `-7 % 3 == 2`). Division by zero is `E_MATH`.
- Comparison `< <= > >=` works on two ints, two floats, or two strings (code-point order).
- `==` / `!=` work on any values. Values of different types are never equal (`1 != 1.0`, `true != 1`).
  Lists and maps compare structurally; functions compare by identity.
- Indexes are 0-based and must be in range (no negative indexes). Missing map keys are `E_KEY`.
- Variables are lexically scoped. `let` declares in the current block (redeclaring in the same block is `E_NAME`);
  assignment updates an existing variable. Built-in names can be shadowed with `let` but not assigned.
- `for x in list` iterates a snapshot; `for k in map` iterates a snapshot of the keys.
- `try { } catch e { }`: `e` is a map `{"code", "message", "line", "column"}`. Fatal errors (section 6) are not catchable.
- `throw "message";` raises `E_THROWN` with that message.
- Function calls need exactly the declared number of arguments (`E_ARITY`).

### Built-in functions

`print(...)`, `len(x)`, `str(x)`, `int(x)`, `float(x)`, `type(x)`, `range(n)` / `range(a, b)`, `push(list, v)`, `pop(list)`,
`keys(map)`, `values(map)`, `contains(x, item)`, `remove(map, key)`, `slice(x, start, end)`, `split(s, sep)`,
`join(list, sep)`, `trim(s)`, `sort(list)`, `tool(name, args_map)`.

`print` writes to the run's captured output (not to the host console directly). `sort` needs a homogeneous list of
ints, floats, or strings and returns a new list. `type` returns `null`, `bool`, `int`, `float`, `string`, `list`, `map`, or `function`.

## 5. Tools and the capability model

- The language has **no** built-in access to the network, processes, environment variables, the host filesystem,
  clocks, or randomness. There is no eval, no import, and no reflection. Scripts only ever hold scrty values;
  Python objects, builtins, and modules are unreachable.
- A **tool** is declared by the host: `Tool(name, params, permission, fn)` where `params` maps argument names to one of
  `string int float bool list map any`.
- A script calls a tool with `tool("fs.read", {"path": "notes.txt"})`. The call is checked in this order:
  1. the tool exists (else `E_TOOL`);
  2. its permission was granted when the sandbox was created (else `E_DENIED`);
  3. the argument names match exactly and types match (else `E_TOOL`);
  4. the use is written to the audit log, then the tool runs.
- Tool results are converted to scrty values; anything that is not null/bool/int/float/string/list/map is rejected (`E_TOOL`).
  Exceptions inside a tool never leak their text to the script.
- Permissions are granted with `scrty new --grant a,b` (or `Sandbox.create(..., grants=[...])`).

Built-in tools (all operate only on the virtual filesystem):

| Tool | Permission | Arguments | Result |
|------|------------|-----------|--------|
| `fs.read` | `fs.read` | `path` | file text (UTF-8) |
| `fs.list` | `fs.read` | `path` | sorted names; directories end with `/` |
| `fs.exists` | `fs.read` | `path` | bool |
| `fs.write` | `fs.write` | `path`, `content` | null; creates parent folders |
| `fs.append` | `fs.write` | `path`, `content` | null |
| `fs.remove` | `fs.write` | `path` | null; removes a file or a folder tree |

### Virtual paths

Relative to the sandbox root, `/`-separated, case-insensitive (stored lower-case). `""` or `"."` is the root.
Allowed characters per segment: `a-z 0-9 _ - .` (must not start with `.` or `-`, must not end with `.`).
Rejected with `E_PATH`: `..`, empty or `.` segments, absolute paths, drive letters and any `:`, backslashes,
non-ASCII, reserved Windows names (`con prn aux nul com1-9 lpt1-9`, with or without extension), segments over 64
characters, paths over 240 characters or deeper than 16 levels. There are no symlinks inside the filesystem.

### Import and export (host only)

- `import(host_path, dest)` copies a host file or folder into the sandbox. Symlinks and Windows junctions are rejected.
  Names must be valid virtual names. The import must fit in the free disk quota (checked before anything is written);
  a failed import is rolled back. Existing files are overwritten.
- `export(sandbox_path, host_path)` copies a sandbox file or folder to a **new** host path. It never overwrites, the
  parent folder must exist, and the size must not exceed the disk quota. A failed folder export is cleaned up.
- Scripts cannot call either operation.

### Audit log

Append-only (database triggers reject UPDATE/DELETE). Events: `run.start`, `run.end`, `capability.use`,
`capability.denied`, `tool.unknown`, `tool.error`, `import`, `export`, `error`. The log is capped at 50,000
entries; when full, further capability use fails with the fatal `E_AUDIT`.

## 6. Errors

Every error is `{"code", "message", "line", "column"}` (`line`/`column` are `null` for host-level errors).
`scrty run --json` prints it as JSON.

| Code | Meaning | Catchable |
|------|---------|-----------|
| `E_SYNTAX` | lexing or parsing failed | n/a (before run) |
| `E_TYPE` | wrong operand/argument type, non-bool condition | yes |
| `E_NAME` | undefined or redeclared variable, assignment to a built-in | yes |
| `E_INDEX` / `E_KEY` | list/string index out of range / missing map key | yes |
| `E_VALUE` | invalid value (e.g. `int("x")`, empty separator) | yes |
| `E_MATH` | division by zero, integer overflow, non-finite float | yes |
| `E_ARITY` | wrong number of arguments | yes |
| `E_THROWN` | raised by `throw` | yes |
| `E_DEPTH` | call depth or nesting too deep | yes |
| `E_LIMIT` | string, collection, output, or structure-size limit | yes |
| `E_STORAGE` | disk quota exceeded | yes |
| `E_PATH` / `E_NOTFOUND` / `E_IO` / `E_DECODE` | filesystem errors | yes |
| `E_TOOL` / `E_DENIED` | unknown tool or bad arguments / permission not granted | yes |
| `E_MEMORY` | memory budget exceeded | **no** |
| `E_STEPS` | step limit exceeded | **no** |
| `E_TIME` | wall-clock limit exceeded | **no** |
| `E_STOPPED` | the sandbox is being deleted | **no** |
| `E_AUDIT` | audit log is full | **no** |
| `E_INTERNAL` | interpreter bug (no internal detail is exposed) | yes |

Host-only codes: `E_SANDBOX` (lifecycle), `E_CONFIG`, `E_IMPORT`, `E_EXPORT`, `E_HOST`.

## 7. Resource limits

All limits are enforced by the interpreter and stored with the sandbox.

| Limit | Default | CLI flag | Meaning |
|-------|---------|----------|---------|
| `mem_bytes` | 64MB | `--mem` | **Cumulative** allocation budget (see below) |
| `disk_bytes` | 128MB | `--disk` | Virtual filesystem quota (data + path + 64 bytes per entry) |
| `cpu_steps` | 10,000,000 | `--cpu-steps` | Interpreter steps per run (each evaluated node is one step; bulk built-ins charge per item) |
| `timeout_s` | 30 s | `--timeout` | Wall-clock time per run |
| `max_depth` | 200 | (API) | Call depth (max 1000) |
| `max_string` | 1,000,000 | (API) | Characters per string |
| `max_collection` | 100,000 | (API) | Items per list or map |
| `max_output` | 1,000,000 | (API) | Characters printed per run |

**Memory model (assumption):** the budget counts allocations, not live objects. Strings cost `56 + length`, lists
`56 + 8 * items`, maps `64 + 100 * items`, and each call frame costs 256 bytes. Frames are released on return; values
are never credited back (no garbage-collection accounting), which is the simplest safe choice. Numbers and booleans
are free. A run that creates more than the budget aborts with `E_MEMORY`.

Cyclic or very deep values (for example a list that contains itself) make `print`, `str`, and `==` fail with `E_LIMIT`.

Wall-clock time is checked every 256 steps. A host-registered tool that blocks forever cannot be interrupted by the
interpreter (built-in tools never block).

**Optional hard cap (Windows):** `scrty run <name> <script> --hard-mem` also puts the process in a Job Object with a
memory cap of `2 * mem + 256MB`. It is implemented in `scrty/winjob.py` with `ctypes` and used by nothing else.

## 8. Sandbox lifecycle

- A sandbox is one container file, `<home>/<name>.box` (a SQLite database holding the virtual filesystem, audit log,
  and metadata). `<home>` is `--home`, `$SCRTY_HOME`, or `./.scrty`. Names match `[a-z0-9][a-z0-9_-]{0,31}`.
- `run`, `import`, and `export` hold a lock file (`<name>.box.lock`) whose timestamp is refreshed about every 0.2 s.
  A lock older than 5 s is treated as abandoned. A second operation on a busy sandbox fails with `E_SANDBOX`.
- `delete` first writes a stop file (`<name>.box.stop`); the running holder notices it within about 0.2 s, aborts with
  `E_STOPPED`, discards uncommitted changes, closes the database, and releases the lock. If the holder does not
  stop within 5 s, `delete` terminates its process. Then `delete` removes the container with a direct `os.remove`
  (no Recycle Bin, no shell). `--wipe` first overwrites the container with zeros (best effort on SSDs).
  Deletion cost does not depend on how much data the sandbox holds.
- Runs commit their changes when they finish, including runs that fail with a script error or a resource limit.

## 9. Interpreter architecture

`lexer.py` (source to tokens) -> `parser.py` (tokens to AST in `nodes.py`) -> `interpreter.py` (tree walker).
The AST is immutable data and the interpreter's only outside connection is `host.call` (tools), so a bytecode compiler
and VM can replace `interpreter.py` without changing the other modules.
