
from slitmaskgui.backend.input_targets import TargetList
from slitmaskgui.backend.star_list import StarList
from slitmaskgui.mask_widgets.mask_objects import ErrorWidget
import re
import logging
import numpy as np
from PyQt6.QtCore import pyqtSignal, Qt, QSize, QThread
from PyQt6.QtWidgets import (
    QFileDialog,
    QVBoxLayout,
    QWidget,
    QPushButton,
    QLineEdit,
    QFormLayout,
    QGroupBox,
    QSizePolicy,
    QHBoxLayout,
    QLabel,
    QCheckBox,
    QDialog,
    
)

#need to add another class to load parameters from a text file
logger = logging.getLogger(__name__)





class MaskGenWidget(QWidget):
    change_data = pyqtSignal(list)
    change_slit_image = pyqtSignal(dict)
    change_row_widget = pyqtSignal(list)
    send_mask_config = pyqtSignal(list)
    change_mask_name = pyqtSignal(np.ndarray)
    change_wavelength_data = pyqtSignal(list)
    update_image = pyqtSignal(np.ndarray) #will change type later
    def __init__(self):
        super().__init__()

        self.setSizePolicy(
            QSizePolicy.Policy.Preferred,
            QSizePolicy.Policy.Expanding
        )
        logger.info("mask_gen_widget: doing definitions")

        import_target_list_button = QPushButton(text = "Import Target List")
        self.name_of_mask = QLineEdit("untitled")
        self.center_of_mask = QLineEdit("00 00 00.00 +00 00 00.00")
        self.slit_width = QLineEdit("0.7")
        self.use_center_of_priority = QCheckBox("Use Center of Priority")
        # Bar ids (0..71) the CSU has bars on; None uses all 72 rows
        self.available_bars = None
        self.rows_label = QLabel()
        self.rows_label.setWordWrap(True)
        self.set_available_rows(None)
        run_button = QPushButton(text="Run")

        #worry about the formatting of center_of_mask later

        logger.info("mask_gen_widget: doing connections")
        import_target_list_button.clicked.connect(self.starlist_file_button_clicked)
        run_button.clicked.connect(self.run_button)

        logger.info("mask_gen_widget: defining the layout")
        group_box = QGroupBox("MASK GENERATION")
        main_layout = QVBoxLayout()
        secondary_layout = QFormLayout() #above import targets
        below_form_layout = QFormLayout() #below imput targets
        below_layout = QHBoxLayout() # displayed below import targets
        unit_layout = QVBoxLayout()
        group_layout = QVBoxLayout()
        group_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        import_target_list_button_layout = QVBoxLayout()
        run_button_layout = QVBoxLayout()

        secondary_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        below_form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)


        self.name_of_mask.setAlignment(Qt.AlignmentFlag.AlignTop)
        import_target_list_button.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        import_target_list_button.setLayout(import_target_list_button_layout)
        run_button.setSizePolicy(QSizePolicy.Policy.MinimumExpanding, QSizePolicy.Policy.Fixed)
        run_button.setLayout(run_button_layout)

        secondary_layout.addRow("Mask Name:",self.name_of_mask)
        below_form_layout.addRow("Slit Width:",self.slit_width)
        below_form_layout.addRow("Center Ra/Dec:", self.center_of_mask)
        unit_layout.addWidget(QLabel("arcsec")) #units for slit width
        unit_layout.addWidget(QLabel("h m s ° ' \"")) #units for center of mask
        
        below_layout.addLayout(below_form_layout)
        below_layout.addLayout(unit_layout)
        group_layout.addLayout(secondary_layout)

        group_layout.addWidget(import_target_list_button)
        group_layout.addLayout(below_layout)
        group_layout.addWidget(self.use_center_of_priority)
        group_layout.addWidget(self.rows_label)
        group_layout.addStretch(40)
        group_layout.addWidget(run_button)
        group_box.setLayout(group_layout)

        
        main_layout.setContentsMargins(9,4,9,9)
        main_layout.addWidget(group_box)

        self.setLayout(main_layout)
    
    def sizeHint(self):
        return QSize(300,400)
        

    def starlist_file_button_clicked(self):
        logger.info("mask_gen_widget: starlist file button was clicked")
        text_file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select a File",
            "",
            "All files (*)" 
        )

        if text_file_path: 
            logger.info(f"mask_gen_widget: file selected, file path: {text_file_path}")
            self.star_file_path = text_file_path

    def run_button(self):
        #this right now will generate a starlist depending on center to speed up testing
        #path_to_file = "/Users/austinbowman/lris2/gaia_starlist.txt"


        logger.info("mask_gen_widget: run button clicked")
        center = re.match(r"(?P<Ra>\d{2} \d{2} \d{2}\.\d{2}(?:\.\d+)?) (?P<Dec>[\+|\-]\d{2} \d{2} \d{2}(?:\.\d+)?)",self.center_of_mask.text())
        ra = center.group("Ra")
        dec = center.group("Dec")
        center = center.group(0)
        width = self.slit_width.text()
        mask_name = self.name_of_mask.text()
        pa = 0
        

        logger.info("mask_gen_widget: running mask gen")
        try:
            target_list = TargetList(self.star_file_path)
        except:
            logger.info("maks_gen_widget: run button was clicked by no file selected")
            self.starlist_file_button_clicked()
            target_list = TargetList(self.star_file_path)
        slit_mask = StarList(target_list.send_json(),ra,dec,slit_width=width,
                             use_center_of_priority=self.use_center_of_priority.isChecked(),
                             available_bars=self.available_bars)
        interactive_slit_mask = slit_mask.send_interactive_slit_list()

        if interactive_slit_mask:
            self.change_data.emit(slit_mask.send_target_list())
            self.change_row_widget.emit(slit_mask.send_row_widget_list())

            logger.info("mask_gen_widget: sending mask config to mask_configurations")
            self.send_mask_config.emit([mask_name,slit_mask.send_mask(mask_name=mask_name)]) #this is temporary I have no clue what I will actually send back (at le¡ast the format of it)
            self.change_wavelength_data.emit(slit_mask.send_list_for_wavelength())
        else:
            self.error_catching()

    def set_available_rows(self, bars):
        """Generate masks on these bar ids only (from the csu daemon); None for all 72 rows."""
        self.available_bars = None if bars is None else frozenset(bars)
        if self.available_bars is None:
            self.rows_label.setText("Rows: all 72 (CSU not connected)")
        else:
            rows = sorted(bar + 1 for bar in self.available_bars)
            self.rows_label.setText(f"Rows: {_ranges(rows)} ({len(rows)} on the CSU)")

    def error_catching(self):
        text = """The center you have selected is too far away from the list of stars. \nMaybe try selecting \"use center of priority\" or typing in a closer center"""
        if self.available_bars is not None:
            text += ("\n\nOnly the CSU's rows are used (" + self.rows_label.text()
                     + "), so stars must fall on those rows.")
        self.error_widget = ErrorWidget(text)
        self.error_widget.show()
        if self.error_widget.exec() == QDialog.DialogCode.Accepted:
            pass


def _ranges(rows):
    """Write sorted row numbers compactly, e.g. 1-5, 7-12."""
    spans = []
    for row in rows:
        if spans and row == spans[-1][1] + 1:
            spans[-1][1] = row
        else:
            spans.append([row, row])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in spans)
