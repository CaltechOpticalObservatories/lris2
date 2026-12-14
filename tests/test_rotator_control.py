"""Rotator angle conversion, wrap handling, tracking and safety refusals against a fake axis."""

from __future__ import annotations

import importlib
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent / "daemons" / "rotator"))
control = importlib.import_module("rotator_control")
Demand, Mode, Rotator, RotatorConfig, RotatorError = (
    control.Demand, control.Mode, control.Rotator, control.RotatorConfig, control.RotatorError)

CONFIG = Path(__file__).parent.parent / "config" / "common" / "rot.yaml"
COUNTS_PER_DEGREE = 1000.0


@dataclass
class FakeAxisState:
    """Mirror of galil.AxisState."""

    reference_position: int = 0
    position: int = 0
    velocity: int = 0
    motor_off: bool = False
    forward_limit_active: bool = False
    reverse_limit_active: bool = False
    in_motion: bool = False


@dataclass
class FakeSafety:
    """Mirror of galil.ControllerState."""

    abort_input_active: bool = False
    elo_active: bool = False
    inputs: int = 0xFF

    def input_state(self, number: int) -> bool:
        """Return one input bit"""
        return bool(self.inputs >> (number - 1) & 1)


@dataclass
class FakeController:
    """Axis B that moves instantly and jogs at the commanded speed when advanced."""

    axis: FakeAxisState = field(default_factory=FakeAxisState)
    safety: FakeSafety = field(default_factory=FakeSafety)
    calls: list[tuple[Any, ...]] = field(default_factory=list)
    variables: dict[str, float] = field(default_factory=dict)
    accept: bool = True

    def send_commands(self, commands):
        """Record commands"""
        self.calls.append(("send", tuple(commands)))
        return self.accept

    def set_variable(self, name, value):
        """Record and store a variable"""
        self.calls.append(("set", name, value))
        self.variables[name] = value
        return self.accept

    def get_variables(self, names):
        """Return stored variables"""
        return [self.variables.get(name, 0.0) for name in names]

    def download_program(self, program):
        """Record the program"""
        self.calls.append(("download", program))
        return self.accept

    def execute_program(self, label="#AUTO", thread=0):
        """Record the start label"""
        self.calls.append(("execute", label, thread))
        return self.accept

    def program_running(self, thread=0):
        """Programs finish at once"""
        return False

    def set_motion_profile(self, axis, speed, acceleration, deceleration=None):
        """Record the profile"""
        self.calls.append(("profile", axis, speed, acceleration))
        return self.accept

    def set_position_limits(self, axis, reverse, forward):
        """Record the limits"""
        self.calls.append(("limits", axis, reverse, forward))
        return self.accept

    def move_absolute(self, axis, position):
        """Jump to the target"""
        self.calls.append(("move", axis, position))
        if self.accept:
            self.axis.position = self.axis.reference_position = position
        return self.accept

    def jog(self, axis, speed):
        """Start jogging"""
        self.calls.append(("jog", axis, speed))
        self.axis.velocity, self.axis.in_motion = speed, True
        return self.accept

    def set_jog_speed(self, axis, speed):
        """Change the jog speed"""
        self.calls.append(("jog_speed", axis, speed))
        self.axis.velocity = speed
        return self.accept

    def stop(self, axis):
        """Stop at once"""
        self.calls.append(("stop", axis))
        self.axis.velocity, self.axis.in_motion = 0, False
        return self.accept

    def get_axis_state(self, axis):
        """Return a copy of the axis"""
        return FakeAxisState(**vars(self.axis))

    def get_controller_state(self):
        """Return the safety inputs"""
        return self.safety

    def advance(self, seconds: float) -> None:
        """Move the axis by its jog velocity"""
        moved = round(self.axis.velocity * seconds)
        self.axis.position += moved
        self.axis.reference_position += moved


class Clock:
    """Settable UNIX time."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def make_config(**overrides: Any) -> Any:
    """Return a rotator config with simple scaling"""
    values: dict[str, Any] = {
        "axis": "B", "counts_per_degree": COUNTS_PER_DEGREE, "soft_min_deg": -260.0,
        "soft_max_deg": 260.0, "slew_speed_deg_s": 1.5, "acceleration_deg_s2": 0.5,
        "max_track_speed_deg_s": 0.05, "track_gain_per_s": 0.5, "track_tolerance_deg": 0.003,
        "sector_input": 6,
    }
    values.update(overrides)
    return RotatorConfig(**values)


@pytest.fixture(name="controller")
def fixture_controller() -> FakeController:
    """Return an enabled axis at 0 deg"""
    return FakeController()


@pytest.fixture(name="clock")
def fixture_clock() -> Clock:
    """Return a fixed clock"""
    return Clock()


@pytest.fixture(name="rotator")
def fixture_rotator(controller: FakeController, clock: Clock) -> Any:
    """Return a rotator on the fake controller"""
    return Rotator(controller, make_config(), clock=clock)


def test_counts_and_degrees_round_trip_with_offset_and_direction(
        controller: FakeController) -> None:
    """Zero offset and direction apply both ways."""
    rotator = Rotator(controller, make_config(zero_counts=500, direction=-1))
    assert rotator.counts(10.0) == 500 - 10_000
    assert rotator.degrees(rotator.counts(-37.5)) == pytest.approx(-37.5)


def test_config_file_loads() -> None:
    """The shipped config loads, finds its setup program and stays inside the hard stops."""
    settings = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["rotator"]
    config = RotatorConfig.from_mapping(settings, CONFIG.parent)
    assert config.feedback is control.Feedback.REFERENCE
    assert config.setup_program.is_file()
    assert config.soft_min_deg > -265 and config.soft_max_deg < 265


def test_configure_runs_setup_then_sets_limits(controller: FakeController,
                                               tmp_path: Path) -> None:
    """Setup runs with threads halted, then the watchdog limit and soft limits are set."""
    program = tmp_path / "setup.dmc"
    program.write_text("#setup\nEN\n", encoding="utf-8")
    rotator = Rotator(controller, make_config(setup_program=program, poll_s=60.0))
    rotator.configure()
    rotator.close()
    assert controller.calls == [
        ("send", ("HX",)),
        ("download", "#setup\nEN\n"),
        ("execute", "#setup", 0),
        ("set", "hblim", 20),
        ("limits", "B", -260_000, 260_000),
    ]


def test_heartbeat_zeroes_the_watchdog_counter(controller: FakeController,
                                               tmp_path: Path) -> None:
    """The heartbeat keeps resetting the watchdog counter until closed."""
    program = tmp_path / "setup.dmc"
    program.write_text("EN\n", encoding="utf-8")
    rotator = Rotator(controller, make_config(setup_program=program, poll_s=0.01))
    rotator.configure()
    deadline = time.monotonic() + 2.0
    while ("set", "hbt", 0) not in controller.calls and time.monotonic() < deadline:
        time.sleep(0.01)
    rotator.close()
    beats = controller.calls.count(("set", "hbt", 0))
    time.sleep(0.05)
    assert beats >= 1
    assert controller.calls.count(("set", "hbt", 0)) == beats


def test_watchdog_trip_is_reported_and_cleared_by_a_move(controller: FakeController,
                                                        tmp_path: Path) -> None:
    """A tripped watchdog shows in status, and the next move clears it."""
    program = tmp_path / "setup.dmc"
    program.write_text("EN\n", encoding="utf-8")
    rotator = Rotator(controller, make_config(setup_program=program))
    controller.variables["wdtrip"] = 1
    assert rotator.status().watchdog_tripped
    rotator.move(1.0)
    assert not rotator.status().watchdog_tripped


def test_track_faults_when_the_axis_stops_under_it(rotator: Any, controller: FakeController,
                                                   clock: Clock) -> None:
    """Tracking stops with a fault if the controller stops the jog, e.g. by the watchdog."""
    rotator._demand = Demand(0.5, 0.01, clock.now)  # pylint: disable=protected-access
    rotator.track_step()
    controller.axis.in_motion = False
    with pytest.raises(RotatorError):
        rotator.track_step()


def test_configure_raises_when_rejected(controller: FakeController) -> None:
    """A rejected configuration step raises."""
    controller.accept = False
    with pytest.raises(RotatorError):
        Rotator(controller, make_config()).configure()


def test_move_goes_to_the_exact_angle(rotator: Any, controller: FakeController) -> None:
    """A move goes to the mechanical angle given."""
    rotator.move(-120.0)
    assert controller.calls == [("profile", "B", 1500, 500), ("move", "B", -120_000)]
    assert rotator.status().mode is Mode.IDLE


def test_move_refuses_outside_soft_limits(rotator: Any, controller: FakeController) -> None:
    """A move past the soft limits sends nothing."""
    with pytest.raises(ValueError):
        rotator.move(262.0)
    assert not controller.calls


def test_slew_picks_the_equivalent_nearest_the_current_angle(rotator: Any,
                                                             controller: FakeController) -> None:
    """A slew takes the shortest way to an equivalent angle."""
    controller.axis.position = controller.axis.reference_position = 200_000
    assert rotator.slew(-170.0) == pytest.approx(190.0)
    assert rotator.slew(10.0) == pytest.approx(10.0)


def test_unwind_returns_toward_the_wrap_centre(rotator: Any, controller: FakeController) -> None:
    """Unwind moves a full turn back toward the wrap centre."""
    controller.axis.position = controller.axis.reference_position = 250_000
    assert rotator.unwind() == pytest.approx(-110.0)
    assert controller.calls[-1] == ("move", "B", -110_000)


@pytest.mark.parametrize("state", [{"elo_active": True}, {"abort_input_active": True}])
def test_motion_refused_on_safety_inputs(rotator: Any, controller: FakeController,
                                        state: dict[str, bool]) -> None:
    """ELO or the abort input blocks motion."""
    controller.safety = FakeSafety(**state)
    with pytest.raises(RotatorError):
        rotator.slew(10.0)
    assert not controller.calls


def test_motion_refused_with_axis_off(rotator: Any, controller: FakeController) -> None:
    """A disabled axis blocks motion."""
    controller.axis.motor_off = True
    with pytest.raises(RotatorError):
        rotator.unwind()


def test_track_converges_on_a_moving_demand(rotator: Any, controller: FakeController,
                                            clock: Clock) -> None:
    """Tracking settles onto a moving demand within tolerance."""
    rotator._demand = Demand(1.0, 0.004, clock.now)  # pylint: disable=protected-access
    rotator._mode = Mode.TRACKING  # pylint: disable=protected-access
    for _ in range(200):
        rotator.track_step()
        clock.now += 0.2
        controller.advance(0.2)
    status = rotator.status()
    assert status.in_tolerance
    assert status.angle_deg == pytest.approx(1.0 + 0.004 * 40, abs=0.005)
    assert controller.calls[0][0] == "jog"
    assert all(call[0] == "jog_speed" for call in controller.calls[1:])


def test_track_speed_is_clamped(rotator: Any, controller: FakeController, clock: Clock) -> None:
    """The tracking speed never exceeds the configured maximum."""
    rotator._demand = Demand(100.0, 0.0, clock.now)  # pylint: disable=protected-access
    rotator.track_step()
    assert controller.calls[-1] == ("jog", "B", 50)


def test_track_follows_the_demand_across_180(rotator: Any, controller: FakeController,
                                             clock: Clock) -> None:
    """A demand wrapping from +180 to -180 continues the same way."""
    controller.axis.position = controller.axis.reference_position = 179_900
    rotator.track(Demand(179.9, 0.01, clock.now))
    rotator.track(Demand(-179.9, 0.01, clock.now + 20))
    # pylint: disable-next=protected-access
    assert rotator._demand.at(clock.now + 20) + rotator._demand_offset_deg == pytest.approx(180.1)
    rotator.halt()
    assert rotator.status().mode is Mode.IDLE


def test_track_faults_at_the_soft_limit(rotator: Any, controller: FakeController,
                                        clock: Clock) -> None:
    """A demand reaching the soft limit stops tracking."""
    rotator._demand = Demand(259.99, 0.01, clock.now)  # pylint: disable=protected-access
    clock.now += 5
    with pytest.raises(RotatorError):
        rotator.track_step()


def test_track_refuses_a_start_far_from_the_current_angle(rotator: Any, clock: Clock) -> None:
    """Tracking far from the current angle needs a slew first."""
    with pytest.raises(RotatorError):
        rotator.track(Demand(5.0, 0.0, clock.now))


def test_track_starts_on_the_equivalent_inside_the_limits(rotator: Any, controller: FakeController,
                                                          clock: Clock) -> None:
    """Tracking starts on the equivalent angle inside the limits."""
    controller.axis.position = controller.axis.reference_position = 259_800
    rotator.track(Demand(-100.5, 0.0, clock.now))
    # pylint: disable-next=protected-access
    assert rotator._demand_offset_deg == pytest.approx(360.0)
    rotator.halt()


def test_move_after_tracking_stops_the_jog_first(rotator: Any, controller: FakeController,
                                                 clock: Clock) -> None:
    """A move after tracking stops the jog and restores the slew speed before moving."""
    rotator._demand = Demand(5.0, 0.0, clock.now)  # pylint: disable=protected-access
    rotator.track_step()
    rotator.move(20.0)
    assert [call[0] for call in controller.calls] == ["jog", "stop", "profile", "move"]


def test_status_reports_safety_and_sector(rotator: Any, controller: FakeController) -> None:
    """Status reports ELO, limits and the sector switch."""
    controller.safety = FakeSafety(elo_active=True, inputs=0xFF & ~(1 << 5))
    controller.axis.forward_limit_active = True
    status = rotator.status()
    assert status.elo_active and status.forward_limit
    assert status.sector_positive is False
    assert status.servo_on
