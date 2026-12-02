"""Recursive-descent parser: tokens -> AST. The grammar is in SPEC.md."""

from . import nodes as N
from .errors import ScrtyError

MAX_NESTING = 40
CMP_OPS = ("==", "!=", "<", "<=", ">", ">=")


def _describe(tok):
    if tok.kind == "eof":
        return "end of input"
    if tok.kind == "ident":
        return f"identifier '{tok.value}'"
    if tok.kind in ("int", "float"):
        return f"number {tok.value}"
    if tok.kind == "str":
        return "a string literal"
    return f"'{tok.kind}'"


class Parser:
    def __init__(self, tokens):
        self.toks = tokens
        self.pos = 0
        self.nest = 0
        self.loops = 0
        self.fns = 0

    # ---- helpers ----------------------------------------------------------
    @property
    def tok(self):
        return self.toks[self.pos]

    def error(self, message, tok=None):
        tok = tok or self.tok
        raise ScrtyError("E_SYNTAX", message, tok.line, tok.col)

    def advance(self):
        t = self.toks[self.pos]
        if t.kind != "eof":
            self.pos += 1
        return t

    def match(self, kind):
        if self.tok.kind == kind:
            return self.advance()
        return None

    def expect(self, kind, what=None):
        if self.tok.kind != kind:
            self.error(f"expected {what or repr(kind)} but found {_describe(self.tok)}")
        return self.advance()

    def enter(self):
        self.nest += 1
        if self.nest > MAX_NESTING:
            self.error("nesting is too deep")

    def leave(self):
        self.nest -= 1

    # ---- statements -------------------------------------------------------
    def program(self):
        stmts = []
        while self.tok.kind != "eof":
            stmts.append(self.statement())
        return N.Program(1, 1, tuple(stmts))

    def block(self):
        self.expect("{")
        self.enter()
        stmts = []
        while self.tok.kind != "}":
            if self.tok.kind == "eof":
                self.error("expected '}' but found end of input")
            stmts.append(self.statement())
        self.advance()
        self.leave()
        return tuple(stmts)

    def statement(self):
        t = self.tok
        k = t.kind
        if k == "let":
            self.advance()
            name = self.expect("ident", "a variable name")
            self.expect("=")
            value = self.expression()
            self.expect(";")
            return N.Let(t.line, t.col, name.value, value)
        if k == "fn":
            return self.fn_decl()
        if k == "if":
            return self.if_stmt()
        if k == "while":
            self.advance()
            cond = self.expression()
            self.loops += 1
            body = self.block()
            self.loops -= 1
            return N.While(t.line, t.col, cond, body)
        if k == "for":
            self.advance()
            var = self.expect("ident", "a loop variable name")
            self.expect("in")
            iterable = self.expression()
            self.loops += 1
            body = self.block()
            self.loops -= 1
            return N.For(t.line, t.col, var.value, iterable, body)
        if k == "try":
            self.advance()
            body = self.block()
            self.expect("catch")
            var = self.expect("ident", "a name for the caught error")
            handler = self.block()
            return N.Try(t.line, t.col, body, var.value, handler)
        if k == "return":
            if self.fns == 0:
                self.error("'return' is only allowed inside a function")
            self.advance()
            value = None if self.tok.kind == ";" else self.expression()
            self.expect(";")
            return N.Return(t.line, t.col, value)
        if k in ("break", "continue"):
            if self.loops == 0:
                self.error(f"'{k}' is only allowed inside a loop")
            self.advance()
            self.expect(";")
            return (N.Break if k == "break" else N.Continue)(t.line, t.col)
        if k == "throw":
            self.advance()
            value = self.expression()
            self.expect(";")
            return N.Throw(t.line, t.col, value)
        return self.simple_statement()

    def simple_statement(self):
        t = self.tok
        e = self.expression()
        if self.match("="):
            if type(e) not in (N.Name, N.Index):
                self.error("invalid assignment target", t)
            value = self.expression()
            self.expect(";")
            return N.Assign(e.line, e.col, e, value)
        self.expect(";")
        return N.ExprStmt(e.line, e.col, e)

    def fn_decl(self):
        t = self.advance()
        name = self.expect("ident", "a function name")
        self.expect("(")
        params = []
        if self.tok.kind != ")":
            while True:
                p = self.expect("ident", "a parameter name")
                if p.value in params:
                    self.error(f"duplicate parameter '{p.value}'", p)
                params.append(p.value)
                if not self.match(","):
                    break
        self.expect(")")
        saved_loops, self.loops = self.loops, 0
        self.fns += 1
        body = self.block()
        self.fns -= 1
        self.loops = saved_loops
        return N.FnDecl(t.line, t.col, name.value, tuple(params), body)

    def if_stmt(self):
        t = self.advance()
        self.enter()
        cond = self.expression()
        then = self.block()
        orelse = None
        if self.match("else"):
            if self.tok.kind == "if":
                orelse = (self.if_stmt(),)
            else:
                orelse = self.block()
        self.leave()
        return N.If(t.line, t.col, cond, then, orelse)

    # ---- expressions ------------------------------------------------------
    def expression(self):
        self.enter()
        e = self.or_expr()
        self.leave()
        return e

    def or_expr(self):
        left = self.and_expr()
        while self.tok.kind == "or":
            t = self.advance()
            left = N.Logical(t.line, t.col, "or", left, self.and_expr())
        return left

    def and_expr(self):
        left = self.not_expr()
        while self.tok.kind == "and":
            t = self.advance()
            left = N.Logical(t.line, t.col, "and", left, self.not_expr())
        return left

    def not_expr(self):
        if self.tok.kind == "not":
            t = self.advance()
            self.enter()
            operand = self.not_expr()
            self.leave()
            return N.Unary(t.line, t.col, "not", operand)
        return self.comparison()

    def comparison(self):
        left = self.additive()
        if self.tok.kind in CMP_OPS:
            t = self.advance()
            right = self.additive()
            if self.tok.kind in CMP_OPS:
                self.error("comparison operators cannot be chained; combine them with 'and'")
            return N.Binary(t.line, t.col, t.kind, left, right)
        return left

    def additive(self):
        left = self.term()
        while self.tok.kind in ("+", "-"):
            t = self.advance()
            left = N.Binary(t.line, t.col, t.kind, left, self.term())
        return left

    def term(self):
        left = self.unary()
        while self.tok.kind in ("*", "/", "%"):
            t = self.advance()
            left = N.Binary(t.line, t.col, t.kind, left, self.unary())
        return left

    def unary(self):
        if self.tok.kind == "-":
            t = self.advance()
            self.enter()
            operand = self.unary()
            self.leave()
            return N.Unary(t.line, t.col, "-", operand)
        return self.postfix()

    def postfix(self):
        e = self.primary()
        while True:
            t = self.tok
            if t.kind == "(":
                self.advance()
                args = []
                if self.tok.kind != ")":
                    while True:
                        args.append(self.expression())
                        if not self.match(","):
                            break
                self.expect(")")
                e = N.Call(e.line, e.col, e, tuple(args))
            elif t.kind == "[":
                self.advance()
                index = self.expression()
                self.expect("]")
                e = N.Index(t.line, t.col, e, index)
            else:
                return e

    def primary(self):
        t = self.tok
        k = t.kind
        if k in ("int", "float", "str"):
            self.advance()
            return N.Literal(t.line, t.col, t.value)
        if k in ("true", "false", "null"):
            self.advance()
            return N.Literal(t.line, t.col, {"true": True, "false": False, "null": None}[k])
        if k == "ident":
            self.advance()
            return N.Name(t.line, t.col, t.value)
        if k == "(":
            self.advance()
            e = self.expression()
            self.expect(")")
            return e
        if k == "[":
            self.advance()
            items = []
            if self.tok.kind != "]":
                while True:
                    items.append(self.expression())
                    if not self.match(","):
                        break
            self.expect("]")
            return N.ListLit(t.line, t.col, tuple(items))
        if k == "{":
            self.advance()
            pairs = []
            if self.tok.kind != "}":
                while True:
                    key = self.expression()
                    self.expect(":")
                    pairs.append((key, self.expression()))
                    if not self.match(","):
                        break
            self.expect("}")
            return N.MapLit(t.line, t.col, tuple(pairs))
        self.error(f"unexpected {_describe(t)}")


def parse(tokens):
    return Parser(tokens).program()
