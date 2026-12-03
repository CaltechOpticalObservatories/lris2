"""
This is the interactive slit mask feature. It will interact with the bar table on the left.
when you click the bar on the left then the image will display which row that is
additionally It will also interact with the target list
it will display where the slit is place and what stars will be shown
"""

from slitmaskgui.mask_widgets.mask_objects import *
from itertools import groupby
import logging
import numpy as np
from PyQt6.QtCore import Qt, pyqtSlot, pyqtSignal, QSize
from PyQt6.QtWidgets import (
    QVBoxLayout,
    QHBoxLayout,
    QWidget,
    QLabel,
    QGraphicsScene,
    QGraphicsRectItem,
    QGraphicsItemGroup,
)

#will have another thing that will dispaly all the stars in the sky at the time
PLATE_SCALE = 0.7272 #(mm/arcsecond) on the sky
CSU_HEIGHT = PLATE_SCALE*60*10 #height of csu in mm (height is 10 arcmin)
CSU_WIDTH = PLATE_SCALE*60*5 #width of the csu in mm (widgth is 5 arcmin)
MM_TO_PIXEL = 1 #this is a mm to pixel ratio, it is currently just made up

logger = logging.getLogger(__name__)


class interactiveSlitMask(QWidget):
    """ interactive slit mask is a display widget
    with the ability to update objects in its display
    depending on outside signals.

    It draws one row per bar pair in ``bar_ids`` (all 72 unless set_rows narrows it to
    the rows the CSU has bars on), stacked top to bottom. Rows are told apart by bar
    id, never by where they sit in the scene. """

    row_selected = pyqtSignal(int,name="row selected")
    select_star = pyqtSignal(str)
    new_slit_positions = pyqtSignal(list)

    def __init__(self):
        super().__init__()

        logger.info("slit_view: doing definitions")
        self.scene_width = (CSU_WIDTH+CSU_WIDTH/1.25) * MM_TO_PIXEL
        self.bar_height = CSU_HEIGHT/72
        self.scene = QGraphicsScene(0,0,self.scene_width,CSU_HEIGHT * MM_TO_PIXEL)

        self.mask_name_title = QLabel(f'MASK NAME: None')
        self.center_title = QLabel(f'CENTER: None')
        self.pa_title = QLabel(f'PA: None')

        self.bar_ids = list(range(72))
        self.all_bars = []
        self.all_slits = []
        self._positions = {}  # the last slits shown, {bar_id: (x_mm, name)}

        self.view = CustomGraphicsView(self.scene)
        self.view.setContentsMargins(0,0,0,0)
        self._build_rows()

        logger.info("slit_view: establishing connections")
        self.connect_signalers()

        logger.info("slit_view: defining layout")
        top_layout = QHBoxLayout()
        main_layout = QVBoxLayout()

        top_layout.addWidget(self.mask_name_title,alignment=Qt.AlignmentFlag.AlignHCenter)
        top_layout.addWidget(self.center_title,alignment=Qt.AlignmentFlag.AlignHCenter)
        top_layout.addWidget(self.pa_title,alignment=Qt.AlignmentFlag.AlignHCenter)
        main_layout.addLayout(top_layout)
        main_layout.setSpacing(0)
        main_layout.setContentsMargins(0,0,0,0)
        main_layout.addWidget(self.view)

        self.setLayout(main_layout)
    def sizeHint(self):
        return QSize(550,620)

    def set_rows(self, bars):
        """Draw only these bar ids (the CSU's rows), or all 72 for None."""
        bar_ids = list(range(72)) if bars is None else sorted(int(bar) for bar in bars)
        if bar_ids == self.bar_ids:
            return
        self.bar_ids = bar_ids
        self.disconnect_signalers()
        self._build_rows()
        self.connect_signalers()
        self._show_slits(self._positions)
        if self._positions:
            self.emit_slit_positions(self.all_slits)  # the spectral view follows the new rows

    def _build_rows(self):
        """Lay out a bar and an empty slit for each row, and the field of view around them."""
        self.scene.clear()  # deletes the old bars and slits
        self.all_bars, self.all_slits = [], []
        for index, bar_id in enumerate(self.bar_ids):
            y = index * self.bar_height
            self.scene.addItem(interactiveBars(0, y, this_id=bar_id, bar_width=self.bar_height,
                                               bar_length=self.scene_width))
        height = max(len(self.bar_ids), 1) * self.bar_height
        fov = FieldOfView(height=height, x=0, y=0)
        fov.setPos((self.scene_width - fov.boundingRect().width()) / 2, 0)
        self.scene.addItem(fov)
        self.scene.setSceneRect(self.scene.itemsBoundingRect())
        self.update_list_of_all_bars_in_scene()
        self._show_slits({})
        self.view.fitInView(self.scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)

    def connect_signalers(self):
        self.scene.selectionChanged.connect(self.row_is_selected)
        self.scene.selectionChanged.connect(self.get_star_name_from_row)

    def disconnect_signalers(self):
        try:
            self.scene.selectionChanged.disconnect(self.row_is_selected)
            self.scene.selectionChanged.disconnect(self.get_star_name_from_row)
        except TypeError:
            logger.info('Slitmask View: \'disconnect_signalers\' failed')

    def _bar(self, bar_id):
        return next((bar for bar in self.all_bars if bar.check_id() == bar_id), None)

    @pyqtSlot(int,name="row selected")
    def select_corresponding_row(self,row):
        logger.info("slit_view: method select_correspond_row called")
        self.scene.clearSelection()
        bar = self._bar(row)
        if bar is not None:
            self.row_num = row
            bar.setSelected(True)

    @pyqtSlot(str)
    def get_row_from_star_name(self,name):
        logger.info("slit_view: method get_row_from_star_name called")
        self.scene.clearSelection()
        for slit in self.all_slits:
            if slit.get_star_name() == name:
                bar = self._bar(slit.get_bar_id())
                if bar is not None:
                    bar.setSelected(True)
                return

    def get_star_name_from_row(self):
        row_selected = [x.check_id() for x in self.scene.selectedItems()]
        selected_star = [item.get_star_name() for item in self.all_slits
                         if item.get_bar_id() in row_selected]
        if selected_star:
            logger.info(f"slit_view: method get_star_name_from_row called, selected star: {selected_star[0]}")
            self.select_star.emit(selected_star[0])

    def row_is_selected(self):
        selected = self.scene.selectedItems()
        if selected:
            row_num = selected[0].check_id()
            logger.info(f"slit_view: method row_is_selected called, row_num: {row_num}")
            self.row_selected.emit(row_num)

    @pyqtSlot(dict,name="targets converted")
    def update_slit_and_star(self,pos):
        """Show a slit at each row's star; ``pos`` is {bar_id: (x_mm, name)}."""
        logger.info("Slitmask view: method update_slit_and_star called")
        self._positions = dict(pos)
        self._show_slits(self._positions)
        self.emit_slit_positions(self.all_slits)

    def _show_slits(self, pos):
        """Replace the slits: one per drawn row named in pos, or a NONE slit on every row if empty."""
        for slit in self.all_slits:
            self.scene.removeItem(slit)
        x_center = self.scene_width / 2
        for index, bar_id in enumerate(self.bar_ids):
            if pos and bar_id not in pos:
                continue
            x_pos, *name = pos[bar_id] if pos else (0.0, "NONE")
            self.scene.addItem(interactiveSlits(x_center + x_pos, index * self.bar_height,
                                                " ".join(name).strip(), bar_id=bar_id))
        self.update_list_of_all_slits_in_scene()

    @pyqtSlot(np.ndarray, name="update labels")
    def update_name_center_pa(self,info):
        mask_name, center, pa = info[0], info[1], info[2] #the format of info is [mask_name,center,pa]
        self.mask_name_title.setText(f'MASK NAME: {mask_name}')
        self.center_title.setText(f'CENTER: {center}')
        self.pa_title.setText(f'PA: {pa}')

    def emit_slit_positions(self,slits):
        slit_positions = [(slit.x(),slit.y(),slit.star_name) for slit in slits] #-(x_center-x.xpos) gets distance from center where left is negative
        self.new_slit_positions.emit(slit_positions)

    def update_list_of_all_bars_in_scene(self):
        self.all_bars = [
            item for item in reversed(self.scene.items())
            if isinstance(item, interactiveBars)
        ]

    def update_list_of_all_slits_in_scene(self):
        self.all_slits = [
            item for item in reversed(self.scene.items())
            if isinstance(item, interactiveSlits)
        ]


# Define the coordinates (RA, Dec) - replace with your values

