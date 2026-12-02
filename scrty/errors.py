"""Structured errors shared by every layer (lexer, parser, interpreter, host)."""

# Resource-limit and shutdown errors can never be caught by a script's try/catch.
FATAL_CODES = frozenset({"E_STEPS", "E_TIME", "E_MEMORY", "E_STOPPED", "E_AUDIT"})


class ScrtyError(Exception):
    """An error with a stable code, a message, and an optional source position."""

    def __init__(self, code, message, line=None, column=None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.line = line
        self.column = column

    @property
    def fatal(self):
        return self.code in FATAL_CODES

    def at(self, line, column):
        """Attach a position once; the innermost position wins."""
        if self.line is None:
            self.line = line
            self.column = column
        return self

    def to_dict(self):
        return {
            "code": self.code,
            "message": self.message,
            "line": self.line,
            "column": self.column,
        }

    def format(self):
        return format_error(self.to_dict())


def format_error(d):
    """Human-readable one-line form of an error dict."""
    where = ""
    if d.get("line") is not None:
        where = f" at line {d['line']}, column {d['column']}"
    return f"error[{d['code']}]{where}: {d['message']}"
