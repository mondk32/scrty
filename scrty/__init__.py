"""A tiny, deny-by-default scripting language for AI agents running untrusted tasks."""

from .brand import NAME, VERSION
from .errors import ScrtyError
from .limits import Limits
from .sandbox import Sandbox
from .tools import Tool

__all__ = ["NAME", "VERSION", "ScrtyError", "Limits", "Sandbox", "Tool"]
