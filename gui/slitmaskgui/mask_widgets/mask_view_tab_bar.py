# import logging
# import numpy as np
# from astroquery.gaia import Gaia
# from astropy.coordinates import SkyCoord
# import astropy.units as u
# from PyQt6.QtCore import Qt, pyqtSlot, pyqtSignal, QSize
# from PyQt6.QtGui import QBrush, QPen, QPainter, QColor, QFont, QTransform
# from slitmaskgui.mask_viewer import interactiveSlitMask, WavelengthView

from slitmaskgui.backend.spectral import GRISMS
from PyQt6.QtCore import pyqtSignal, Qt, QPoint, pyqtSlot
from PyQt6.QtWidgets import (
    QTabWidget,
    QComboBox,
    QLabel,
    QVBoxLayout,
    QWidget,
    QListView

)
class CustomComboBox(QComboBox):
    def __init__(self):
        super().__init__()
        self.passbands = {grism: passband for grism, (_, passband, _) in GRISMS.items()}  # nm
        self.addItems(label for label, _, _ in GRISMS.values())

    def showPopup(self):
        popup = self.view().window()
        if popup.isVisible():
            popup.hide() 

        super().showPopup()

        pos = self.mapToGlobal(QPoint(0, self.height()))
        popup.move(pos)
        popup.show()
    
    
    def return_passband_from_index(self,index) -> tuple:
        keys = list(self.passbands.keys())
        key = keys[index]
        return self.passbands[key]

class TabBar(QTabWidget):
    waveview_change = pyqtSignal(int)
    def __init__(self,slitmask_layout,waveview,skyview):
        super().__init__()
        self.wavelength_view = waveview
        self.interactive_slit_mask = slitmask_layout.itemAt(0).widget()
        self.slit_mask = QWidget()
        self.slit_mask.setLayout(slitmask_layout)
        self.sky_view = skyview

        self.combobox = CustomComboBox()

        self.addTab(self.slit_mask,"Slit Mask")
        self.addTab(self.wavelength_view,"Spectral View")
        self.addTab(self.sky_view,"Sky View")

        self.setCornerWidget(self.combobox)
        self.combobox.hide()

        self.tabBar().currentChanged.connect(self.wavetab_selected)
        self.combobox.currentIndexChanged.connect(self.send_to_view)

    
    def wavetab_selected(self,selected):
        if selected == 1: #there are 3 tabs, Spectral view is the second tab so this would show combo box if spectral tab selected
            self.combobox.show()
        else:
            self.combobox.hide()
    
    def send_to_view(self,index):
        # I might make it so that I emit the index and a code so like Red low red is red low res red end grism as well as index
        passband = self.combobox.return_passband_from_index(index)
        key_list = list(self.combobox.passbands.keys())
        grism = key_list[index]
        self.wavelength_view.initialize_scene(passband=passband,which_grism=grism)
    
    pyqtSlot(list)
    def initialize_spectral_view(self, slit_positions):
        index = self.combobox.currentIndex()
        self.wavelength_view.get_slit_positions(slit_positions)
        self.send_to_view(index)


