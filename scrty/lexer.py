"""Lexer: source text -> list of tokens.

Token kinds: "int", "float", "str", "ident", "eof", and for every keyword or
operator the kind is the text itself (for example "let", "+", "==").
"""

import math
import re
from collections import namedtuple

from .errors import ScrtyError

Token = namedtuple("Token", "kind value line col")

KEYWORDS = frozenset(
    "let fn if else while for in return break continue try catch throw "
    "true false null and or not".split()
)
MAX_SOURCE_CHARS = 1_000_000
MAX_INT = 2**63 - 1

_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TWO_CHAR_OPS = ("==", "!=", "<=", ">=")
_ONE_CHAR_OPS = "+-*/%<>=()[]{},:;"
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}


def _err(message, line, col):
    return ScrtyError("E_SYNTAX", message, line, col)


def tokenize(src):
    if len(src) > MAX_SOURCE_CHARS:
        raise _err("source is too large", 1, 1)
    toks = []
    i, n, line, line_start = 0, len(src), 1, 0
    while i < n:
        c = src[i]
        if c == "\n":
            i += 1
            line += 1
            line_start = i
            continue
        if c in " \t\r":
            i += 1
            continue
        if c == "#":
            j = src.find("\n", i)
            i = n if j == -1 else j
            continue
        col = i - line_start + 1

        if "0" <= c <= "9":
            m = _NUMBER.match(src, i)
            text = m.group()
            if _IDENT.match(src, m.end()):
                raise _err("invalid number: letters directly after digits", line, col)
            if "." in text:
                value = float(text)
                if not math.isfinite(value):
                    raise _err("number literal is too large", line, col)
                toks.append(Token("float", value, line, col))
            else:
                if len(text.lstrip("0") or "0") > 19 or int(text) > MAX_INT:
                    raise _err("integer literal is too large (64-bit signed)", line, col)
                toks.append(Token("int", int(text), line, col))
            i = m.end()
            continue

        if c == "_" or "a" <= c <= "z" or "A" <= c <= "Z":
            m = _IDENT.match(src, i)
            word = m.group()
            if word in KEYWORDS:
                toks.append(Token(word, word, line, col))
            else:
                toks.append(Token("ident", word, line, col))
            i = m.end()
            continue

        if c == '"':
            j, buf = i + 1, []
            while True:
                if j >= n or src[j] == "\n":
                    raise _err("unterminated string literal", line, col)
                ch = src[j]
                if ch == '"':
                    break
                if ch == "\\":
                    nxt = src[j + 1 : j + 2]
                    if nxt not in _ESCAPES:
                        raise _err("invalid escape sequence in string", line, j - line_start + 1)
                    buf.append(_ESCAPES[nxt])
                    j += 2
                else:
                    buf.append(ch)
                    j += 1
            toks.append(Token("str", "".join(buf), line, col))
            i = j + 1
            continue

        two = src[i : i + 2]
        if two in _TWO_CHAR_OPS:
            toks.append(Token(two, two, line, col))
            i += 2
            continue
        if c in _ONE_CHAR_OPS:
            toks.append(Token(c, c, line, col))
            i += 1
            continue
        raise _err(f"unexpected character {c!r}", line, col)

    toks.append(Token("eof", None, line, i - line_start + 1))
    return toks
