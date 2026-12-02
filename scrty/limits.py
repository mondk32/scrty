"""Resource limits and the Meter that enforces them during a run."""

import re
import time
from dataclasses import asdict, dataclass, fields

from .errors import ScrtyError

KB = 1024
MB = KB * KB
GB = MB * KB

# Allocation cost model (bytes). Roughly mirrors CPython object sizes.
STR_OVERHEAD = 56
LIST_OVERHEAD = 56
LIST_ITEM = 8
MAP_OVERHEAD = 64
MAP_ITEM = 100
FRAME_COST = 256

MAX_DEPTH_CEILING = 1000

_SIZE_RE = re.compile(r"([0-9]+)\s*(b|kb|mb|gb)?", re.IGNORECASE)
_UNITS = {None: 1, "b": 1, "kb": KB, "mb": MB, "gb": GB}
_DURATION_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(ms|s|m)?", re.IGNORECASE)
_DURATION_UNITS = {None: 1.0, "ms": 0.001, "s": 1.0, "m": 60.0}


def parse_size(text):
    m = _SIZE_RE.fullmatch(str(text).strip())
    if not m:
        raise ScrtyError("E_CONFIG", f"invalid size '{text}' (examples: 64MB, 512KB)")
    unit = m.group(2).lower() if m.group(2) else None
    return int(m.group(1)) * _UNITS[unit]


def parse_duration(text):
    m = _DURATION_RE.fullmatch(str(text).strip())
    if not m:
        raise ScrtyError("E_CONFIG", f"invalid duration '{text}' (examples: 30s, 500ms, 2m)")
    unit = m.group(2).lower() if m.group(2) else None
    return float(m.group(1)) * _DURATION_UNITS[unit]


@dataclass(frozen=True)
class Limits:
    mem_bytes: int = 64 * MB          # cumulative allocation budget for values + live frames
    disk_bytes: int = 128 * MB        # virtual filesystem quota
    cpu_steps: int = 10_000_000       # max interpreter steps per run
    timeout_s: float = 30.0           # max wall-clock seconds per run
    max_depth: int = 200              # max call depth
    max_string: int = 1_000_000       # max characters in one string
    max_collection: int = 100_000     # max items in one list or map
    max_output: int = 1_000_000       # max characters printed per run

    def validate(self):
        for f in fields(self):
            v = getattr(self, f.name)
            if f.name == "timeout_s":
                ok = isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
            else:
                ok = type(v) is int and v > 0
            if not ok:
                raise ScrtyError("E_CONFIG", f"limit '{f.name}' must be a positive number")
        if self.max_depth > MAX_DEPTH_CEILING:
            raise ScrtyError("E_CONFIG", f"max_depth cannot exceed {MAX_DEPTH_CEILING}")
        return self

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names}).validate()


class Meter:
    """Counts steps, memory, call depth, and wall-clock time for one run."""

    CHECK_EVERY = 256        # steps between clock checks
    HOOK_INTERVAL = 0.2      # seconds between host hook calls (heartbeat / stop check)

    def __init__(self, limits, hook=None):
        self.limits = limits
        self.hook = hook
        self.steps = 0
        self.mem = 0
        self.peak_mem = 0
        self.depth = 0
        self.started = time.monotonic()
        self.deadline = self.started + limits.timeout_s
        self._max_steps = limits.cpu_steps
        self._next_check = self.CHECK_EVERY
        self._last_hook = self.started

    def step(self, n=1):
        self.steps += n
        if self.steps > self._max_steps:
            raise ScrtyError("E_STEPS", f"step limit exceeded ({self._max_steps} steps)")
        if self.steps >= self._next_check:
            self._next_check = self.steps + self.CHECK_EVERY
            self._periodic()

    def _periodic(self):
        now = time.monotonic()
        if now > self.deadline:
            raise ScrtyError("E_TIME", f"time limit exceeded ({self.limits.timeout_s:g} s)")
        if self.hook is not None and now - self._last_hook >= self.HOOK_INTERVAL:
            self._last_hook = now
            self.hook()

    def alloc(self, nbytes):
        self.mem += nbytes
        if self.mem > self.peak_mem:
            self.peak_mem = self.mem
        if self.mem > self.limits.mem_bytes:
            raise ScrtyError("E_MEMORY", f"memory limit exceeded ({self.limits.mem_bytes} bytes)")

    def enter_frame(self):
        if self.depth >= self.limits.max_depth:
            raise ScrtyError("E_DEPTH", f"maximum call depth exceeded ({self.limits.max_depth})")
        self.alloc(FRAME_COST)
        self.depth += 1

    def leave_frame(self):
        self.depth -= 1
        self.mem -= FRAME_COST
