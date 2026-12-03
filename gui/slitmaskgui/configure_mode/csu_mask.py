"""Turn a slitmask configuration into the mask the csu daemon takes.

The daemon wants ``{row: [x mm from the CSU center, width mm]}`` with ``row`` the
GUI's ``bar_id + 1``. It checks every slit itself; this only converts units, keeps
the rows the CSU has bars on, and opens one-bar rows to the far end of the
opening, since a row with a single bar can only set one edge.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from slitmaskgui.backend.projection import arcsec_to_mm

# Must match geometry in config/csu/csu.yaml; the daemon refuses a mask that disagrees
OPENING_MM: Final = 260.0
CENTER_MM: Final = 130.0


@dataclass
class MaskPlan:
    """The mask to send and what was left out or changed to make it."""

    mask: dict[str, list[float]] = field(default_factory=dict)
    dropped: list[int] = field(default_factory=list)  # rows the CSU has no bar on
    reshaped: list[int] = field(default_factory=list)  # one-bar rows opened to the far end
    problems: list[str] = field(default_factory=list)  # slits that could not be read

    def summary(self) -> str:
        """Describe the plan for the confirmation dialog."""
        lines = [f"Row {row}: x {x:+.3f} mm, width {width:.3f} mm"
                 for row, (x, width) in sorted(self.mask.items(), key=lambda item: int(item[0]))]
        if self.reshaped:
            lines.append("Open to the far end (one bar on the row): "
                         + ", ".join(map(str, self.reshaped)))
        if self.dropped:
            lines.append("Not sent, no bar on the CSU row: " + ", ".join(map(str, self.dropped)))
        lines.extend(self.problems)
        return "\n".join(lines)


def build_mask(slits: Iterable[Mapping[str, Any]],
               placed: Mapping[int, Mapping[str, Any]]) -> MaskPlan:
    """Build the daemon mask from the GUI's slits and the rows the daemon reports as placed.

    ``slits`` are the mask configuration's entries (``bar_id``, ``x_mm``, ``slit_width``
    in arcsec); ``placed`` is the daemon's ``status``, keyed by row, with ``left`` and
    ``right`` set to None where no bar sits.
    """
    plan = MaskPlan()
    for slit in slits:
        try:
            row = int(slit["bar_id"]) + 1
            x = float(slit["x_mm"])
            width = arcsec_to_mm(float(slit["slit_width"]))
        except (KeyError, TypeError, ValueError) as error:
            plan.problems.append(f"Skipped a slit that could not be read: {error!r}")
            continue
        if str(row) in plan.mask or row in plan.dropped:
            continue  # a long slit repeats its star on each row; the first entry stands
        bars = placed.get(row)
        if bars is None:
            plan.dropped.append(row)
            continue
        left, right = CENTER_MM + x - width / 2, CENTER_MM + x + width / 2
        if bars.get("left") is None:
            left = 0.0
        if bars.get("right") is None:
            right = OPENING_MM
        if bars.get("left") is None or bars.get("right") is None:
            plan.reshaped.append(row)
        plan.mask[str(row)] = [round((left + right) / 2 - CENTER_MM, 4), round(right - left, 4)]
    plan.dropped.sort()
    plan.reshaped.sort()
    return plan
