"""CSU slit geometry: rows of bar pairs, and conversion between slits and bar positions.

A slit is ``(x, width)`` in mm, ``x`` being its center measured from the CSU
center, as the slitmask GUI computes it. A pair is the left and right bar of one
row; with only one bar placed, the slit runs from that bar's edge to the far end
of the opening. A bar's position is its travel in mm from the edge it enters
from, negated for a reversed bar.
"""
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final

OPENING_MM: Final = 260.0
# Narrowest slit a bar pair may close to, so the two bars never touch
MIN_WIDTH_MM: Final = 0.5
# Slack when matching a one-bar pair's slit edge to the end of the opening
EDGE_TOLERANCE_MM: Final = 1e-6

Slits = Mapping[int, tuple[float, float]]


class Side(StrEnum):
    """Side of the opening a bar enters from, as seen from the webcam."""

    LEFT = "left"
    RIGHT = "right"


@dataclass(frozen=True)
class Bar:
    """One placed bar: N of CSU-N, whether a positive move retracts it, and its zero offset."""

    number: int
    reversed: bool = False
    offset_mm: float = 0.0

    @property
    def direction(self) -> int:
        """Return -1 for a reversed bar, else 1."""
        return -1 if self.reversed else 1


@dataclass(frozen=True)
class BarPair:
    """The left and right bar of one row; either may be missing."""

    row: int
    left: Bar | None = None
    right: Bar | None = None

    def __post_init__(self) -> None:
        if self.left is None and self.right is None:
            raise ValueError(f"row {self.row} needs at least one bar")


@dataclass(frozen=True)
class SlitGeometry:
    """The CSU's rows and the conversions between slits and bar positions."""

    rows: int
    pairs: Mapping[int, BarPair]
    opening_mm: float = OPENING_MM
    center_mm: float = OPENING_MM / 2
    min_width_mm: float = MIN_WIDTH_MM
    bars: Mapping[int, Bar] = field(init=False)

    def __post_init__(self) -> None:
        bars = {placed.number: placed for pair in self.pairs.values()
                for placed in (pair.left, pair.right) if placed is not None}
        object.__setattr__(self, "bars", bars)

    @classmethod
    def from_placement(cls, placement: Mapping[str, Any], opening_mm: float = OPENING_MM,
                       center_mm: float | None = None,
                       min_width_mm: float = MIN_WIDTH_MM) -> "SlitGeometry":
        """Build the pairs from a placement config: each bar's side, row and positive direction.

        A bar whose positive move takes it towards its own side is reversed, so
        either way a larger travel closes the slit.
        """
        rows = int(placement.get("rows", 12))
        slots: dict[int, dict[Side, Bar]] = {}
        for name, slot in (placement.get("bars") or {}).items():
            side, row, plus = Side(slot["side"]), int(slot["row"]), Side(slot["plus"])
            if not 1 <= row <= rows:
                raise ValueError(f"placement: {name} row {row} is outside 1..{rows}")
            if side in slots.setdefault(row, {}):
                raise ValueError(f"placement: {name} and CSU-{slots[row][side].number} both sit "
                                 f"{side} row {row}")
            slots[row][side] = Bar(int(str(name).rsplit("-", 1)[1]), reversed=plus == side)
        pairs = {row: BarPair(row, bars.get(Side.LEFT), bars.get(Side.RIGHT))
                 for row, bars in sorted(slots.items())}
        center = opening_mm / 2 if center_mm is None else center_mm
        return cls(rows, pairs, opening_mm, center, min_width_mm)

    def validate(self, slits: Slits) -> None:
        """Raise ValueError if any slit cannot be formed by its row's placed bars."""
        for row, (x, width) in slits.items():
            if row not in self.pairs:
                raise ValueError(f"row {row} has no bar placed")
            if width < 0:
                raise ValueError(f"row {row}: width {width:g} mm is negative")
            left, right = self._edges(x, width)
            if left < -EDGE_TOLERANCE_MM or right > self.opening_mm + EDGE_TOLERANCE_MM:
                raise ValueError(f"row {row}: a {width:g} mm slit at {x:g} mm leaves the opening")
            pair = self.pairs[row]
            if pair.left and pair.right and width < self.min_width_mm:
                raise ValueError(f"row {row}: width {width:g} mm is below the "
                                 f"{self.min_width_mm:g} mm minimum")
            if pair.left is None and abs(left) > EDGE_TOLERANCE_MM:
                raise ValueError(f"row {row} has no left bar, so its slit must start at "
                                 f"{-self.center_mm:g} mm")
            if pair.right is None and abs(right - self.opening_mm) > EDGE_TOLERANCE_MM:
                raise ValueError(f"row {row} has no right bar, so its slit must end at "
                                 f"{self.opening_mm - self.center_mm:g} mm")

    def bar_positions(self, slits: Slits) -> dict[int, float]:
        """Return each placed bar's position in mm for the slits, validating them first."""
        self.validate(slits)
        positions = {}
        for row, (x, width) in slits.items():
            pair = self.pairs[row]
            left, right = self._edges(x, width)
            if pair.left is not None:
                positions[pair.left.number] = pair.left.direction * (left - pair.left.offset_mm)
            if pair.right is not None:
                travel = self.opening_mm - right - pair.right.offset_mm
                positions[pair.right.number] = pair.right.direction * travel
        return positions

    def slits(self, positions: Mapping[int, float]) -> dict[int, tuple[float, float]]:
        """Return each row's slit from its bars' positions, skipping a row with a bar unread."""
        slits = {}
        for row, pair in self.pairs.items():
            try:
                left = 0.0 if pair.left is None else (
                    pair.left.direction * positions[pair.left.number] + pair.left.offset_mm)
                right = self.opening_mm if pair.right is None else (
                    self.opening_mm - pair.right.direction * positions[pair.right.number]
                    - pair.right.offset_mm)
            except KeyError:
                continue
            slits[row] = ((left + right) / 2 - self.center_mm, right - left)
        return slits

    def _edges(self, x: float, width: float) -> tuple[float, float]:
        """Return a slit's left and right edge in opening coordinates, 0 at the left end."""
        center = self.center_mm + x
        return center - width / 2, center + width / 2
