"""Runtime value model.

scrty values are plain Python None/bool/int/float/str/list/dict plus the two
opaque classes below. Scripts can never obtain a reference to anything else.
"""

from .errors import ScrtyError

MAX_INT = 2**63 - 1
MIN_INT = -(2**63)


class Function:
    """A user-defined function (closure)."""

    __slots__ = ("name", "params", "body", "env")

    def __init__(self, name, params, body, env):
        self.name = name
        self.params = params
        self.body = body
        self.env = env


class Builtin:
    """A pure built-in function implemented by the interpreter."""

    __slots__ = ("name", "fn", "min_args", "max_args")

    def __init__(self, name, fn, min_args, max_args):
        self.name = name
        self.fn = fn
        self.min_args = min_args
        self.max_args = max_args


_TYPE_NAMES = {
    type(None): "null",
    bool: "bool",
    int: "int",
    float: "float",
    str: "string",
    list: "list",
    dict: "map",
    Function: "function",
    Builtin: "function",
}


def type_name(v):
    return _TYPE_NAMES[type(v)]


def check_int(v):
    if v > MAX_INT or v < MIN_INT:
        raise ScrtyError("E_MATH", "integer overflow (64-bit signed range)")
    return v
