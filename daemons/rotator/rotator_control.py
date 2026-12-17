"""Rotator control: angles, cable wrap, and move, slew, track, unwind and halt on one Galil axis.

Angles are mechanical rotator angles in degrees, 0 at the cable wrap centre. A demand
angle may be any equivalent (modulo 360); slews and tracks pick the equivalent inside
the soft limits, and tracking follows the demand continuously across +/-180.
"""
import logging
import math
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, Protocol

FULL_TURN_DEG: Final = 360.0
# Variables shared with the setup program's watchdog thread, which counts 100 ms ticks in
# the heartbeat variable and stops the axis once it passes the limit
HEARTBEAT_VARIABLE: Final = "hbt"
WATCHDOG_LIMIT_VARIABLE: Final = "hblim"
WATCHDOG_TRIP_VARIABLE: Final = "wdtrip"
WATCHDOG_TICK_S: Final = 0.1
SETUP_TIMEOUT_S: Final = 10.0
STOP_TIMEOUT_S: Final = 30.0
WAIT_POLL_S: Final = 0.1
# Demands in the quadratic extrapolation fit
FIT_POINTS: Final = 3


class Feedback(StrEnum):
    """Where the rotator angle is read from."""

    ENCODER = "encoder"
    # Commanded position from the controller's profiler, for a dry run with nothing connected
    REFERENCE = "reference"


class Mode(StrEnum):
    """What the rotator is doing."""

    IDLE = "idle"
    MOVING = "moving"
    # Tracking, but not yet settled within tolerance
    ACQUIRING = "acquiring"
    TRACKING = "tracking"
    FAULT = "fault"


class RotatorError(RuntimeError):
    """The controller refused or cannot safely run a rotator command."""


class AxisStateLike(Protocol):  # pylint: disable=too-few-public-methods
    """The parts of galil.AxisState the rotator reads."""

    reference_position: int
    position: int
    velocity: int
    motor_off: bool
    forward_limit_active: bool
    reverse_limit_active: bool

    @property
    def in_motion(self) -> bool:
        """True while the axis moves"""


class ControllerStateLike(Protocol):  # pylint: disable=too-few-public-methods
    """The parts of galil.ControllerState the rotator reads."""

    abort_input_active: bool
    elo_active: bool

    def input_state(self, number: int) -> bool:
        """Return digital input 1 to 8"""


class AxisController(Protocol):
    """The galil.DMC4000 methods the rotator drives."""

    def send_commands(self, commands: Iterable[str]) -> bool:
        """Send raw configuration commands"""

    def set_variable(self, name: str, value: float) -> bool:
        """Set a program variable"""

    def get_variables(self, names: Sequence[str]) -> list[float] | None:
        """Read program variables"""

    def download_program(self, program: str) -> bool:
        """Replace the controller program"""

    def execute_program(self, label: str = "#AUTO", thread: int = 0) -> bool:
        """Start the program at a label"""

    def program_running(self, thread: int = 0) -> bool | None:
        """Return whether a thread is running"""

    def set_motion_profile(self, axis: str, speed: int, acceleration: int,
                           deceleration: int | None = None) -> bool:
        """Set move speed and acceleration"""

    def set_position_limits(self, axis: str, reverse: int, forward: int) -> bool:
        """Set software limits"""

    def move_absolute(self, axis: str, position: int) -> bool:
        """Start an absolute move"""

    def jog(self, axis: str, speed: int) -> bool:
        """Start a jog"""

    def set_jog_speed(self, axis: str, speed: int) -> bool:
        """Change a running jog's speed"""

    def stop(self, axis: str) -> bool:
        """Decelerate to a stop"""

    def get_axis_state(self, axis: str) -> AxisStateLike | None:
        """Read one axis"""

    def get_controller_state(self) -> ControllerStateLike | None:
        """Read the safety inputs"""


@dataclass(frozen=True)
class RotatorConfig:  # pylint: disable=too-many-instance-attributes
    """Rotator hardware and motion parameters, from the rotator section of the daemon config."""

    axis: str
    counts_per_degree: float
    soft_min_deg: float
    soft_max_deg: float
    slew_speed_deg_s: float
    acceleration_deg_s2: float
    max_track_speed_deg_s: float
    track_gain_per_s: float
    track_tolerance_deg: float
    zero_counts: int = 0
    direction: int = 1
    feedback: Feedback = Feedback.ENCODER
    sector_input: int | None = None
    setup_program: Path | None = None
    setup_label: str = "#setup"
    # Time without a host heartbeat after which the setup program's watchdog stops the axis
    watchdog_s: float = 2.0
    # Integral gain of the tracking law; 0 leaves it proportional
    track_integral_per_s2: float = 0.0
    # Tracking jogs at slew speed while the target is farther than this many seconds away
    track_handover_s: float = 3.0
    # Time within tolerance before acquiring becomes tracking
    track_settle_s: float = 3.0
    # A demand this far from the extrapolated angle restarts the extrapolation
    max_track_step_deg: float = 0.27
    demand_timeout_s: float = 180.0
    poll_s: float = 0.2

    @classmethod
    def from_mapping(cls, settings: dict[str, Any], base: Path) -> "RotatorConfig":
        """Build from a YAML mapping; setup_program is relative to base"""
        values = dict(settings)
        values["feedback"] = Feedback(values.get("feedback", Feedback.ENCODER))
        if values.get("setup_program"):
            values["setup_program"] = base / values["setup_program"]
        return cls(**values)


@dataclass(frozen=True)
class Demand:
    """A tracking target: the angle at a UNIX time, and its rate."""

    angle_deg: float
    rate_deg_s: float
    timestamp: float

    def at(self, now: float) -> float:
        """Return the demand angle extrapolated to now"""
        return self.angle_deg + self.rate_deg_s * (now - self.timestamp)

    def check(self, max_rate_deg_s: float) -> None:
        """Raise RotatorError unless the demand is finite and no faster than the limit"""
        if not all(map(math.isfinite, (self.angle_deg, self.rate_deg_s, self.timestamp))):
            raise RotatorError(f"Demand {self} is not finite")
        if abs(self.rate_deg_s) > max_rate_deg_s:
            raise RotatorError(f"Demand rate {self.rate_deg_s} deg/s exceeds {max_rate_deg_s}")


class DemandHistory:
    """Recent demands on one continuous angle, extrapolated by a quadratic through them."""

    def __init__(self, max_step_deg: float) -> None:
        self._max_step_deg = max_step_deg
        self._demands: list[Demand] = []

    def __bool__(self) -> bool:
        return bool(self._demands)

    @property
    def latest(self) -> Demand:
        """The newest demand"""
        return self._demands[-1]

    def restart(self, demand: Demand) -> None:
        """Forget earlier demands and start from one already on the continuous angle"""
        self._demands = [demand]

    def clear(self) -> None:
        """Forget every demand"""
        self._demands = []

    def add(self, demand: Demand) -> None:
        """Add a demand, unwrapped near the extrapolated angle; a jump or reversal restarts"""
        latest = self.latest
        if demand.timestamp <= latest.timestamp:
            raise RotatorError(f"Demand at {demand.timestamp} is not newer than {latest.timestamp}")
        predicted = self.angle(demand.timestamp)
        demand = replace(demand, angle_deg=unwrap_near(demand.angle_deg, predicted))
        step = demand.angle_deg - latest.angle_deg
        previous = latest.angle_deg - self._demands[-2].angle_deg if len(self._demands) > 1 else 0.0
        if abs(demand.angle_deg - predicted) > self._max_step_deg or step * previous < 0:
            self._demands = [demand]
        else:
            self._demands = [*self._demands[1 - FIT_POINTS:], demand]

    def angle(self, now: float) -> float:
        """Return the demand angle extrapolated to now"""
        return self._evaluate(now)[0]

    def rate(self, now: float) -> float:
        """Return the demand rate at now"""
        return self._evaluate(now)[1]

    def _evaluate(self, now: float) -> tuple[float, float]:
        if len(self._demands) < FIT_POINTS:
            return self.latest.at(now), self.latest.rate_deg_s
        origin = self.latest.timestamp
        times = [demand.timestamp - origin for demand in self._demands]
        # Past one fit span ahead, continue linearly rather than follow the parabola
        span = -times[0]
        t = min(now - origin, span)
        angle = rate = 0.0
        for i, demand in enumerate(self._demands):
            tj, tk = (times[j] for j in range(FIT_POINTS) if j != i)
            denominator = (times[i] - tj) * (times[i] - tk)
            angle += demand.angle_deg * (t - tj) * (t - tk) / denominator
            rate += demand.angle_deg * (2 * t - tj - tk) / denominator
        return angle + rate * (now - origin - t), rate


@dataclass(frozen=True)
class RotatorStatus:  # pylint: disable=too-many-instance-attributes
    """A snapshot of the rotator for keywords and telemetry."""

    angle_deg: float
    velocity_deg_s: float
    mode: Mode
    in_motion: bool
    in_tolerance: bool
    track_error_deg: float | None
    demand_deg: float | None
    servo_on: bool
    elo_active: bool
    abort_active: bool
    forward_limit: bool
    reverse_limit: bool
    sector_positive: bool | None
    watchdog_tripped: bool
    fault: str


def unwrap_near(angle_deg: float, reference_deg: float) -> float:
    """Return the equivalent of an angle closest to a reference angle"""
    return angle_deg + FULL_TURN_DEG * round((reference_deg - angle_deg) / FULL_TURN_DEG)


class Rotator:  # pylint: disable=too-many-instance-attributes
    """One rotator axis: move, slew, track, unwind and halt, refusing motion when unsafe."""

    def __init__(self, controller: AxisController, config: RotatorConfig, *,
                 clock: Callable[[], float] = time.time,
                 logger: logging.Logger | None = None) -> None:
        self._controller = controller
        self._config = config
        self._clock = clock
        self._logger = logger or logging.getLogger(__name__)
        self._lock = threading.Lock()
        self._mode = Mode.IDLE
        self._fault = ""
        self._demands = DemandHistory(config.max_track_step_deg)
        self._jogging = False
        # Integral term of the tracking law, as a speed
        self._integral_deg_s = 0.0
        self._settled_since: float | None = None
        self._last_step: float | None = None
        self._track_error_deg: float | None = None
        self._stop_tracking = threading.Event()
        self._tracker: threading.Thread | None = None
        self._stop_heartbeat = threading.Event()
        self._heartbeat: threading.Thread | None = None

    def counts(self, angle_deg: float) -> int:
        """Return the axis position for an angle"""
        config = self._config
        return round(config.zero_counts + config.direction * angle_deg * config.counts_per_degree)

    def degrees(self, counts: int) -> float:
        """Return the angle for an axis position"""
        config = self._config
        return config.direction * (counts - config.zero_counts) / config.counts_per_degree

    def _speed_counts(self, speed_deg_s: float) -> int:
        return round(self._config.direction * speed_deg_s * self._config.counts_per_degree)

    def configure(self) -> None:
        """Run the setup program and start its heartbeat, then set the soft limits"""
        config = self._config
        if config.setup_program is not None:
            self._run_setup(config.setup_program.read_text(encoding="utf-8"))
            ticks = round(config.watchdog_s / WATCHDOG_TICK_S)
            if not self._controller.set_variable(WATCHDOG_LIMIT_VARIABLE, ticks):
                raise RotatorError("Controller rejected the watchdog limit")
            self._start_heartbeat()
        limits = sorted((self.counts(config.soft_min_deg), self.counts(config.soft_max_deg)))
        if not self._controller.set_position_limits(config.axis, *limits):
            raise RotatorError("Controller rejected the soft limits")

    def _start_heartbeat(self) -> None:
        if self._heartbeat is not None:
            return
        self._stop_heartbeat.clear()
        self._heartbeat = threading.Thread(target=self._beat, name="rotator-heartbeat",
                                           daemon=True)
        self._heartbeat.start()

    def _beat(self) -> None:
        while not self._stop_heartbeat.wait(self._config.poll_s):
            if not self._controller.set_variable(HEARTBEAT_VARIABLE, 0):
                self._logger.warning("Rotator heartbeat not acknowledged")

    def close(self) -> None:
        """Stop tracking and the heartbeat; the watchdog then stops any motion left running"""
        self._stop_tracking.set()
        self._stop_heartbeat.set()
        for thread in (self._tracker, self._heartbeat):
            if thread is not None:
                thread.join()
        self._tracker = self._heartbeat = None

    def _run_setup(self, program: str) -> None:
        # Halt running threads, such as an earlier watchdog, so the controller takes a new program
        if not (self._controller.send_commands(["HX"])
                and self._controller.download_program(program)
                and self._controller.execute_program(self._config.setup_label)):
            raise RotatorError("Controller rejected the setup program")
        deadline = time.monotonic() + SETUP_TIMEOUT_S
        while self._controller.program_running():
            if time.monotonic() > deadline:
                raise RotatorError("Setup program did not finish")
            time.sleep(WAIT_POLL_S)

    def angle(self) -> float:
        """Return the current rotator angle"""
        return self._angle_of(self._axis_state())

    def _angle_of(self, state: AxisStateLike) -> float:
        reference = self._config.feedback is Feedback.REFERENCE
        counts = state.reference_position if reference else state.position
        return self.degrees(counts)

    def _axis_state(self) -> AxisStateLike:
        state = self._controller.get_axis_state(self._config.axis)
        if state is None:
            raise RotatorError("Cannot read the rotator axis")
        return state

    def _check_safe(self) -> AxisStateLike:
        safety = self._controller.get_controller_state()
        if safety is None:
            raise RotatorError("Cannot read the controller safety inputs")
        if safety.elo_active:
            raise RotatorError("Electronic lock-out is active")
        if safety.abort_input_active:
            raise RotatorError("Abort input is active")
        state = self._axis_state()
        if state.motor_off:
            raise RotatorError("Rotator axis is off")
        return state

    def _check_limits(self, angle_deg: float) -> None:
        if not self._config.soft_min_deg <= angle_deg <= self._config.soft_max_deg:
            raise ValueError(f"{angle_deg:.4f} deg is outside the soft limits "
                             f"[{self._config.soft_min_deg}, {self._config.soft_max_deg}]")

    def equivalent_in_limits(self, angle_deg: float, reference_deg: float) -> float:
        """Return the equivalent of an angle inside the soft limits nearest a reference"""
        candidates = [angle_deg + FULL_TURN_DEG * turns for turns in range(-2, 3)]
        inside = [candidate for candidate in candidates
                  if self._config.soft_min_deg <= candidate <= self._config.soft_max_deg]
        if not inside:
            raise ValueError(f"No equivalent of {angle_deg} deg is inside the soft limits")
        return min(inside, key=lambda candidate: abs(candidate - reference_deg))

    def move(self, angle_deg: float) -> None:
        """Move to an exact mechanical angle"""
        self._check_limits(angle_deg)
        self._check_safe()
        self._end_tracking()
        self._start_move(angle_deg)

    def slew(self, angle_deg: float) -> float:
        """Move to the equivalent of an angle nearest the current angle; return the target"""
        state = self._check_safe()
        target = self.equivalent_in_limits(angle_deg, self._angle_of(state))
        self._end_tracking()
        self._start_move(target)
        return target

    def unwind(self) -> float:
        """Move to the equivalent of the current angle nearest the wrap centre; return the target"""
        state = self._check_safe()
        target = self.equivalent_in_limits(self._angle_of(state), 0.0)
        self._end_tracking()
        self._start_move(target)
        return target

    def _start_move(self, angle_deg: float) -> None:
        config = self._config
        # JG and SP share one speed register, so a jog leaves the slew speed overwritten
        speed = abs(self._speed_counts(config.slew_speed_deg_s))
        acceleration = abs(self._speed_counts(config.acceleration_deg_s2))
        if not (self._clear_watchdog()
                and self._controller.set_motion_profile(config.axis, speed, acceleration)
                and self._controller.move_absolute(config.axis, self.counts(angle_deg))):
            raise RotatorError(f"Controller rejected the move to {angle_deg:.4f} deg")
        with self._lock:
            self._mode = Mode.MOVING
            self._fault = ""

    def track(self, demand: Demand) -> None:
        """Start following a demand from any angle, or update the one being followed"""
        demand.check(self._config.max_track_speed_deg_s)
        state = self._check_safe()
        with self._lock:
            if self._mode in (Mode.ACQUIRING, Mode.TRACKING) and self._demands:
                self._demands.add(demand)
                return
        now = self._clock()
        start = self.equivalent_in_limits(demand.at(now), self._angle_of(state))
        if not self._clear_watchdog():
            raise RotatorError("Controller rejected the watchdog reset")
        with self._lock:
            self._demands.restart(replace(demand, angle_deg=demand.angle_deg + start
                                          - demand.at(now)))
            self._mode = Mode.ACQUIRING
            self._fault = ""
            self._jogging = False
            self._integral_deg_s = 0.0
            self._settled_since = None
            self._last_step = None
        self._stop_tracking.clear()
        self._tracker = threading.Thread(target=self._track_loop, name="rotator-tracker",
                                         daemon=True)
        self._tracker.start()

    def _track_loop(self) -> None:
        while not self._stop_tracking.wait(self._config.poll_s):
            try:
                self.track_step()
            except RotatorError as error:
                self._fail(str(error))
                return

    def track_step(self) -> None:
        """Command one tracking speed update toward the demand"""
        now = self._clock()
        with self._lock:
            if not self._demands:
                return
            target, rate = self._demands.angle(now), self._demands.rate(now)
            age = now - self._demands.latest.timestamp
        if age > self._config.demand_timeout_s:
            raise RotatorError(f"No tracking demand for {age:.0f} s")
        if not self._config.soft_min_deg <= target <= self._config.soft_max_deg:
            raise RotatorError(f"Track demand {target:.4f} deg reached the soft limit; unwind")
        state = self._axis_state()
        if self._jogging and not state.in_motion:
            raise RotatorError("Rotator stopped while tracking (watchdog, limit or abort)")
        error = target - self._angle_of(state)
        with self._lock:
            elapsed = 0.0 if self._last_step is None else now - self._last_step
            self._last_step = now
        counts = self._speed_counts(self._track_speed(error, rate, elapsed))
        if self._jogging:
            sent = self._controller.set_jog_speed(self._config.axis, counts)
        else:
            sent = self._controller.jog(self._config.axis, counts)
        if not sent:
            raise RotatorError("Controller rejected the tracking speed")
        with self._lock:
            self._jogging = True
            self._track_error_deg = error
            self._settle(error, now)

    def _track_speed(self, error: float, rate: float, elapsed: float) -> float:
        config = self._config
        if abs(error) > config.slew_speed_deg_s * config.track_handover_s:
            self._integral_deg_s = 0.0
            return math.copysign(config.slew_speed_deg_s, error)
        limit = config.max_track_speed_deg_s
        self._integral_deg_s = max(-limit, min(limit, self._integral_deg_s
                                               + config.track_integral_per_s2 * error
                                               * elapsed))
        speed = rate + config.track_gain_per_s * error + self._integral_deg_s
        return max(-config.slew_speed_deg_s, min(config.slew_speed_deg_s, speed))

    def _settle(self, error: float, now: float) -> None:
        if abs(error) > self._config.track_tolerance_deg:
            self._mode = Mode.ACQUIRING
            self._settled_since = None
        elif self._settled_since is None:
            self._settled_since = now
        elif now - self._settled_since >= self._config.track_settle_s:
            self._mode = Mode.TRACKING

    def _fail(self, reason: str) -> None:
        self._logger.error("Rotator fault: %s", reason)
        self._controller.stop(self._config.axis)
        with self._lock:
            self._mode = Mode.FAULT
            self._fault = reason
            self._jogging = False

    def _end_tracking(self) -> None:
        self._stop_tracking.set()
        if self._tracker is not None and self._tracker is not threading.current_thread():
            self._tracker.join()
        self._tracker = None
        with self._lock:
            jogging = self._jogging
            self._demands.clear()
            self._jogging = False
            self._track_error_deg = None
        if jogging:
            # The controller refuses a new move until the jog has decelerated
            self._controller.stop(self._config.axis)
            deadline = time.monotonic() + STOP_TIMEOUT_S
            while self._axis_state().in_motion:
                if time.monotonic() > deadline:
                    raise RotatorError("Rotator did not stop")
                time.sleep(WAIT_POLL_S)

    def _clear_watchdog(self) -> bool:
        if self._config.setup_program is None:
            return True
        return self._controller.set_variable(WATCHDOG_TRIP_VARIABLE, 0)

    def _watchdog_tripped(self) -> bool:
        if self._config.setup_program is None:
            return False
        values = self._controller.get_variables([WATCHDOG_TRIP_VARIABLE])
        return bool(values and values[0])

    def halt(self) -> None:
        """Stop any motion and tracking"""
        self._end_tracking()
        if not self._controller.stop(self._config.axis):
            raise RotatorError("Controller rejected the stop")
        with self._lock:
            self._mode = Mode.IDLE

    def status(self) -> RotatorStatus:
        """Read the rotator and safety state"""
        state = self._axis_state()
        safety = self._controller.get_controller_state()
        sector = self._config.sector_input
        tripped = self._watchdog_tripped()
        with self._lock:
            if self._mode is Mode.MOVING and not state.in_motion:
                self._mode = Mode.IDLE
            error = self._track_error_deg
            demand = self._demands.angle(self._clock()) if self._demands else None
            return RotatorStatus(
                angle_deg=self._angle_of(state),
                velocity_deg_s=self._config.direction * state.velocity
                / self._config.counts_per_degree,
                mode=self._mode,
                in_motion=state.in_motion,
                in_tolerance=error is not None
                and math.fabs(error) <= self._config.track_tolerance_deg,
                track_error_deg=error,
                demand_deg=demand,
                servo_on=not state.motor_off,
                elo_active=bool(safety and safety.elo_active),
                abort_active=bool(safety and safety.abort_input_active),
                forward_limit=state.forward_limit_active,
                reverse_limit=state.reverse_limit_active,
                sector_positive=None if sector is None or safety is None
                else safety.input_state(sector),
                watchdog_tripped=tripped,
                fault=self._fault,
            )
