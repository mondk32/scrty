"""Pure built-in functions. None of them touch the host.

Every builtin has the signature fn(interp, args) and is registered with
@builtin(name, min_args, max_args).
"""

import math
import re

from .errors import ScrtyError
from .values import check_int, type_name

BUILTINS = {}

_INT_RE = re.compile(r"-?[0-9]{1,19}")
_FLOAT_RE = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")


def builtin(name, min_args, max_args):
    def register(fn):
        BUILTINS[name] = (min_args, max_args, fn)
        return fn

    return register


def _need(fname, value, *names):
    t = type_name(value)
    if t not in names:
        raise ScrtyError("E_TYPE", f"{fname}() expects {' or '.join(names)}, got {t}")


@builtin("print", 0, None)
def b_print(it, a):
    it.write(" ".join(it.display(x) for x in a) + "\n")


@builtin("len", 1, 1)
def b_len(it, a):
    _need("len", a[0], "string", "list", "map")
    return len(a[0])


@builtin("str", 1, 1)
def b_str(it, a):
    if type(a[0]) is str:
        return a[0]
    return it.new_str(it.display(a[0]))


@builtin("int", 1, 1)
def b_int(it, a):
    v, t = a[0], type_name(a[0])
    if t == "int":
        return v
    if t == "float":
        if abs(v) >= 9.2e18:
            raise ScrtyError("E_MATH", "float is outside the 64-bit integer range")
        return check_int(int(v))
    if t == "string":
        if not _INT_RE.fullmatch(v):
            raise ScrtyError("E_VALUE", "string is not a valid integer")
        return check_int(int(v))
    raise ScrtyError("E_TYPE", f"int() expects int, float or string, got {t}")


@builtin("float", 1, 1)
def b_float(it, a):
    v, t = a[0], type_name(a[0])
    if t == "float":
        return v
    if t == "int":
        return float(v)
    if t == "string":
        if not _FLOAT_RE.fullmatch(v):
            raise ScrtyError("E_VALUE", "string is not a valid float")
        f = float(v)
        if not math.isfinite(f):
            raise ScrtyError("E_VALUE", "float is too large")
        return f
    raise ScrtyError("E_TYPE", f"float() expects int, float or string, got {t}")


@builtin("type", 1, 1)
def b_type(it, a):
    return type_name(a[0])


@builtin("range", 1, 2)
def b_range(it, a):
    for v in a:
        _need("range", v, "int")
    start, end = (0, a[0]) if len(a) == 1 else (a[0], a[1])
    n = max(0, end - start)
    if n > it.limits.max_collection:
        raise ScrtyError("E_LIMIT", f"range is larger than the collection limit ({it.limits.max_collection})")
    it.meter.step(n)
    return it.new_list(list(range(start, end)))


@builtin("push", 2, 2)
def b_push(it, a):
    _need("push", a[0], "list")
    it.grow(a[0], 1)
    a[0].append(a[1])


@builtin("pop", 1, 1)
def b_pop(it, a):
    _need("pop", a[0], "list")
    if not a[0]:
        raise ScrtyError("E_INDEX", "pop from an empty list")
    return a[0].pop()


@builtin("keys", 1, 1)
def b_keys(it, a):
    _need("keys", a[0], "map")
    return it.new_list(list(a[0].keys()))


@builtin("values", 1, 1)
def b_values(it, a):
    _need("values", a[0], "map")
    return it.new_list(list(a[0].values()))


@builtin("contains", 2, 2)
def b_contains(it, a):
    x, item = a
    t = type_name(x)
    if t == "string":
        _need("contains", item, "string")
        it.meter.step(len(x) // 64 + 1)
        return item in x
    if t == "list":
        it.meter.step(len(x))
        return any(it.equal(item, y, 0) for y in x)
    if t == "map":
        _need("contains", item, "string")
        return item in x
    raise ScrtyError("E_TYPE", f"contains() expects string, list or map, got {t}")


@builtin("remove", 2, 2)
def b_remove(it, a):
    _need("remove", a[0], "map")
    _need("remove", a[1], "string")
    if a[1] not in a[0]:
        raise ScrtyError("E_KEY", "key not found")
    del a[0][a[1]]


@builtin("slice", 3, 3)
def b_slice(it, a):
    x, start, end = a
    _need("slice", x, "string", "list")
    _need("slice", start, "int")
    _need("slice", end, "int")
    if not 0 <= start <= end <= len(x):
        raise ScrtyError("E_INDEX", f"slice bounds {start}..{end} are invalid for length {len(x)}")
    if type(x) is str:
        return it.new_str(x[start:end])
    it.meter.step(end - start)
    return it.new_list(x[start:end])


@builtin("split", 2, 2)
def b_split(it, a):
    _need("split", a[0], "string")
    _need("split", a[1], "string")
    if a[1] == "":
        raise ScrtyError("E_VALUE", "split() separator must not be empty")
    parts = a[0].split(a[1])
    it.meter.step(len(parts))
    if len(parts) > it.limits.max_collection:
        raise ScrtyError("E_LIMIT", "split() result exceeds the collection limit")
    it.charge_strings(parts)
    return it.new_list(parts)


@builtin("join", 2, 2)
def b_join(it, a):
    _need("join", a[0], "list")
    _need("join", a[1], "string")
    for x in a[0]:
        if type(x) is not str:
            raise ScrtyError("E_TYPE", f"join() expects a list of strings, found {type_name(x)}")
    total = sum(len(x) for x in a[0]) + len(a[1]) * max(len(a[0]) - 1, 0)
    if total > it.limits.max_string:
        raise ScrtyError("E_LIMIT", "join() result exceeds the string limit")
    it.meter.step(len(a[0]))
    return it.new_str(a[1].join(a[0]))


@builtin("trim", 1, 1)
def b_trim(it, a):
    _need("trim", a[0], "string")
    return it.new_str(a[0].strip(" \t\r\n"))


@builtin("sort", 1, 1)
def b_sort(it, a):
    _need("sort", a[0], "list")
    kinds = {type_name(x) for x in a[0]}
    if len(kinds) > 1 or (kinds and not kinds <= {"int", "float", "string"}):
        raise ScrtyError("E_TYPE", "sort() needs a list of only ints, only floats, or only strings")
    it.meter.step(len(a[0]) * 4)
    return it.new_list(sorted(a[0]))


@builtin("tool", 2, 2)
def b_tool(it, a):
    _need("tool", a[0], "string")
    _need("tool", a[1], "map")
    it.meter.step(10)
    return it.import_value(it.host.call(a[0], a[1]), 0)
