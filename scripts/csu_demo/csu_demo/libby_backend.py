"""coo-ethercat axis backend that drives the bars through the ``lris2.csu-hardware`` daemon."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any, Final, Protocol

from cooethercat import Axis, AxisError, CoeType, ControllerState, MoveMode
from cooethercat.config import AxisConfig

# One status read serves every bar's poll within this window
_STATUS_TTL_S: Final = 0.1


class KeywordClient(Protocol):
    """The slice of ``libby.Client`` this backend uses."""

    def get(self, name: str, *, timeout_s: float = ...) -> Any:
        """Read a keyword's value."""

    def set(self, name: str, value: Any, *, timeout_s: float | None = None) -> Any:
        """Write a keyword."""


def bar_number(axis: AxisConfig) -> int:
    """Return N for a bar named CSU-N, the suffix of its daemon keywords."""
    return int(axis.name.rsplit("-", 1)[1])


class LibbyBackend:
    """Axis backend speaking to the CSU daemon's keywords instead of the PLC."""

    def __init__(self, client: KeywordClient, peer: str = "lris2.csu-hardware",
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._client = client
        self._peer = peer
        self._clock = clock
        self._lock = threading.Lock()
        self._status: dict[str, dict[str, Any]] = {}
        self._status_time = float("-inf")
        # The daemon takes absolute targets, so a move is assembled here before it is sent
        self._pending: dict[str, dict[str, Any]] = {}

    def open(self) -> None:
        """Drop the cached status so the next read is fresh."""
        self._invalidate()

    def close(self) -> None:
        """Drop the cached status; the client stays with its owner."""
        self._invalidate()

    def read_field(self, axis: AxisConfig, field: str) -> Any:
        """Return one field, from the shared status read where it can."""
        if field == "velocity":
            return self._get(f"velocity{bar_number(axis)}")
        try:
            return self._bar_status(axis)[field]
        except KeyError:
            raise AxisError(f"{axis.name}: the CSU daemon does not report {field!r}") from None

    def read_fields(self, axis: AxisConfig, fields: Sequence[str]) -> dict[str, Any]:
        """Return several fields of one bar from one status read."""
        status = self._bar_status(axis)
        return {field: status[field] for field in fields}

    def write_field(self, axis: AxisConfig, field: str, value: Any) -> None:
        """Map a setting onto the daemon keyword that holds it."""
        n = bar_number(axis)
        match field:
            case "enable":
                self._set(f"isenabled{n}", bool(value))
            case "velocity":
                self._set(f"velocity{n}", float(value))
            case "mode" | "target" | "home_position":
                self._pending.setdefault(axis.name, {})[field] = value
            case _:
                raise AxisError(f"{axis.name}: {field!r} cannot be set through the CSU daemon")

    def fire_trigger(self, axis: AxisConfig, field: str) -> None:
        """Map an action onto the daemon keyword that performs it."""
        n = bar_number(axis)
        match field:
            case "move":
                self._set(f"positionvalue{n}", self._target(axis))
            case "stop":
                self._set(f"halt{n}", True)
            case "reset":
                self._set(f"reset{n}", True)
            case "home":
                position = self._pending.get(axis.name, {}).pop("home_position", 0.0)
                self._set(f"home{n}", float(position))
            case _:
                raise AxisError(f"{axis.name}: {field!r} is not available through the CSU daemon")

    def read_object(self, axis: AxisConfig, index: int, subindex: int, kind: CoeType) -> int:
        """Refuse: CoE objects are served as telemetry keywords instead."""
        raise AxisError(f"{axis.name}: CoE objects are served as telemetry keywords, not here")

    def controller_state(self) -> ControllerState:
        """Return the PLC mode the daemon reports, raising OSError while it cannot reach it."""
        state = self._get("plcstate")
        if state == "unreachable":
            raise OSError("PLC unreachable")
        return ControllerState(state)

    def travel(self, axis: Axis) -> tuple[float | None, float | None]:
        """Return the bar's travel limits as the CSU daemon holds them."""
        status = self._bar_status(axis.config)
        return status["min_position"], status["max_position"]

    def set_travel(self, axis: Axis, min_position: float | None,
                   max_position: float | None) -> None:
        """Replace the bar's travel limits in the CSU daemon, which keeps them."""
        self._set(f"limits{bar_number(axis.config)}",
                  {"min_position": min_position, "max_position": max_position})

    def _target(self, axis: AxisConfig) -> float:
        pending = self._pending.pop(axis.name, {})
        if "target" not in pending:
            raise AxisError(f"{axis.name}: move fired without a target")
        target = float(pending["target"])
        if pending.get("mode") == MoveMode.RELATIVE:
            self._invalidate()
            target += float(self._bar_status(axis)["position"])
        return target

    def _bar_status(self, axis: AxisConfig) -> dict[str, Any]:
        with self._lock:
            if self._clock() - self._status_time > _STATUS_TTL_S:
                self._status = json.loads(self._get("status"))
                self._status_time = self._clock()
            return self._status[axis.name]

    def _invalidate(self) -> None:
        with self._lock:
            self._status_time = float("-inf")

    def _get(self, keyword: str) -> Any:
        return self._client.get(f"{self._peer}.{keyword}")

    def _set(self, keyword: str, value: Any) -> None:
        self._client.set(f"{self._peer}.{keyword}", value)
        self._invalidate()
