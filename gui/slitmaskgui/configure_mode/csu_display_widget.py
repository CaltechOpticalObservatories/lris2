"""Configuration mode's picture of the CSU, drawn from the csu daemon's ``status``.

Each row the daemon reports gets its left and right bar, each reaching from its
end of the opening to its slit edge; a side with no bar placed stays empty.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from PyQt6.QtCore import QRectF
from PyQt6.QtGui import QBrush, QColor, QPen
from PyQt6.QtWidgets import QGraphicsRectItem, QGraphicsScene, QLabel, QVBoxLayout, QWidget

from slitmaskgui.configure_mode.csu_mask import CENTER_MM, OPENING_MM
from slitmaskgui.mask_widgets.mask_objects import CustomGraphicsView, get_theme

ROW_HEIGHT_MM: Final = 8.0  # drawn height of a row; the opening is drawn to scale across
ROWS: Final = 12


class CsuDisplauWidget(QWidget):
    """Draw every row's bars where the daemon reads them."""

    def __init__(self) -> None:
        super().__init__()
        self.title = QLabel("CSU: waiting for the csu daemon")
        self.scene = QGraphicsScene()
        self.bars: dict[tuple[int, str], QGraphicsRectItem] = {}
        self.rows = ROWS
        self._draw_frame()
        self.view = CustomGraphicsView(self.scene)

        layout = QVBoxLayout()
        layout.addWidget(self.title)
        layout.addWidget(self.view)
        layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(layout)

    def show_status(self, status: Mapping[int, Mapping[str, Any]]) -> None:
        """Move each bar to the edge of its row's slit; hide bars of rows not read."""
        if status and max(status) > self.rows:
            self.rows = max(status)
            self._draw_frame()
        seen = set()
        for row, fields in status.items():
            x, width = fields.get("x"), fields.get("width")
            for side in ("left", "right"):
                if fields.get(side) is None or x is None or width is None:
                    continue
                seen.add((row, side))
                self._bar(row, side).setRect(self._bar_rect(row, side, x, width))
        for key, bar in self.bars.items():
            bar.setVisible(key in seen)
        self.title.setText(f"CSU: {len(status)} rows with bars")

    def _bar_rect(self, row: int, side: str, x: float, width: float) -> QRectF:
        top = (row - 1) * ROW_HEIGHT_MM
        if side == "left":
            return QRectF(0.0, top, max(CENTER_MM + x - width / 2, 0.0), ROW_HEIGHT_MM)
        edge = min(CENTER_MM + x + width / 2, OPENING_MM)
        return QRectF(edge, top, OPENING_MM - edge, ROW_HEIGHT_MM)

    def _bar(self, row: int, side: str) -> QGraphicsRectItem:
        if (row, side) not in self.bars:
            theme = get_theme()
            bar = QGraphicsRectItem()
            bar.setBrush(QBrush(QColor.fromString(theme["overlay_2"])))
            bar.setPen(QPen(QColor.fromString(theme["overlay_0"]), 0))
            self.scene.addItem(bar)
            self.bars[(row, side)] = bar
        return self.bars[(row, side)]

    def _draw_frame(self) -> None:
        """Outline the opening, rows tall."""
        for item in [item for item in self.scene.items() if item not in self.bars.values()]:
            self.scene.removeItem(item)
        frame = QGraphicsRectItem(0.0, 0.0, OPENING_MM, self.rows * ROW_HEIGHT_MM)
        frame.setPen(QPen(QColor.fromString(get_theme()["green"]), 1))
        self.scene.addItem(frame)
        self.scene.setSceneRect(frame.rect())
