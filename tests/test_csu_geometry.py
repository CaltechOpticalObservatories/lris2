"""Slit and bar position conversions, including rows with one bar placed."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent.parent / "daemons" / "csu"))
geometry_module = importlib.import_module("csu_geometry")
Bar, BarPair, SlitGeometry = (geometry_module.Bar, geometry_module.BarPair,
                              geometry_module.SlitGeometry)
OPENING = geometry_module.OPENING_MM

CONFIG = Path(__file__).parent.parent / "config" / "csu" / "csu.yaml"


@pytest.fixture(name="mixed")
def fixture_mixed() -> Any:
    """Return one full pair, one with only a left bar and one with only a right bar."""
    return SlitGeometry(3, {
        1: BarPair(1, left=Bar(10, offset_mm=18.48), right=Bar(11, reversed=True, offset_mm=8.16)),
        2: BarPair(2, left=Bar(20, reversed=True, offset_mm=10.32)),
        3: BarPair(3, right=Bar(31, offset_mm=4.0)),
    })


def shipped() -> Any:
    """Return the geometry of the shipped control config."""
    config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    return SlitGeometry.from_placement(config["placement"],
                                       center_mm=config["geometry"]["center_mm"])


def test_shipped_placement_forms_full_and_one_bar_rows() -> None:
    """The shipped placement gives five full pairs and six left-only rows of twelve."""
    geometry = shipped()
    full = {row for row, pair in geometry.pairs.items() if pair.left and pair.right}
    left_only = {row for row, pair in geometry.pairs.items() if pair.right is None}
    assert geometry.rows == 12
    assert full == {5, 9, 10, 11, 12}
    assert left_only == {1, 2, 3, 4, 7, 8}
    assert geometry.pairs[5].left.number == 6 and geometry.pairs[5].right.number == 18


@pytest.mark.parametrize(("number", "reversed_"), [(0, True), (6, False), (13, False), (18, True)])
def test_a_bar_moving_towards_its_own_side_is_reversed(number: int, reversed_: bool) -> None:
    """A positive move that retracts a bar makes it reversed."""
    assert shipped().bars[number].reversed is reversed_


@pytest.mark.parametrize(("bars", "message"), [
    ({"CSU-0": {"side": "left", "row": 1, "plus": "left"},
      "CSU-1": {"side": "left", "row": 1, "plus": "left"}}, "both sit left row 1"),
    ({"CSU-0": {"side": "up", "row": 1, "plus": "left"}}, "up"),
    ({"CSU-0": {"side": "left", "row": 13, "plus": "left"}}, "outside 1..12"),
])
def test_bad_placement_is_refused(bars: dict[str, Any], message: str) -> None:
    """A taken slot, a bad side or a row past the CSU is refused at start."""
    with pytest.raises(ValueError, match=message):
        SlitGeometry.from_placement({"rows": 12, "bars": bars})


def test_full_pair_positions(mixed: Any) -> None:
    """Each bar travels from its own side, negated when reversed."""
    assert mixed.bar_positions({1: (-30.0, 20.0)}) == {
        10: pytest.approx(90.0 - 18.48), 11: pytest.approx(-(260 - 110.0 - 8.16))}


def test_round_trip_for_full_and_one_bar_rows(mixed: Any) -> None:
    """Slits come back from bar positions for full and one-bar rows alike."""
    slits = {1: (-30.0, 20.0), 2: (25.0, 210.0), 3: (-110.0, 40.0)}
    back = mixed.slits(mixed.bar_positions(slits))
    assert back == {row: pytest.approx(slit) for row, slit in slits.items()}


def test_center_moves_the_mask_origin() -> None:
    """With the CSU center off the middle of the opening, x is measured from it."""
    geometry = SlitGeometry(1, {1: BarPair(1, left=Bar(0), right=Bar(1))}, center_mm=100.0)
    assert geometry.bar_positions({1: (0.0, 20.0)}) == {0: pytest.approx(90.0),
                                                        1: pytest.approx(150.0)}


def test_one_bar_row_moves_only_its_bar(mixed: Any) -> None:
    """A row with only a left bar commands that bar alone."""
    assert set(mixed.bar_positions({2: (25.0, 210.0)})) == {20}


@pytest.mark.parametrize("slit", [(-100.0, 40.0), (0.0, 20.0)])
def test_slit_needing_a_missing_right_bar_is_rejected(mixed: Any,
                                                      slit: tuple[float, float]) -> None:
    """Row 2 has no right bar, so its slit must end at the right end of the opening."""
    with pytest.raises(ValueError, match="no right bar"):
        mixed.bar_positions({2: slit})


def test_slit_needing_a_missing_left_bar_is_rejected(mixed: Any) -> None:
    """Row 3 has no left bar, so its slit must start at the left end of the opening."""
    with pytest.raises(ValueError, match="no left bar"):
        mixed.bar_positions({3: (70.0, 20.0)})


@pytest.mark.parametrize("slit", [(-125.0, 20.0), (125.0, 20.0), (-30.0, -1.0)])
def test_slit_outside_the_opening_is_rejected(mixed: Any, slit: tuple[float, float]) -> None:
    """Edges past the opening and negative widths never reach a bar."""
    with pytest.raises(ValueError):
        mixed.bar_positions({1: slit})


def test_unplaced_row_is_rejected(mixed: Any) -> None:
    """A row without bars cannot hold a slit."""
    with pytest.raises(ValueError, match="no bar placed"):
        mixed.bar_positions({9: (0.0, 20.0)})


def test_pair_without_bars_is_rejected() -> None:
    """A pair needs at least one bar."""
    with pytest.raises(ValueError):
        BarPair(1)


def test_hardware_limits_follow_the_placement() -> None:
    """Every placed bar travels from 0, fully open, to the opening's width as it closes."""
    hardware = yaml.safe_load((CONFIG.parent / "csu_hardware.yaml").read_text(encoding="utf-8"))
    limits = {f"{axis['name']}": axis.get("limits", {}) for axis in hardware["topology"]["axes"]}
    for number, placed in shipped().bars.items():
        bounds = sorted((0.0, placed.direction * OPENING))
        travel = limits[f"CSU-{number}"]
        assert [travel["min_position"], travel["max_position"]] == bounds, f"CSU-{number}"


def test_slit_narrower_than_the_minimum_is_rejected(mixed: Any) -> None:
    """A full pair never closes below the minimum width; a one-bar row has no minimum."""
    with pytest.raises(ValueError, match="minimum"):
        mixed.bar_positions({1: (0.0, 0.2)})
    assert mixed.bar_positions({1: (0.0, 0.5)})
