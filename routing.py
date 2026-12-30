"""Ordered, bounded offline-first stage routing.

A stage is any object with ``remote`` (bool) and ``is_available()`` (offline, cheap).
Only an explicit ``remote = False`` counts as local. Attempts carry stage name, status
and latency only, never content, exception text or credentials.
"""

from __future__ import annotations

import contextvars
import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

DEFAULT_STAGE_TIMEOUT = 30.0
DEFAULT_CHAIN_TIMEOUT = 60.0
MAX_TIMEOUT = 600.0
_POLL = 0.02


class Silence(Exception):
    """A stage found no speech. Terminal: the chain must not continue."""


class StageError(Exception):
    """A stage's own failure. ``status`` is a fixed word, safe to report: never pass content."""

    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


@dataclass
class Outcome:
    status: str  # ok | silence | cancelled | timeout | failed
    value: Any = None
    attempts: list = field(default_factory=list)

    def summary(self) -> str:
        return ", ".join(f"{a['stage']}={a['status']}" for a in self.attempts) or "no stage configured"


def _seconds(value: Any, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    if not math.isfinite(value) or value <= 0:
        return default
    return min(float(value), MAX_TIMEOUT)


def is_remote(stage: Any) -> bool:
    return getattr(stage, "remote", True) is not False


def gate(entry: Any, stages: Mapping[str, Any], local_only: bool) -> str:
    """'' when *entry* may run, else the skip status. Never calls into the stage."""
    if not isinstance(entry, Mapping) or not isinstance(entry.get("stage"), str):
        return "invalid_config"
    if entry.get("enabled") is not True:
        return "disabled"
    stage = stages.get(entry["stage"])
    if stage is None:
        return "unknown"
    if is_remote(stage):
        if local_only:
            return "blocked_local_only"
        if entry.get("cloud_opt_in") is not True:
            return "needs_opt_in"
    return ""


class Router:
    def __init__(self, stages: Mapping[str, Any]):
        self.stages = dict(stages)
        self._abandoned: dict[str, list[threading.Thread]] = {}
        self._lock = threading.Lock()

    def available(self, settings: Mapping[str, Any]) -> bool:
        local_only = settings.get("local_only", True) is not False
        for entry in _chain(settings):
            if gate(entry, self.stages, local_only):
                continue
            try:
                stage = self.stages[entry["stage"]]
                configured = getattr(stage, "configured", None)  # needs address and key of the entry
                if stage.is_available() and (configured is None or configured(entry)):
                    return True
            except Exception:
                continue
        return False

    def _busy(self, name: str) -> bool:
        with self._lock:
            alive = [t for t in self._abandoned.get(name, []) if t.is_alive()]
            self._abandoned[name] = alive
            return bool(alive)

    def run(
        self,
        settings: Mapping[str, Any],
        call: Callable[[Any, Mapping[str, Any], float, threading.Event], Any],
        *,
        cancelled: Callable[[], bool] = lambda: False,
        remote_block: str = "",
    ) -> Outcome:
        """Try each configured stage until one succeeds.

        ``call(stage, entry, timeout, cancel_event)`` returns the result, raises
        ``Silence`` or any other exception. ``remote_block`` skips every remote stage
        with that status.
        """
        local_only = settings.get("local_only", True) is not False
        deadline = time.monotonic() + _seconds(settings.get("chain_timeout"), DEFAULT_CHAIN_TIMEOUT)
        out = Outcome("failed")
        for index, entry in enumerate(_chain(settings), 1):
            known = isinstance(entry, Mapping) and isinstance(entry.get("stage"), str) \
                and entry["stage"] in self.stages
            name = entry["stage"] if known else f"stage#{index}"
            attempt = {"stage": name, "status": "", "latency_ms": 0}
            if cancelled():
                out.status = "cancelled"
                return out
            if time.monotonic() >= deadline:
                out.status = "timeout"
                return out
            out.attempts.append(attempt)
            skip = gate(entry, self.stages, local_only)
            if not skip and remote_block and is_remote(self.stages[name]):
                skip = remote_block
            if not skip and self._busy(name):
                skip = "busy"
            if skip:
                attempt["status"] = skip
                continue
            started = time.monotonic()
            status, value = self._bounded(name, entry, call, deadline, cancelled)
            attempt["status"] = status
            attempt["latency_ms"] = round((time.monotonic() - started) * 1000)
            if status in ("ok", "silence", "cancelled"):
                out.status, out.value = status, value
                return out
        if time.monotonic() >= deadline:
            out.status = "timeout"
        return out

    def _bounded(self, name, entry, call, deadline, cancelled) -> tuple[str, Any]:
        """Run one stage on a daemon thread. Python cannot kill a thread, so on timeout or
        cancellation the event is set, the result discarded and the stage skipped until it returns."""
        stage = self.stages[name]
        timeout = min(_seconds(entry.get("timeout"), DEFAULT_STAGE_TIMEOUT), deadline - time.monotonic())
        cancel, done, box = threading.Event(), threading.Event(), []

        def work() -> None:
            try:
                if not stage.is_available():
                    box.append(("unavailable", None))
                elif not cancel.is_set():
                    box.append(("ok", call(stage, entry, timeout, cancel)))
            except Silence:
                box.append(("silence", None))
            except StageError as error:
                box.append((error.status, None))
            except BaseException:  # the message may hold content or keys: drop it
                box.append(("error", None))
            finally:
                done.set()

        # Keep the profile's secret scope and HERMES_HOME override on the worker.
        thread = threading.Thread(target=contextvars.copy_context().run, args=(work,), daemon=True)
        end = time.monotonic() + timeout
        thread.start()
        while True:
            finished = done.wait(max(0.0, min(_POLL, end - time.monotonic())))
            if cancelled():
                status = "cancelled"
            elif finished:
                return box[0] if box else ("error", None)
            elif time.monotonic() >= end:
                status = "timeout"
            else:
                continue
            cancel.set()
            if not done.is_set():
                with self._lock:
                    self._abandoned.setdefault(name, []).append(thread)
            return status, None


def _chain(settings: Mapping[str, Any]) -> list:
    chain = settings.get("chain")
    return chain if isinstance(chain, list) else []


def interrupted() -> bool:
    """Hermes' per-thread /stop flag; False outside Hermes."""
    try:
        from tools.context import is_interrupted
    except ImportError:
        return False
    return is_interrupted()
