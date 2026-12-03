"""Configuration mode: send the selected mask to the CSU through the ``lris2.csu`` daemon.

Every daemon call runs off the GUI thread: commands and polls on one worker
thread, and Stop on its own pool so it never waits behind them. The daemon
checks each mask and refuses one it can't make; its reason is shown as given.
"""
from __future__ import annotations

import logging
from typing import Any, Final

from PyQt6.QtCore import QObject, QRunnable, QSize, QThread, QThreadPool, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QApplication, QGroupBox, QLabel, QMessageBox, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from slitmaskgui.configure_mode.csu_link import CsuError, CsuLink
from slitmaskgui.configure_mode.csu_mask import build_mask
from slitmaskgui.mask_widgets.mask_objects import ErrorWidget

logger = logging.getLogger(__name__)

# Poll fast while bars move so the display follows them, slowly otherwise
ACTIVE_POLL_MS: Final = 500
IDLE_POLL_MS: Final = 2000
ACTIVE_STATES: Final = frozenset({"busy", "moving", "homing"})

STATE_TEXT: Final = {
    "idle": "Idle",
    "uncalibrated": "Uncalibrated: reference each bar in the CSU demo (jog it open, then Set "
                    "position 0)",
    "busy": "Busy: moving to the last mask",
    "moving": "Moving",
    "homing": "Homing",
    "fault": "Fault",
    "unreachable": "Unreachable",
}


class CsuWorker(QObject):
    """Run csu daemon commands and polls on the worker thread."""

    polled = pyqtSignal(str, object, object)  # state, status by row (or None), lasterror
    unreachable = pyqtSignal(str)
    refused = pyqtSignal(str, str)  # command, the daemon's reason

    def __init__(self, link: CsuLink) -> None:
        super().__init__()
        self._link = link

    @pyqtSlot()
    def poll(self) -> None:
        """Read the daemon's state, and its rows unless it can't reach the bars."""
        try:
            state = self._link.state()
        except CsuError as error:
            self.unreachable.emit(str(error))
            return
        status = None
        if state != "unreachable":
            try:
                status = self._link.status()
            except CsuError as error:
                logger.warning("csu status unreadable: %s", error)
        lasterror = self._link.lasterror() if state == "fault" else None
        self.polled.emit(state, status, lasterror)

    @pyqtSlot(object)
    def send_mask(self, mask: dict[str, list[float]]) -> None:
        """Queue a mask move, then poll so the state shows it."""
        self._command("Configure", lambda: self._link.send_mask(mask))

    @pyqtSlot()
    def reset(self) -> None:
        """Clear latched faults, then poll."""
        self._command("Reset faults", self._link.reset)

    def _command(self, name: str, call: Any) -> None:
        try:
            call()
        except CsuError as error:
            self.refused.emit(name, str(error))
        self.poll()


class _StopSignals(QObject):
    done = pyqtSignal(str)  # empty when the stop was accepted, else why it failed


class _StopJob(QRunnable):
    """Send stop on its own thread, so it never queues behind the worker."""

    def __init__(self, link: CsuLink) -> None:
        super().__init__()
        self._link = link
        self.signals = _StopSignals()

    def run(self) -> None:
        try:
            self._link.stop()
        except CsuError as error:
            self.signals.done.emit(str(error) or "no reply")
            return
        self.signals.done.emit("")


class MaskControllerWidget(QWidget):  # pylint: disable=too-many-instance-attributes
    """Configure, Stop and Reset faults for the CSU, with the daemon's state."""

    request_poll = pyqtSignal()
    request_mask = pyqtSignal(object)
    request_reset = pyqtSignal()
    # Bar ids (row - 1) the CSU has bars on, or None while the daemon can't be reached
    rows_changed = pyqtSignal(object)

    def __init__(self, link: CsuLink | None = None) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

        self.link = link or CsuLink()
        self.slits: list[dict[str, Any]] = []
        self.placed: dict[int, dict[str, Any]] = {}
        self.state = "unreachable"
        self.slitmask_display: Any = None
        self._polling = False
        self._rows: frozenset[int] | None = None
        self._stops = QThreadPool()
        self._stop_jobs: set[_StopJob] = set()
        self.error_widget: ErrorWidget | None = None

        self.peer_label = QLabel(f"Daemon: {self.link.peer}")
        self.state_label = QLabel(STATE_TEXT["unreachable"])
        self.state_label.setWordWrap(True)
        self.configure_button = QPushButton("Configure")
        self.stop_button = QPushButton("Stop")
        self.reset_button = QPushButton("Reset faults")
        self.refresh_button = QPushButton("Refresh")

        self.configure_button.clicked.connect(self.configure_slits)
        self.stop_button.clicked.connect(self.stop_bars)
        self.reset_button.clicked.connect(self.reset_faults)
        self.refresh_button.clicked.connect(self.poll_now)

        self._thread = QThread(self)
        self.worker = CsuWorker(self.link)
        self.worker.moveToThread(self._thread)
        self.request_poll.connect(self.worker.poll)
        self.request_mask.connect(self.worker.send_mask)
        self.request_reset.connect(self.worker.reset)
        self.worker.polled.connect(self.handle_polled)
        self.worker.unreachable.connect(self.handle_unreachable)
        self.worker.refused.connect(self.handle_refused)
        self._thread.start()

        self.timer = QTimer(self)
        self.timer.setInterval(IDLE_POLL_MS)
        self.timer.timeout.connect(self.poll_now)

        group_box = QGroupBox("CONFIGURATION MODE")
        group_layout = QVBoxLayout()
        for widget in (self.peer_label, self.state_label, self.configure_button,
                       self.stop_button, self.reset_button, self.refresh_button):
            group_layout.addWidget(widget)
        group_layout.addStretch(40)
        group_box.setLayout(group_layout)
        main_layout = QVBoxLayout()
        main_layout.setContentsMargins(9, 4, 9, 9)
        main_layout.addWidget(group_box)
        self.setLayout(main_layout)

        self._update_buttons()
        # The worker thread must end before Qt tears the widget down
        QApplication.instance().aboutToQuit.connect(self.shutdown)

    def sizeHint(self) -> QSize:  # pylint: disable=invalid-name
        return QSize(300, 400)

    def connect_controller_with_slitmask_display(self, slitmask_display: Any) -> None:
        """Show the daemon's rows on the CSU display."""
        self.slitmask_display = slitmask_display

    @pyqtSlot(object)
    def define_slits(self, slits: Any) -> None:
        """Take the selected mask configuration's slits, for the next Configure."""
        self.slits = list(slits) if slits else []

    def start_polling(self) -> None:
        """Poll the daemon from now on, slowly while idle, so mask generation knows its rows.

        The first poll connects to the broker, on the worker thread.
        """
        self.timer.start()
        self.poll_now()

    def showEvent(self, event: Any) -> None:  # pylint: disable=invalid-name
        """Refresh as soon as configuration mode is shown."""
        super().showEvent(event)
        self.poll_now()

    def poll_now(self) -> None:
        """Ask the worker for the daemon's state, unless a poll is already out."""
        if not self._polling:
            self._polling = True
            self.request_poll.emit()

    @pyqtSlot(str, object, object)
    def handle_polled(self, state: str, status: Any, lasterror: Any) -> None:
        self._polling = False
        self.state = state
        if status is not None:
            self.placed = status
            self._set_rows(frozenset(row - 1 for row in status))
            if self.slitmask_display is not None:
                self.slitmask_display.show_status(status)
        text = STATE_TEXT.get(state, state)
        if state == "fault":
            text += f": {lasterror or 'see the csu daemon log'}. Reset faults to clear it."
        self.state_label.setText(text)
        self.timer.setInterval(ACTIVE_POLL_MS if state in ACTIVE_STATES else IDLE_POLL_MS)
        self._update_buttons()

    @pyqtSlot(str)
    def handle_unreachable(self, reason: str) -> None:
        self._polling = False
        self.state = "unreachable"
        self._set_rows(None)
        self.state_label.setText(f"{STATE_TEXT['unreachable']}: {reason}")
        self.timer.setInterval(IDLE_POLL_MS)
        self._update_buttons()

    @pyqtSlot(str, str)
    def handle_refused(self, command: str, reason: str) -> None:
        self.show_error(f"{command} refused by {self.link.peer}:\n{reason}")

    def configure_slits(self) -> None:
        """Confirm the mask, then send it."""
        if not self.slits:
            self.show_error("Generate or select a mask configuration before configuring the CSU")
            return
        plan = build_mask(self.slits, self.placed)
        if not plan.mask:
            self.show_error("No slit of this mask falls on a CSU row with bars.\n\n"
                            + plan.summary())
            return
        if self.confirm("Move the CSU bars to this mask?", plan.summary()):
            self.request_mask.emit(plan.mask)

    def stop_bars(self) -> None:
        """Stop every bar now, whatever the worker is doing."""
        job = _StopJob(self.link)
        self._stop_jobs.add(job)
        job.signals.done.connect(lambda reason, job=job: self._stopped(job, reason))
        self.state_label.setText("Stopping…")
        self._stops.start(job)

    def reset_faults(self) -> None:
        if self.confirm("Clear the latched fault of every faulted bar?"):
            self.request_reset.emit()

    def _stopped(self, job: _StopJob, reason: str) -> None:
        self._stop_jobs.discard(job)
        if reason:
            self.show_error(f"Stop failed: {reason}\nUse the CSU demo or the PLC to stop the bars.")
        self.poll_now()

    def _set_rows(self, rows: frozenset[int] | None) -> None:
        if rows != self._rows:
            self._rows = rows
            self.rows_changed.emit(rows)

    def _update_buttons(self) -> None:
        self.configure_button.setEnabled(self.state == "idle")
        self.reset_button.setEnabled(self.state == "fault")
        self.stop_button.setEnabled(True)

    def confirm(self, question: str, details: str = "") -> bool:
        """Ask before moving hardware; tests replace this."""
        box = QMessageBox(QMessageBox.Icon.Question, "Confirm", question,
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        if details:
            box.setInformativeText(details)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def show_error(self, text: str) -> None:
        """Show an error without blocking; tests replace this."""
        logger.warning(text)
        self.error_widget = ErrorWidget(text)
        self.error_widget.show()

    def shutdown(self) -> None:
        """Stop polling and the worker thread."""
        self.timer.stop()
        self._thread.quit()
        self._thread.wait(5 * 1000)
        self._stops.waitForDone(5 * 1000)
