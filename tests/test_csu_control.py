"""csu daemon keywords driving simulated bars through csu-hardware's keywords."""

from __future__ import annotations

import importlib
import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from cooethercat import AxisSet
from cooethercat.backends.sim import SimBackend, open_simulated
from cooethercat.config import parse_topology
from libby.keyword import Keyword
from libby.keyword_registry import KeywordRegistry

sys.path.insert(0, str(Path(__file__).parent.parent / "daemons" / "csu"))
csu_keywords = importlib.import_module("csu_keywords")
csu_control = importlib.import_module("csu_control")
csu_geometry = importlib.import_module("csu_geometry")
csu_hardware_client = importlib.import_module("csu_hardware_client")

PEER = "lris2.csu-hardware"
# Row 1 is a full pair; row 2 has only its left bar
PLACEMENT: dict[str, Any] = {"rows": 3, "bars": {
    "CSU-0": {"side": "left", "row": 1, "plus": "right"},
    "CSU-1": {"side": "right", "row": 1, "plus": "left"},
    "CSU-2": {"side": "left", "row": 2, "plus": "left"},
}}
TOPOLOGY: dict[str, Any] = {
    "name": "csu-sim",
    "backend": "sim",
    "transport": {"tick_s": 0.002},
    "defaults": {
        "units": {"name": "mm"},
        "limits": {"velocity": 2000.0, "min_position": -300.0, "max_position": 300.0},
    },
    "axes": [{"name": "CSU-0"}, {"name": "CSU-1"}, {"name": "CSU-2"}],
}


class HardwareDaemon:
    """Answer libby gets and sets from csu-hardware's keywords, as the daemon would."""

    def __init__(self, keywords: dict[str, Keyword]) -> None:
        self.keywords = keywords
        self.sets: list[tuple[str, Any]] = []
        self.reachable = True
        self.failing = False
        self._lock = threading.Lock()

    def get(self, name: str, *, timeout_s: float = 2.0) -> Any:  # pylint: disable=unused-argument
        """Read a csu-hardware keyword, or fail as an unreachable daemon would."""
        if not self.reachable:
            raise OSError("no reply")
        with self._lock:
            return self._reply(self.keywords[name.removeprefix(f"{PEER}.")].handle({}))

    def set(self, name: str, value: Any, *,
            timeout_s: float | None = None) -> Any:  # pylint: disable=unused-argument
        """Write a csu-hardware keyword and record the write."""
        keyword = name.removeprefix(f"{PEER}.")
        if self.failing:
            raise OSError(f"{keyword} refused")
        with self._lock:
            self.sets.append((keyword, value))
            return self._reply(self.keywords[keyword].handle({"value": value}))

    @staticmethod
    def _reply(reply: dict[str, Any]) -> Any:
        if reply.get("ok", True) is False:
            raise OSError(reply.get("error", "keyword failed"))
        return reply.get("value")


@pytest.fixture(name="axes")
def axes_fixture(request: pytest.FixtureRequest) -> Iterator[AxisSet]:
    """Serve three simulated bars, referenced fully open but for any named, and disabled."""
    unhomed = getattr(request, "param", ())
    with open_simulated(parse_topology(TOPOLOGY)) as axes:
        for axis in axes:
            if axis.name not in unhomed:
                axis.enable()
                axis.home(0.0)
                axis.disable()
        yield axes


@pytest.fixture(name="hardware")
def hardware_fixture(axes: AxisSet) -> HardwareDaemon:
    """Serve the bars' csu-hardware keywords."""
    registry = KeywordRegistry()
    csu_keywords.CsuKeywords(axes).register(registry)
    return HardwareDaemon({keyword.name: keyword for keyword in registry.drain()})


@pytest.fixture(name="control")
def control_fixture(hardware: HardwareDaemon) -> Iterator[dict[str, Keyword]]:
    """Serve the csu daemon's keywords over the simulated csu-hardware."""
    registry = KeywordRegistry()
    geometry = csu_geometry.SlitGeometry.from_placement(PLACEMENT)
    client = csu_hardware_client.HardwareClient(hardware, PEER)
    control = csu_control.ControlKeywords(client, geometry, velocity=2000.0, poll_s=0.01)
    control.register(registry)
    control.start()
    keywords = {keyword.name: keyword for keyword in registry.drain()}
    wait_for(lambda: read(keywords, "state") != "unreachable")
    yield keywords
    control.close()


def read(keywords: dict[str, Keyword], name: str) -> Any:
    """Return a keyword's value, failing on an error reply."""
    reply = keywords[name].handle({})
    assert reply.get("ok", True), reply
    return reply["value"]


def write(keywords: dict[str, Keyword], name: str, value: Any = True) -> dict[str, Any]:
    """Write a keyword and return the reply."""
    reply: dict[str, Any] = keywords[name].handle({"value": value})
    return reply


def wait_idle(control: dict[str, Keyword], timeout_s: float = 3.0) -> None:
    """Poll until no bar moves."""
    wait_for(lambda: read(control, "state") == "idle", timeout_s)


def wait_for(predicate: Callable[[], bool], timeout_s: float = 3.0) -> None:
    """Poll until predicate holds."""
    deadline = time.monotonic() + timeout_s
    while not predicate():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.01)


def test_control_serves_only_the_user_keywords(control: dict[str, Keyword]) -> None:
    """The control daemon has no per-bar keywords."""
    assert set(control) == {"mask", "rows", "geometry", "velocity", "reset", "stop", "state",
                            "calibrated", "ismoving", "status"}
    assert read(control, "rows") == 3
    assert read(control, "geometry") == {"opening_mm": 260.0, "center_mm": 130.0,
                                         "min_width_mm": csu_geometry.MIN_WIDTH_MM}


def test_mask_enables_and_moves_both_bars_of_a_full_pair(
        axes: AxisSet, control: dict[str, Keyword]) -> None:
    """A slit 20 mm wide at -110 mm puts the left bar at 10 mm and the right bar at 230 mm."""
    assert write(control, "mask", {"1": [-110.0, 20.0]}).get("ok", True)
    wait_idle(control)
    assert axes.axis("CSU-0").position == pytest.approx(10.0)
    assert axes.axis("CSU-1").position == pytest.approx(230.0)
    assert axes.axis("CSU-0").enabled and axes.axis("CSU-1").enabled


def test_mask_reads_back_for_full_and_one_bar_rows(
        axes: AxisSet, control: dict[str, Keyword]) -> None:
    """mask returns the slits it was set to, in GUI coordinates."""
    mask = {"1": [-30.0, 30.0], "2": [5.0, 250.0]}
    assert write(control, "mask", mask).get("ok", True)
    wait_idle(control)
    assert read(control, "mask") == {row: pytest.approx(slit) for row, slit in mask.items()}
    assert axes.axis("CSU-2").position == pytest.approx(-10.0)


def test_mask_moves_at_the_control_velocity(hardware: HardwareDaemon,
                                            control: dict[str, Keyword]) -> None:
    """Every moved bar gets the control velocity before its move."""
    assert write(control, "velocity", 1500.0).get("ok", True)
    write(control, "mask", {"1": [0.0, 20.0]})
    wait_idle(control)
    assert ("velocity0", 1500.0) in hardware.sets and ("velocity1", 1500.0) in hardware.sets


@pytest.mark.parametrize("mask", [{"2": [0.0, 20.0]}, {"3": [0.0, 10.0]},
                                  {"1": [200.0, 10.0]}, {"1": "wide"}, ["1"]])
def test_invalid_mask_is_refused_at_once(hardware: HardwareDaemon, control: dict[str, Keyword],
                                         mask: Any) -> None:
    """A slit needing a missing bar, an empty row, or one outside the opening is refused."""
    reply = write(control, "mask", mask)
    assert reply.get("ok") is False
    assert read(control, "state") == "idle"
    assert not any(keyword.startswith("positionvalue") for keyword, _ in hardware.sets)


def test_busy_until_the_bars_settle(control: dict[str, Keyword]) -> None:
    """state reads busy while a mask moves, and refuses another command until stop."""
    assert write(control, "velocity", 1.0).get("ok", True)
    assert write(control, "mask", {"1": [0.0, 20.0]}).get("ok", True)
    assert read(control, "state") == "busy"
    for name, value in (("mask", {"1": [10.0, 20.0]}), ("reset", True)):
        reply = write(control, name, value)
        assert reply.get("ok") is False and "busy" in str(reply)
    assert write(control, "stop").get("ok", True)
    wait_idle(control)
    assert not read(control, "ismoving")


@pytest.mark.parametrize("axes", [("CSU-1",)], indirect=True)
def test_mask_waits_for_calibration(control: dict[str, Keyword]) -> None:
    """A bar whose position is not referenced makes the CSU uncalibrated and refuses masks."""
    assert read(control, "state") == "uncalibrated"
    assert read(control, "calibrated") is False
    reply = write(control, "mask", {"1": [0.0, 20.0]})
    assert reply.get("ok") is False and "CSU-1 not calibrated" in str(reply)
    assert write(control, "mask", {"2": [5.0, 250.0]}).get("ok", True)


def test_slit_narrower_than_the_minimum_is_refused(control: dict[str, Keyword]) -> None:
    """A full pair never closes below the minimum width."""
    reply = write(control, "mask", {"1": [0.0, 0.2]})
    assert reply.get("ok") is False and "minimum" in str(reply)


def test_opening_bars_move_before_closing_ones(hardware: HardwareDaemon,
                                               control: dict[str, Keyword]) -> None:
    """Narrowing a slit off-center retracts the bar that opens before advancing the other."""
    assert write(control, "mask", {"1": [-100.0, 20.0]}).get("ok", True)
    wait_idle(control)
    hardware.sets.clear()
    assert write(control, "mask", {"1": [100.0, 20.0]}).get("ok", True)
    wait_idle(control)
    moves = [keyword for keyword, _ in hardware.sets if keyword.startswith("positionvalue")]
    assert moves == ["positionvalue1", "positionvalue0"]


def test_reset_clears_only_faulted_bars(axes: AxisSet, hardware: HardwareDaemon,
                                        control: dict[str, Keyword]) -> None:
    """reset reaches the faulted bar alone, and state reports the fault until then."""
    backend = axes.backend
    assert isinstance(backend, SimBackend)
    backend.inject_fault("CSU-1", 0x4210)
    wait_for(lambda: read(control, "state") == "fault")
    assert write(control, "mask", {"1": [0.0, 20.0]}).get("ok") is False
    assert write(control, "reset").get("ok", True)
    wait_idle(control)
    assert [keyword for keyword, _ in hardware.sets if keyword.startswith("reset")] == ["reset1"]


def test_failed_command_is_a_fault_until_the_next_one(
        hardware: HardwareDaemon, control: dict[str, Keyword],
        caplog: pytest.LogCaptureFixture) -> None:
    """A csu-hardware refusal during a move logs the error and reads as fault."""
    hardware.failing = True
    assert write(control, "mask", {"1": [0.0, 20.0]}).get("ok", True)
    wait_for(lambda: read(control, "state") == "fault")
    assert "refused" in caplog.text
    hardware.failing = False
    assert write(control, "mask", {"1": [0.0, 20.0]}).get("ok", True)
    wait_idle(control)


def test_status_reports_each_row(control: dict[str, Keyword]) -> None:
    """status gives each row's slit and its bars, with no right bar on a one-bar row."""
    status = json.loads(read(control, "status"))
    assert status["1"]["left"]["bar"] == "CSU-0" and status["1"]["right"]["bar"] == "CSU-1"
    assert status["2"]["right"] is None
    assert status["2"]["width"] == pytest.approx(260.0)


def test_unreachable_hardware_is_a_state_not_a_crash(control: dict[str, Keyword],
                                                     hardware: HardwareDaemon) -> None:
    """With csu-hardware gone, state says so and other reads fail cleanly."""
    hardware.reachable = False
    wait_for(lambda: read(control, "state") == "unreachable")
    assert "csu-hardware" in str(control["mask"].handle({}))
