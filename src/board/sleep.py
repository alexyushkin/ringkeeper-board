"""Noticing that the board's PC was asleep, or that the board wasn't running, so that time never counts
against a debate.

A heartbeat beats every few seconds. Two beats much further apart than that mean the whole process was frozen:
the PC slept or hibernated. Both clocks are compared, because they act differently across a sleep: on Windows
the wall clock and the monotonic clock both jump forward on wake, while under WSL2 (Docker Desktop) the wall
clock can lag behind and catch up a few minutes later. The gap is stored in the board file, and every timer that
should count awake time only (stand-ins, reminders, a debate's time limit, leases) subtracts it.

The board also saves the time of its last beat. When it starts and that time is long past, it wasn't running in
between (the PC was off, or Docker restarted it after a sleep), and that gap is stored too."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

BEAT_EVERY = 5.0  # seconds between beats
GAP = 120.0  # beats this far apart: the board was asleep
SAVE_EVERY = 30.0  # how often the last beat is saved in the board file
NOTIFY_AFTER = 15 * 60  # a sleep this long, with something running, gets one phone message
WAKE_GRACE = 3 * 60  # a CLI run that fails this soon after waking was cut off by the sleep, not a real failure
MERGE_WITHIN = 10 * 60  # a gap that starts this soon after the last one ended is the same sleep (a late clock)


@dataclass
class Sleep:
    id: int
    kind: str  # asleep | off
    started_at: float
    ended_at: float  # the wall-clock end; timers subtract started_at..ended_at
    woke_at: float  # when it really ended, for messages (later than ended_at while the wall clock lags)
    debates: list[str] = field(default_factory=list)  # what was running when it began
    new: bool = True  # False when this gap only extended the sleep before it


def clock_text(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M").lstrip("0").rjust(4, "0") if ts else ""


def span_text(start: float, end: float) -> str:
    """'14:05 to 16:20', with the dates when it crosses midnight."""
    a, b = datetime.fromtimestamp(start), datetime.fromtimestamp(end)
    if a.date() == b.date():
        return f"{clock_text(start)} to {clock_text(end)}"
    return f"{clock_text(start)} on {a:%b} {a.day} to {clock_text(end)} on {b:%b} {b.day}"


def note_text(kind: str, start: float, end: float) -> str:
    """The line a debate's page and transcript show for a sleep."""
    where = "the PC was asleep" if kind == "asleep" else "the board wasn't running"
    return f"Paused while {where}, {span_text(start, end)}."


def phone_text(kind: str, start: float, end: float, debates: int) -> tuple[str, str]:
    """The one phone message for a long sleep with something running."""
    n = f"{debates} debate{'s' if debates != 1 else ''}"
    if kind == "asleep":
        return ("Your board's PC was asleep",
                f"Your board's PC was asleep from {span_text(start, end)}. {n} picked up where "
                f"{'they' if debates != 1 else 'it'} left off.")
    return ("Your board wasn't running",
            f"Your board wasn't running from {span_text(start, end)} (its PC was off or asleep). {n} picked up "
            f"where {'they' if debates != 1 else 'it'} left off.")


class SleepWatch:
    """The heartbeat. `beat()` is cheap and safe from any thread; it does nothing until the watch is armed, so a
    test's fake clock jumping forward is never mistaken for a sleep unless the test asks for that."""

    def __init__(self, store, public_url: str = "", mono: Callable[[], float] = time.monotonic, gap: float = GAP):
        self.store, self.public_url, self.mono, self.gap = store, public_url, mono, gap
        self.lock = threading.Lock()
        self.armed = False
        self.last: tuple[float, float] = (0.0, 0.0)
        self.saved_at = float("-inf")
        self.save_every = SAVE_EVERY
        self.listeners: list[Callable[[Sleep], None]] = []
        self.thread: threading.Thread | None = None

    def on_wake(self, fn: Callable[[Sleep], None]) -> None:
        self.listeners.append(fn)

    def arm(self, check_off: bool = False) -> Sleep | None:
        """Start watching. With check_off (the board starting up), a long-past last beat means the board wasn't
        running in between, and that is recorded like a sleep."""
        found = None
        with self.lock:
            now = self.store.clock()
            if check_off:
                last = self.store.heartbeat()
                if last and now - last > self.gap:
                    found = self.store.record_sleep("off", last, now, now, self.public_url)
            self.armed = True
            self.last = (now, self.mono())
            self.store.save_heartbeat(now)
            self.saved_at = self.last[1]
        if found:
            self._tell(found)
        return found

    def beat(self) -> Sleep | None:
        """Compare the clocks with the last beat. Returns the sleep when this beat is the first one after it."""
        if not self.armed:
            return None
        found = None
        with self.lock:
            w1, m1 = self.store.clock(), self.mono()
            w0, m0 = self.last
            self.last = (w1, m1)
            gap = max(w1 - w0, m1 - m0)
            if gap > self.gap:
                found = self.store.record_sleep("asleep", w0, max(w1, w0), w0 + gap, self.public_url)
            if found or m1 - self.saved_at >= self.save_every:
                self.store.save_heartbeat(w1)
                self.saved_at = m1
        if found:
            self._tell(found)
        return found

    def _tell(self, sleep: Sleep) -> None:
        for fn in self.listeners:
            try:
                fn(sleep)
            except Exception as e:  # a listener failing never stops the heartbeat
                print(f"After the sleep, a follow-up step failed: {e!r}", flush=True)

    def start(self, check_off: bool = False) -> None:
        """Arm the watch and beat every few seconds on a thread of its own, so a long turn or a slow network call
        elsewhere never looks like a sleep."""
        self.arm(check_off)
        if self.thread is not None:
            return

        def run() -> None:
            while True:
                time.sleep(BEAT_EVERY)
                try:
                    self.beat()
                except Exception as e:
                    print(f"The sleep check failed: {e!r}", flush=True)

        self.thread = threading.Thread(target=run, daemon=True, name="heartbeat")
        self.thread.start()
