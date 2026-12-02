"""AST node definitions. Pure immutable data; no behavior lives here.

A future bytecode compiler can consume these nodes without touching the parser.
"""

from dataclasses import dataclass

_node = dataclass(frozen=True, slots=True, eq=False)


@_node
class Node:
    line: int
    col: int


# ---- expressions ----------------------------------------------------------
@_node
class Literal(Node):
    value: object


@_node
class Name(Node):
    name: str


@_node
class ListLit(Node):
    items: tuple


@_node
class MapLit(Node):
    pairs: tuple  # tuple of (key_expr, value_expr)


@_node
class Unary(Node):
    op: str  # "-" or "not"
    operand: Node


@_node
class Binary(Node):
    op: str
    left: Node
    right: Node


@_node
class Logical(Node):
    op: str  # "and" or "or"
    left: Node
    right: Node


@_node
class Call(Node):
    callee: Node
    args: tuple


@_node
class Index(Node):
    obj: Node
    index: Node


# ---- statements -----------------------------------------------------------
@_node
class Let(Node):
    name: str
    value: Node


@_node
class Assign(Node):
    target: Node  # Name or Index
    value: Node


@_node
class ExprStmt(Node):
    expr: Node


@_node
class If(Node):
    cond: Node
    then: tuple
    orelse: object  # tuple of statements or None


@_node
class While(Node):
    cond: Node
    body: tuple


@_node
class For(Node):
    var: str
    iterable: Node
    body: tuple


@_node
class FnDecl(Node):
    name: str
    params: tuple
    body: tuple


@_node
class Return(Node):
    value: object  # expression or None


@_node
class Break(Node):
    pass


@_node
class Continue(Node):
    pass


@_node
class Try(Node):
    body: tuple
    var: str
    handler: tuple


@_node
class Throw(Node):
    value: Node


@_node
class Program(Node):
    body: tuple
