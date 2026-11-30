"""csu-control keywords: the CSU as slits on rows, driven through the csu-hardware daemon."""
import json
import threading
from collections.abc import Callable, Iterable
from enum import StrEnum
from typing import Any, Final

from cooethercat import AxisState

from csu_geometry import Bar, SlitGeometry
from csu_hardware_client import HardwareClient
from csu_keywords import Registry

DEFAULT_VELOCITY_MM_S: Final = 5.0


class State(StrEnum):
    """What the CSU as a whole is doing."""

    IDLE = "idle"
    MOVING = "moving"
    HOMING = "homing"
    FAULT = "fault"
    UNREACHABLE = "unreachable"


class ControlKeywords:
    """Serve slits, calibration and fault handling for every placed bar."""

    def __init__(self, hardware: HardwareClient, geometry: SlitGeometry,
                 transport_errors: tuple[type[Exception], ...] = (OSError,),
                 velocity: float = DEFAULT_VELOCITY_MM_S) -> None:
        self._hardware = hardware
        self._geometry = geometry
        self._errors = transport_errors
        self._unreachable: tuple[type[Exception], ...] = (RuntimeError, *transport_errors)
        self._velocity = velocity
        self._lock = threading.Lock()

    def register(self, registry: Registry) -> None:
        """Register the control keywords."""
        guard = self.guard
        registry.string("mask", getter=guard(self.mask_json),
                        setter=guard(lambda text: self.set_mask(str(text))),
                        description="Slits as JSON {row: [x mm from the CSU center, width mm]}; "
                                    "a write moves every placed bar of the rows named")
        registry.int("rows", getter=lambda: self._geometry.rows,
                     description="Rows of the CSU, numbered from 1")
        registry.float("velocity", units="mm/s", getter=lambda: self._velocity,
                       setter=self.set_velocity,
                       description="Bar velocity used by mask moves")
        registry.trigger("calibrate", action=guard(self.calibrate),
                         description="Home every placed bar; refused while a bar moves")
        registry.trigger("reset", action=guard(self.reset),
                         description="Clear the latched fault of every faulted placed bar")
        registry.trigger("stop", action=guard(self._hardware.halt),
                         description="Stop every bar")
        registry.string("state", getter=self.state,
                        description="idle, moving, homing, fault or unreachable")
        registry.bool("ismoving", getter=guard(self._hardware.any_moving),
                      description="Any bar is moving")
        registry.string("status", getter=guard(self.status_json),
                        description="Each row's slit and its bars' motion and fault as JSON")

    def slits(self) -> dict[int, tuple[float, float]]:
        """Return each row's current slit from its bars' positions."""
        return self._geometry.slits({number: fields["position"]
                                     for number, fields in self._placed_status().items()})

    def mask_json(self) -> str:
        """Return the current slits as {row: [x, width]}."""
        return json.dumps({row: [round(x, 4), round(width, 4)]
                           for row, (x, width) in self.slits().items()})

    def set_mask(self, text: str) -> None:
        """Validate every slit, then enable and move the placed bars of each row named."""
        try:
            slits = {int(row): (float(x), float(width))
                     for row, (x, width) in json.loads(text).items()}
            targets = self._geometry.bar_positions(slits)
        except (AttributeError, TypeError, ValueError) as error:
            raise RuntimeError(f"invalid mask: {error}") from error
        with self._lock:
            status = self._require_idle(targets)
            for number, position in targets.items():
                if not status[number]["enabled"]:
                    self._hardware.enable(number)
                self._hardware.set_velocity(number, self._velocity)
                self._hardware.move_to(number, position)

    def set_velocity(self, value: Any) -> None:
        """Set the velocity later mask moves use."""
        velocity = float(value)
        if velocity <= 0:
            raise RuntimeError("velocity must be positive")
        self._velocity = velocity

    def calibrate(self) -> None:
        """Enable and home every placed bar."""
        with self._lock:
            status = self._require_idle(self._geometry.bars)
            for number in self._geometry.bars:
                if not status[number]["enabled"]:
                    self._hardware.enable(number)
                self._hardware.home(number)

    def reset(self) -> None:
        """Clear the fault of every placed bar that has one latched."""
        for number, fields in self._placed_status().items():
            if fields["error"]:
                self._hardware.reset(number)

    def state(self) -> str:
        """Return the CSU's state, worst first: unreachable, fault, homing, moving, idle."""
        try:
            bars = self._placed_status().values()
        except self._unreachable:
            return State.UNREACHABLE
        if any(fields["error"] for fields in bars):
            return State.FAULT
        if any(fields["state"] == AxisState.HOMING for fields in bars):
            return State.HOMING
        if any(fields["moving"] for fields in bars):
            return State.MOVING
        return State.IDLE

    def status_json(self) -> str:
        """Return each row's slit and the motion and fault of its left and right bar."""
        status = self._placed_status()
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

    def guard(self, call: Callable[..., Any]) -> Callable[..., Any]:
        """Report hardware daemon failures as RuntimeError, which libby replies with."""
        def guarded(*args: Any) -> Any:
            try:
                return call(*args)
            except self._errors as error:
                raise RuntimeError(f"csu-hardware: {error}") from error
        return guarded

    def _placed_status(self) -> dict[int, dict[str, Any]]:
        """Return the readbacks of every placed bar, failing if csu-hardware lacks one."""
        status = self._hardware.status()
        missing = sorted(set(self._geometry.bars) - set(status))
        if missing:
            raise RuntimeError("csu-hardware does not serve "
                               + ", ".join(f"CSU-{number}" for number in missing))
        return {number: status[number] for number in self._geometry.bars}

    def _require_idle(self, bars: Iterable[int]) -> dict[int, dict[str, Any]]:
        """Return the placed bars' readbacks, refusing if any of the given bars moves or faults."""
        status = self._placed_status()
        bars = list(bars)
        busy = [f"CSU-{number}" for number in bars if status[number]["moving"]]
        if busy:
            raise RuntimeError(f"{', '.join(busy)} already moving")
        faulted = [f"CSU-{number}" for number in bars if status[number]["error"]]
        if faulted:
            raise RuntimeError(f"{', '.join(faulted)} faulted; reset first")
        return status
