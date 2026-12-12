"""csu daemon keywords: the CSU as slits on rows, driven through the csu-hardware daemon.

libby answers a request on the thread that also receives replies, so no handler here calls
csu-hardware: commands go to a worker thread and reads answer from a polled snapshot.
"""
import json
import logging
import queue
import threading
from collections.abc import Callable, Collection, Iterable, Mapping
from enum import StrEnum
from typing import Any, Final

from cooethercat import AxisState

from csu_geometry import Bar, SlitGeometry
from csu_hardware_client import HardwareClient
from csu_keywords import Registry

DEFAULT_VELOCITY_MM_S: Final = 5.0
DEFAULT_POLL_S: Final = 0.5

BarStatus = dict[int, dict[str, Any]]


class State(StrEnum):
    """What the CSU as a whole is doing."""

    IDLE = "idle"
    UNCALIBRATED = "uncalibrated"
    BUSY = "busy"
    MOVING = "moving"
    HOMING = "homing"
    FAULT = "fault"
    UNREACHABLE = "unreachable"


class ControlKeywords:  # pylint: disable=too-many-instance-attributes
    """Serve slits, calibration and fault handling for every placed bar."""

    def __init__(self, hardware: HardwareClient, geometry: SlitGeometry, *,
                 velocity: float = DEFAULT_VELOCITY_MM_S, poll_s: float = DEFAULT_POLL_S,
                 logger: logging.Logger | None = None) -> None:
        self._hardware = hardware
        self._geometry = geometry
        self._velocity = velocity
        self._poll_s = poll_s
        self._logger = logger or logging.getLogger(__name__)
        self._lock = threading.Lock()
        self._snapshot: BarStatus | None = None
        self._unreachable = ""
        self._pending = 0
        self._failed = False
        self._jobs: queue.Queue[Callable[[], None] | None] = queue.Queue()
        self._halting = threading.Event()
        self._stopping = threading.Event()
        self._threads = [threading.Thread(target=self._work, name="csu-worker", daemon=True),
                         threading.Thread(target=self._poll, name="csu-poller", daemon=True)]

    def register(self, registry: Registry) -> None:
        """Register the control keywords."""
        registry.dict("mask", getter=self.mask, setter=self.set_mask,
                      description="Slits as {row: [x mm from the CSU center, width mm]}; "
                                  "a write moves every placed bar of the rows named")
        registry.int("rows", getter=lambda: self._geometry.rows,
                     description="Rows of the CSU, numbered from 1")
        registry.dict("geometry", getter=self.geometry,
                      description="Slit opening width and center, and the narrowest pair "
                                  "slit, in mm")
        registry.float("velocity", units="mm/s", getter=lambda: self._velocity,
                       setter=self.set_velocity,
                       description="Bar velocity used by mask moves")
        registry.trigger("reset", action=self.reset,
                         description="Clear the latched fault of every faulted placed bar")
        registry.trigger("stop", action=self.stop,
                         description="Stop every bar, abandoning the command in progress")
        registry.string("state", getter=self.state,
                        description="idle, uncalibrated, busy, moving, homing, fault or "
                                    "unreachable")
        registry.bool("calibrated", getter=self.calibrated,
                      description="Every placed bar's position is referenced")
        registry.bool("ismoving", getter=self.ismoving, description="Any bar is moving")
        registry.string("status", getter=self.status_json,
                        description="Each row's slit and its bars' motion and fault as JSON")

    def geometry(self) -> dict[str, float]:
        """Return the slit geometry masks are checked against."""
        return {"opening_mm": self._geometry.opening_mm,
                "center_mm": self._geometry.center_mm,
                "min_width_mm": self._geometry.min_width_mm}

    def start(self) -> None:
        """Start polling csu-hardware and running commands."""
        for thread in self._threads:
            thread.start()

    def close(self) -> None:
        """Stop the worker and the poller."""
        self._stopping.set()
        self._halting.set()
        self._jobs.put(None)
        for thread in self._threads:
            thread.join()

    def mask(self) -> dict[str, list[float]]:
        """Return the current slits as {row: [x, width]}."""
        slits = self._geometry.slits({number: fields["position"]
                                      for number, fields in self._placed().items()})
        return {str(row): [round(x, 4), round(width, 4)] for row, (x, width) in slits.items()}

    def set_mask(self, value: Any) -> None:
        """Validate every slit and queue the moves of the placed bars of each row named."""
        try:
            slits = {int(row): (float(x), float(width)) for row, (x, width) in value.items()}
            targets = self._geometry.bar_positions(slits)
        except (AttributeError, TypeError, ValueError) as error:
            raise RuntimeError(f"invalid mask: {error}") from error
        self._accept(targets, lambda: self._move(targets))

    def set_velocity(self, value: Any) -> None:
        """Set the velocity later mask moves use."""
        velocity = float(value)
        if velocity <= 0:
            raise RuntimeError("velocity must be positive")
        self._velocity = velocity

    def reset(self) -> None:
        """Queue clearing the fault of every placed bar that has one latched."""
        self._accept((), self._reset)

    def stop(self) -> None:
        """Abandon the command in progress and stop every bar."""
        with self._lock:
            self._pending += 1
        self._halting.set()
        self._jobs.put(self._halt)

    def state(self) -> str:
        """Return the CSU's state, worst first."""
        with self._lock:
            snapshot, busy, failed = self._snapshot, self._pending > 0, self._failed
        if snapshot is None:
            return State.UNREACHABLE
        bars = [snapshot[number] for number in self._geometry.bars if number in snapshot]
        checks = (
            (State.FAULT, failed or any(fields["error"] for fields in bars)),
            (State.BUSY, busy),
            (State.HOMING, any(fields["state"] == AxisState.HOMING for fields in bars)),
            (State.MOVING, any(fields["moving"] for fields in bars)),
            (State.UNCALIBRATED, not all(fields["homed"] for fields in bars)),
        )
        return next((state for state, holds in checks if holds), State.IDLE)

    def calibrated(self) -> bool:
        """Return whether every placed bar's position is referenced."""
        return all(fields["homed"] for fields in self._placed().values())

    def ismoving(self) -> bool:
        """Return whether any bar moves."""
        return any(fields["moving"] for fields in self._status().values())

    def status_json(self) -> str:
        """Return each row's slit and the motion and fault of its left and right bar."""
        status = self._placed()
        slits = self._geometry.slits({number: fields["position"]
                                      for number, fields in status.items()})

        def side(placed: Bar | None) -> dict[str, Any] | None:
            if placed is None:
                return None
            fields = status[placed.number]
            return {"bar": f"CSU-{placed.number}",
                    **{key: fields[key]
                       for key in ("position", "moving", "enabled", "error", "error_id")}}

        rows = {}
        for row, pair in self._geometry.pairs.items():
            x, width = slits.get(row, (None, None))
            rows[row] = {"x": x, "width": width, "left": side(pair.left), "right": side(pair.right)}
        return json.dumps(rows)

    def _accept(self, bars: Collection[int], job: Callable[[], None]) -> None:
        """Queue a command, refusing it while busy or if any of the given bars moves or faults."""
        status = self._placed()
        with self._lock:
            if self._pending:
                raise RuntimeError("busy with the previous command")
            moving = [f"CSU-{number}" for number in bars if status[number]["moving"]]
            if moving:
                raise RuntimeError(f"{', '.join(moving)} already moving")
            faulted = [f"CSU-{number}" for number in bars if status[number]["error"]]
            if faulted:
                raise RuntimeError(f"{', '.join(faulted)} faulted; reset first")
            unhomed = [f"CSU-{number}" for number in bars if not status[number]["homed"]]
            if unhomed:
                raise RuntimeError(f"{', '.join(unhomed)} not calibrated; set each one's "
                                   "position in the CSU demo first")
            self._pending += 1
            self._failed = False
        self._halting.clear()
        self._jobs.put(job)

    def _move(self, targets: Mapping[int, float]) -> None:
        """Move the bars that open their slits first, then those that close them."""
        status = self._hardware.status()
        bars = self._geometry.bars
        opening = {number: position for number, position in targets.items()
                   if bars[number].direction * (position - status[number]["position"]) < 0}
        closing = {number: position for number, position in targets.items()
                   if number not in opening}
        for group in (opening, closing):
            for number, position in group.items():
                if self._halting.is_set():
                    return
                if not status[number]["enabled"]:
                    self._hardware.enable(number)
                self._hardware.set_velocity(number, self._velocity)
                self._hardware.move_to(number, position)
            self._settle(group)

    def _reset(self) -> None:
        for number, fields in self._hardware.status().items():
            if number in self._geometry.bars and fields["error"]:
                self._hardware.reset(number)
        self._refresh()

    def _halt(self) -> None:
        self._hardware.halt()
        self._refresh()

    def _settle(self, bars: Iterable[int]) -> None:
        """Wait until none of the bars moves or homes, or a stop abandons the wait."""
        bars = list(bars)
        while not self._halting.is_set():
            status = self._refresh()
            if not any(status[number]["moving"] or status[number]["state"] == AxisState.HOMING
                       for number in bars):
                return
            self._halting.wait(self._poll_s)

    def _work(self) -> None:
        while (job := self._jobs.get()) is not None:
            try:
                job()
            except RuntimeError as error:
                self._logger.error("csu command failed: %s", error)
                with self._lock:
                    self._failed = True
            finally:
                with self._lock:
                    self._pending -= 1

    def _poll(self) -> None:
        while not self._stopping.is_set():
            try:
                self._refresh()
            except RuntimeError as error:
                with self._lock:
                    self._snapshot, self._unreachable = None, str(error)
            self._stopping.wait(self._poll_s)

    def _refresh(self) -> BarStatus:
        status = self._hardware.status()
        with self._lock:
            self._snapshot, self._unreachable = status, ""
        return status

    def _status(self) -> BarStatus:
        with self._lock:
            snapshot, reason = self._snapshot, self._unreachable
        if snapshot is None:
            raise RuntimeError(reason or "csu-hardware: no reply yet")
        return snapshot

    def _placed(self) -> BarStatus:
        """Return the snapshot of every placed bar, failing if csu-hardware lacks one."""
        status = self._status()
        missing = sorted(set(self._geometry.bars) - set(status))
        if missing:
            raise RuntimeError("csu-hardware does not serve "
                               + ", ".join(f"CSU-{number}" for number in missing))
        return {number: status[number] for number in self._geometry.bars}
