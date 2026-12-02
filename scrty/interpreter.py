"""Tree-walking interpreter.

This is the only module that executes scrty programs. It consumes the pure-data
AST from nodes.py and reaches the outside world only through `host.call`
(registered tools), so a bytecode VM can replace it later without touching the
lexer, parser, or tools.
"""

import json
import math
import operator
import sys
import time

from . import nodes as N
from .errors import ScrtyError
from .lexer import tokenize
from .limits import LIST_ITEM, LIST_OVERHEAD, MAP_ITEM, MAP_OVERHEAD, STR_OVERHEAD
from .parser import parse
from .stdlib import BUILTINS
from .values import Builtin, Function, check_int, type_name

MAX_STRUCT_DEPTH = 100
_MISSING = object()
_CMP = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}
_ARITH = {"+": operator.add, "-": operator.sub, "*": operator.mul}


class ReturnSignal(Exception):
    def __init__(self, value):
        self.value = value


class BreakSignal(Exception):
    pass


class ContinueSignal(Exception):
    pass


class Env:
    __slots__ = ("vars", "parent")

    def __init__(self, parent):
        self.vars = {}
        self.parent = parent


def _short(s):
    return repr(s if len(s) <= 40 else s[:37] + "...")


class Interpreter:
    def __init__(self, meter, host):
        self.meter = meter
        self.limits = meter.limits
        self.host = host
        self._out = []
        self._out_size = 0
        self.root = Env(None)  # builtins live here; scripts cannot assign into it
        for name, (lo, hi, fn) in BUILTINS.items():
            self.root.vars[name] = Builtin(name, fn, lo, hi)
        self.globals = Env(self.root)
        self._ex = {
            N.Literal: self._literal, N.Name: self._name, N.ListLit: self._list,
            N.MapLit: self._map, N.Unary: self._unary, N.Binary: self._binary,
            N.Logical: self._logical, N.Call: self._call, N.Index: self._index,
        }
        self._sx = {
            N.Let: self._let, N.Assign: self._assign, N.ExprStmt: self._expr_stmt,
            N.If: self._if, N.While: self._while, N.For: self._for,
            N.FnDecl: self._fn_decl, N.Return: self._return, N.Break: self._break,
            N.Continue: self._continue, N.Try: self._try, N.Throw: self._throw,
        }

    # ---- public -----------------------------------------------------------
    def run(self, program):
        for stmt in program.body:
            self.exec(stmt, self.globals)

    def output(self):
        return "".join(self._out)

    # ---- resource-aware helpers (also used by stdlib) -----------------------
    def write(self, text):
        self._out_size += len(text)
        if self._out_size > self.limits.max_output:
            raise ScrtyError("E_LIMIT", f"output limit exceeded ({self.limits.max_output} characters)")
        self._out.append(text)

    def new_str(self, s):
        if len(s) > self.limits.max_string:
            raise ScrtyError("E_LIMIT", f"string limit exceeded ({self.limits.max_string} characters)")
        self.meter.alloc(STR_OVERHEAD + len(s))
        return s

    def charge_strings(self, parts):
        for p in parts:
            if len(p) > self.limits.max_string:
                raise ScrtyError("E_LIMIT", "string limit exceeded")
        self.meter.alloc(sum(STR_OVERHEAD + len(p) for p in parts))

    def new_list(self, items):
        if len(items) > self.limits.max_collection:
            raise ScrtyError("E_LIMIT", f"collection limit exceeded ({self.limits.max_collection} items)")
        self.meter.alloc(LIST_OVERHEAD + LIST_ITEM * len(items))
        return items

    def new_map(self, d):
        if len(d) > self.limits.max_collection:
            raise ScrtyError("E_LIMIT", f"collection limit exceeded ({self.limits.max_collection} items)")
        self.meter.alloc(MAP_OVERHEAD + MAP_ITEM * len(d))
        return d

    def grow(self, coll, n):
        if len(coll) + n > self.limits.max_collection:
            raise ScrtyError("E_LIMIT", f"collection limit exceeded ({self.limits.max_collection} items)")
        self.meter.alloc((LIST_ITEM if type(coll) is list else MAP_ITEM) * n)

    def import_value(self, v, depth):
        """Convert a host (tool) result into a scrty value, rejecting anything else."""
        t = type(v)
        if v is None or t is bool:
            return v
        if t is int:
            return check_int(v)
        if t is float:
            if not math.isfinite(v):
                raise ScrtyError("E_TOOL", "tool returned a non-finite float")
            return v
        if t is str:
            return self.new_str(v)
        if depth >= 32:
            raise ScrtyError("E_TOOL", "tool result is nested too deeply")
        if t is list:
            return self.new_list([self.import_value(x, depth + 1) for x in v])
        if t is dict:
            out = {}
            for k, x in v.items():
                if type(k) is not str:
                    raise ScrtyError("E_TOOL", "tool returned a map with a non-string key")
                out[k] = self.import_value(x, depth + 1)
            return self.new_map(out)
        raise ScrtyError("E_TOOL", f"tool returned an unsupported value of type {t.__name__}")

    def display(self, v):
        """Text form of any value (what print() and str() produce)."""
        if type(v) is str:
            return v
        parts, total, limit = [], [0], self.limits.max_string

        def emit(s):
            total[0] += len(s)
            if total[0] > limit:
                raise ScrtyError("E_LIMIT", "value is too large to convert to a string")
            self.meter.step()
            parts.append(s)

        self._fmt(v, emit, 0)
        return "".join(parts)

    def _fmt(self, v, emit, depth):
        if depth > MAX_STRUCT_DEPTH:
            raise ScrtyError("E_LIMIT", "value is nested too deeply (or contains a cycle)")
        t = type(v)
        if t is str:
            emit(json.dumps(v, ensure_ascii=False))
        elif t is bool:
            emit("true" if v else "false")
        elif v is None:
            emit("null")
        elif t is int:
            emit(str(v))
        elif t is float:
            emit(repr(v))
        elif t is list:
            emit("[")
            for i, x in enumerate(v):
                if i:
                    emit(", ")
                self._fmt(x, emit, depth + 1)
            emit("]")
        elif t is dict:
            emit("{")
            for i, (k, x) in enumerate(v.items()):
                if i:
                    emit(", ")
                emit(json.dumps(k, ensure_ascii=False))
                emit(": ")
                self._fmt(x, emit, depth + 1)
            emit("}")
        elif t is Function:
            emit(f"<fn {v.name}>")
        else:
            emit(f"<builtin {v.name}>")

    def equal(self, a, b, depth):
        if a is b:
            return True
        ta = type_name(a)
        if ta != type_name(b):
            return False
        if ta == "list" or ta == "map":
            if depth > MAX_STRUCT_DEPTH:
                raise ScrtyError("E_LIMIT", "value is nested too deeply (or contains a cycle)")
            if len(a) != len(b):
                return False
            self.meter.step(len(a))
            if ta == "list":
                return all(self.equal(x, y, depth + 1) for x, y in zip(a, b))
            for k, x in a.items():
                if k not in b or not self.equal(x, b[k], depth + 1):
                    return False
            return True
        if ta == "function":
            return False
        return a == b

    # ---- dispatch ---------------------------------------------------------
    def ev(self, node, env):
        self.meter.step()
        try:
            return self._ex[type(node)](node, env)
        except ScrtyError as e:
            e.at(node.line, node.col)
            raise

    def exec(self, node, env):
        self.meter.step()
        try:
            self._sx[type(node)](node, env)
        except ScrtyError as e:
            e.at(node.line, node.col)
            raise

    def block(self, stmts, env):
        for s in stmts:
            self.exec(s, env)

    def cond(self, node, env, what):
        v = self.ev(node, env)
        if type(v) is not bool:
            raise ScrtyError("E_TYPE", f"{what} condition must be bool, got {type_name(v)}")
        return v

    # ---- statements -------------------------------------------------------
    def _let(self, node, env):
        value = self.ev(node.value, env)
        if node.name in env.vars:
            raise ScrtyError("E_NAME", f"'{node.name}' is already declared in this scope")
        env.vars[node.name] = value

    def _assign(self, node, env):
        target = node.target
        if type(target) is N.Name:
            value = self.ev(node.value, env)
            scope = env
            while scope is not None and target.name not in scope.vars:
                scope = scope.parent
            if scope is None:
                raise ScrtyError("E_NAME", f"undefined variable '{target.name}'")
            if scope is self.root:
                raise ScrtyError("E_NAME", f"cannot assign to builtin '{target.name}'")
            scope.vars[target.name] = value
        else:
            obj = self.ev(target.obj, env)
            idx = self.ev(target.index, env)
            value = self.ev(node.value, env)
            self.set_index(obj, idx, value)

    def _expr_stmt(self, node, env):
        self.ev(node.expr, env)

    def _if(self, node, env):
        if self.cond(node.cond, env, "if"):
            self.block(node.then, Env(env))
        elif node.orelse is not None:
            self.block(node.orelse, Env(env))

    def _while(self, node, env):
        while self.cond(node.cond, env, "while"):
            try:
                self.block(node.body, Env(env))
            except BreakSignal:
                break
            except ContinueSignal:
                continue

    def _for(self, node, env):
        seq = self.ev(node.iterable, env)
        t = type_name(seq)
        if t not in ("list", "map"):
            raise ScrtyError("E_TYPE", f"for loops iterate over a list or a map's keys, got {t}")
        items = list(seq)
        self.meter.step(len(items))
        for item in items:
            scope = Env(env)
            scope.vars[node.var] = item
            try:
                self.block(node.body, scope)
            except BreakSignal:
                break
            except ContinueSignal:
                continue

    def _fn_decl(self, node, env):
        if node.name in env.vars:
            raise ScrtyError("E_NAME", f"'{node.name}' is already declared in this scope")
        env.vars[node.name] = Function(node.name, node.params, node.body, env)

    def _return(self, node, env):
        raise ReturnSignal(None if node.value is None else self.ev(node.value, env))

    def _break(self, node, env):
        raise BreakSignal()

    def _continue(self, node, env):
        raise ContinueSignal()

    def _try(self, node, env):
        try:
            self.block(node.body, Env(env))
        except ScrtyError as err:
            if err.fatal:
                raise
            scope = Env(env)
            scope.vars[node.var] = self.new_map(err.to_dict())
            self.block(node.handler, scope)

    def _throw(self, node, env):
        v = self.ev(node.value, env)
        if type(v) is not str:
            raise ScrtyError("E_TYPE", f"throw needs a string message, got {type_name(v)}")
        raise ScrtyError("E_THROWN", v)

    # ---- expressions ------------------------------------------------------
    def _literal(self, node, env):
        return node.value

    def _name(self, node, env):
        scope = env
        while scope is not None:
            v = scope.vars.get(node.name, _MISSING)
            if v is not _MISSING:
                return v
            scope = scope.parent
        raise ScrtyError("E_NAME", f"undefined variable '{node.name}'")

    def _list(self, node, env):
        return self.new_list([self.ev(x, env) for x in node.items])

    def _map(self, node, env):
        d = {}
        for k, v in node.pairs:
            key = self.ev(k, env)
            if type(key) is not str:
                raise ScrtyError("E_TYPE", f"map keys must be strings, got {type_name(key)}")
            d[key] = self.ev(v, env)
        return self.new_map(d)

    def _unary(self, node, env):
        v = self.ev(node.operand, env)
        if node.op == "not":
            if type(v) is not bool:
                raise ScrtyError("E_TYPE", f"'not' needs a bool, got {type_name(v)}")
            return not v
        t = type_name(v)
        if t == "int":
            return check_int(-v)
        if t == "float":
            return -v
        raise ScrtyError("E_TYPE", f"unary '-' needs int or float, got {t}")

    def _logical(self, node, env):
        left = self.ev(node.left, env)
        if type(left) is not bool:
            raise ScrtyError("E_TYPE", f"'{node.op}' needs bool operands, got {type_name(left)}")
        if node.op == "and" and not left:
            return False
        if node.op == "or" and left:
            return True
        right = self.ev(node.right, env)
        if type(right) is not bool:
            raise ScrtyError("E_TYPE", f"'{node.op}' needs bool operands, got {type_name(right)}")
        return right

    def _binary(self, node, env):
        a = self.ev(node.left, env)
        b = self.ev(node.right, env)
        return self.binop(node.op, a, b)

    def _index(self, node, env):
        return self.get_index(self.ev(node.obj, env), self.ev(node.index, env))

    def _call(self, node, env):
        callee = self.ev(node.callee, env)
        args = [self.ev(a, env) for a in node.args]
        return self.call(callee, args)

    # ---- operations -------------------------------------------------------
    def binop(self, op, a, b):
        if op == "==":
            return self.equal(a, b, 0)
        if op == "!=":
            return not self.equal(a, b, 0)
        ta, tb = type_name(a), type_name(b)
        if ta != tb:
            raise ScrtyError("E_TYPE", f"cannot apply '{op}' to {ta} and {tb} (no implicit conversion)")
        if ta == "int":
            if op in _CMP:
                return _CMP[op](a, b)
            if op in _ARITH:
                return check_int(_ARITH[op](a, b))
            if b == 0:
                raise ScrtyError("E_MATH", "division by zero")
            return check_int(a // b if op == "/" else a % b)
        if ta == "float":
            if op in _CMP:
                return _CMP[op](a, b)
            if op in ("/", "%") and b == 0.0:
                raise ScrtyError("E_MATH", "division by zero")
            try:
                r = _ARITH[op](a, b) if op in _ARITH else (a / b if op == "/" else a % b)
            except OverflowError:
                raise ScrtyError("E_MATH", "float overflow") from None
            if not math.isfinite(r):
                raise ScrtyError("E_MATH", "float result is not finite")
            return r
        if ta == "string":
            if op == "+":
                return self.new_str(a + b)
            if op in _CMP:
                return _CMP[op](a, b)
        if ta == "list" and op == "+":
            return self.new_list(a + b)
        raise ScrtyError("E_TYPE", f"operator '{op}' is not supported for {ta}")

    def get_index(self, obj, idx):
        t = type_name(obj)
        if t == "list" or t == "string":
            if type_name(idx) != "int":
                raise ScrtyError("E_TYPE", f"{t} index must be int, got {type_name(idx)}")
            if not 0 <= idx < len(obj):
                raise ScrtyError("E_INDEX", f"index {idx} is out of range for length {len(obj)}")
            return obj[idx] if t == "list" else self.new_str(obj[idx])
        if t == "map":
            if type(idx) is not str:
                raise ScrtyError("E_TYPE", f"map key must be a string, got {type_name(idx)}")
            if idx not in obj:
                raise ScrtyError("E_KEY", f"key not found: {_short(idx)}")
            return obj[idx]
        raise ScrtyError("E_TYPE", f"cannot index a value of type {t}")

    def set_index(self, obj, idx, value):
        t = type_name(obj)
        if t == "list":
            if type_name(idx) != "int":
                raise ScrtyError("E_TYPE", f"list index must be int, got {type_name(idx)}")
            if not 0 <= idx < len(obj):
                raise ScrtyError("E_INDEX", f"index {idx} is out of range for length {len(obj)}")
            obj[idx] = value
        elif t == "map":
            if type(idx) is not str:
                raise ScrtyError("E_TYPE", f"map key must be a string, got {type_name(idx)}")
            if idx not in obj:
                self.grow(obj, 1)
            obj[idx] = value
        else:
            raise ScrtyError("E_TYPE", f"cannot assign into a value of type {t}")

    def call(self, callee, args):
        if type(callee) is Function:
            if len(args) != len(callee.params):
                raise ScrtyError(
                    "E_ARITY", f"{callee.name}() takes {len(callee.params)} argument(s), got {len(args)}"
                )
            self.meter.enter_frame()
            try:
                scope = Env(callee.env)
                for p, v in zip(callee.params, args):
                    scope.vars[p] = v
                try:
                    self.block(callee.body, scope)
                except ReturnSignal as r:
                    return r.value
                return None
            finally:
                self.meter.leave_frame()
        if type(callee) is Builtin:
            n = len(args)
            if n < callee.min_args or (callee.max_args is not None and n > callee.max_args):
                raise ScrtyError("E_ARITY", f"{callee.name}() called with {n} argument(s)")
            self.meter.step()
            return callee.fn(self, args)
        raise ScrtyError("E_TYPE", f"a value of type {type_name(callee)} is not callable")


def execute(source, meter, host):
    """Lex, parse and run `source`. Never raises for script errors; returns a result dict."""
    interp = Interpreter(meter, host)
    old_limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(old_limit, 2000 + 30 * meter.limits.max_depth))
    error = None
    try:
        interp.run(parse(tokenize(source)))
    except ScrtyError as e:
        error = e.to_dict()
    except RecursionError:
        error = ScrtyError("E_DEPTH", "expression or call nesting is too deep").to_dict()
    except MemoryError:
        error = ScrtyError("E_MEMORY", "the host ran out of memory").to_dict()
    except Exception as e:  # a bug in the interpreter must not leak internals
        error = ScrtyError("E_INTERNAL", f"internal interpreter error ({type(e).__name__})").to_dict()
    finally:
        sys.setrecursionlimit(old_limit)
    return {
        "ok": error is None,
        "output": interp.output(),
        "error": error,
        "steps": meter.steps,
        "peak_mem_bytes": meter.peak_mem,
        "elapsed_ms": int((time.monotonic() - meter.started) * 1000),
    }
