"""Configuration mode's controller, driven against a fake csu link."""
import threading

import pytest

from slitmaskgui.configure_mode.csu_display_widget import CsuDisplauWidget
from slitmaskgui.configure_mode.csu_link import CsuError
from slitmaskgui.configure_mode.mask_controller import MaskControllerWidget

STATUS = {
    1: {"x": 0.0, "width": 10.0, "left": {"bar": "CSU-10"}, "right": None},
    5: {"x": 2.0, "width": 4.0, "left": {"bar": "CSU-6"}, "right": {"bar": "CSU-18"}},
}


class FakeLink:
    peer = "lris2.csu"

    def __init__(self):
        self.state_value = "idle"
        self.masks = []
        self.stops = 0
        self.resets = 0
        self.refusal = None
        self.hold = None  # an Event send_mask waits on, to stand in for a slow daemon

    def state(self):
        return self.state_value

    def status(self):
        return STATUS

    def lasterror(self):
        return "csu-hardware refused CSU-6"

    def send_mask(self, mask):
        if self.hold is not None:
            self.hold.wait(5)
        if self.refusal:
            raise CsuError(self.refusal)
        self.masks.append(mask)

    def stop(self):
        self.stops += 1

    def reset(self):
        self.resets += 1


@pytest.fixture(name="link")
def link_fixture():
    return FakeLink()


@pytest.fixture(name="controller")
def controller_fixture(qtbot, link):
    widget = MaskControllerWidget(link)
    qtbot.addWidget(widget)
    widget.errors = []
    widget.questions = []
    widget.show_error = widget.errors.append
    widget.confirm = lambda question, details="": widget.questions.append(details) or True
    yield widget
    widget.shutdown()


def poll(qtbot, controller):
    with qtbot.waitSignal(controller.worker.polled, timeout=2000):
        controller.poll_now()


def test_configure_is_enabled_only_when_idle(controller):
    for state, enabled in (("busy", False), ("uncalibrated", False), ("fault", False),
                           ("idle", True)):
        controller.handle_polled(state, STATUS, None)
        assert controller.configure_button.isEnabled() is enabled
    assert controller.stop_button.isEnabled()


def test_fault_shows_the_reason_and_enables_reset(qtbot, controller, link):
    link.state_value = "fault"
    poll(qtbot, controller)
    assert controller.reset_button.isEnabled()
    assert "csu-hardware refused CSU-6" in controller.state_label.text()


def test_uncalibrated_points_at_the_csu_demo(qtbot, controller, link):
    link.state_value = "uncalibrated"
    poll(qtbot, controller)
    assert "CSU demo" in controller.state_label.text()


def test_unreachable_daemon_is_shown(qtbot, controller, link):
    def down():
        raise CsuError("cannot reach the broker: refused")
    link.state = down
    with qtbot.waitSignal(controller.worker.unreachable, timeout=2000):
        controller.poll_now()
    assert "cannot reach the broker" in controller.state_label.text()
    assert not controller.configure_button.isEnabled()


def test_configure_confirms_then_sends_the_placed_rows(qtbot, controller, link):
    poll(qtbot, controller)
    controller.define_slits([{"bar_id": 0, "x_mm": 1.0, "slit_width": 0.7},
                             {"bar_id": 4, "x_mm": 2.0, "slit_width": 0.7},
                             {"bar_id": 30, "x_mm": 0.0, "slit_width": 0.7}])
    controller.configure_button.click()
    qtbot.waitUntil(lambda: bool(link.masks), timeout=2000)
    assert set(link.masks[0]) == {"1", "5"}
    assert link.masks[0]["5"][1] == pytest.approx(0.509, abs=1e-3)
    details = controller.questions[0]
    assert "Not sent, no bar on the CSU row: 31" in details
    assert "Open to the far end (one bar on the row): 1" in details


def test_declining_the_confirmation_sends_nothing(qtbot, controller, link):
    poll(qtbot, controller)
    controller.confirm = lambda question, details="": False
    controller.define_slits([{"bar_id": 4, "x_mm": 2.0, "slit_width": 0.7}])
    controller.configure_slits()
    qtbot.wait(100)
    assert not link.masks


def test_configure_without_a_mask_says_so(controller):
    controller.define_slits(None)
    controller.configure_slits()
    assert "mask configuration" in controller.errors[0]


def test_a_refusal_is_shown_verbatim(qtbot, controller, link):
    poll(qtbot, controller)
    link.refusal = "row 5: a 300 mm slit at 0 mm leaves the opening"
    controller.define_slits([{"bar_id": 4, "x_mm": 2.0, "slit_width": 0.7}])
    with qtbot.waitSignal(controller.worker.refused, timeout=2000):
        controller.configure_slits()
    assert link.refusal in controller.errors[0]


def test_stop_goes_out_while_a_command_is_stuck(qtbot, controller, link):
    poll(qtbot, controller)
    link.hold = threading.Event()
    controller.define_slits([{"bar_id": 4, "x_mm": 2.0, "slit_width": 0.7}])
    controller.configure_slits()
    controller.stop_bars()
    qtbot.waitUntil(lambda: link.stops == 1, timeout=2000)
    assert not link.masks  # the worker is still stuck sending the mask
    link.hold.set()
    qtbot.waitUntil(lambda: bool(link.masks), timeout=2000)


def test_reset_is_confirmed_then_sent(qtbot, controller, link):
    controller.reset_faults()
    qtbot.waitUntil(lambda: link.resets == 1, timeout=2000)


def test_display_draws_bars_from_status(qtbot, controller):
    display = CsuDisplauWidget()
    qtbot.addWidget(display)
    controller.connect_controller_with_slitmask_display(display)
    controller.handle_polled("idle", STATUS, None)
    left = display.bars[(5, "left")].rect()
    right = display.bars[(5, "right")].rect()
    assert left.right() == pytest.approx(130.0 + 2.0 - 2.0)
    assert right.left() == pytest.approx(130.0 + 2.0 + 2.0)
    assert (1, "right") not in display.bars


def test_rows_on_the_csu_go_to_mask_generation(qtbot, controller, link):
    seen = []
    controller.rows_changed.connect(seen.append)
    controller.handle_polled("idle", STATUS, None)
    controller.handle_polled("idle", STATUS, None)  # unchanged rows aren't sent again
    assert seen == [frozenset({0, 4})]
    controller.handle_unreachable("no broker")
    assert seen[-1] is None
