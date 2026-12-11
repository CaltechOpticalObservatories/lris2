import logging

import numpy as np
from PyQt6.QtWidgets import QWidget, QHBoxLayout
from PyQt6.QtCore import pyqtSlot
from matplotlib.backends.backend_qtagg import FigureCanvas
from matplotlib.figure import Figure
import matplotlib.patches as patches

logger = logging.getLogger(__name__)
UNAVAILABLE = "Sky image unavailable"


class MplCanvas(FigureCanvas):
    def __init__(self, parent=None, width=5, height=4, dpi=100):
        fig = Figure(figsize=(width, height), dpi=dpi)
        self.axes = fig.add_subplot(111)
        super().__init__(fig)


class SkyImageView(QWidget):
    def __init__(self):
        super().__init__()

        # Create the Matplotlib canvas
        self.canvas = MplCanvas(self, width=5, height=4, dpi=100)
        self.canvas.figure.set_facecolor('none')
        self.message = ""
        self._show_message("Run Mask Generation to update Skyview")

        layout = QHBoxLayout()
        layout.setSpacing(0)
        layout.setContentsMargins(1,0,1,0)
        layout.addWidget(self.canvas)

        self.setLayout(layout)
        self.resize(self.sizeHint())

    def update_image(self,slitmask):
        """Fetch the DSS image around the mask; say so if it can't be fetched (e.g. no network)."""
        try:
            data = slitmask.generate_skyview()
        except Exception:  # network and archive errors come in many types; none should crash the GUI
            logger.warning("sky view: could not fetch the sky image", exc_info=True)
            self._show_message(UNAVAILABLE)
            return
        self.show_image(data)

    def _show_message(self, text):
        """Replace the image with a line of grey text."""
        self.message = text
        self.canvas.axes.clear()
        self.canvas.axes.axis('off')
        self.canvas.axes.text(
            0.5, 0.5, text,
            horizontalalignment='center',
            verticalalignment='center',
            transform=self.canvas.axes.transAxes,
            fontsize=14,
            color='grey'
        )
        self.canvas.draw()

    pyqtSlot(np.ndarray)
    def show_image(self, data: np.ndarray):

        self.message = ""
        # Clear previous plot
        self.canvas.axes.clear()
        self.canvas.axes.imshow(data, origin='lower', cmap='gray')
        # self.canvas.axes.set_title("Sky Image (DSS2 Red)")

        self.canvas.axes.axis('off')
        #The image is 900 px by 1000 px which I have no clue if that is good but it is what it is right now
        fig_size_inches = self.canvas.figure.get_size_inches()
        dpi = self.canvas.figure.dpi

        width_pixels = fig_size_inches[0] * dpi
        height_pixels = fig_size_inches[1] * dpi

        rect = patches.Rectangle(
            (900/4, 0),         # bottom-left corner (x, y)
            900/2, 1000,          # width, height
            linewidth=4,
            edgecolor='green',
            facecolor='none',
            alpha=0.4         # transparency
        )
        self.canvas.axes.add_patch(rect)
        self.canvas.figure.tight_layout(pad=0)
        self.canvas.draw()
