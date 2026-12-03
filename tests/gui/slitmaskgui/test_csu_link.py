"""The GUI's csu link against the real csu daemon keywords, over simulated bars."""
import sys
from pathlib import Path

import pytest

pytest.importorskip("cooethercat")
pytest.importorskip("libby")

# The csu daemon's simulated bars and keywords, as tests/test_csu_control.py serves them
sys.path.insert(0, str(Path(__file__).parents[2]))
from test_csu_control import (  # noqa: E402  pylint: disable=wrong-import-position
    axes_fixture, control_fixture, hardware_fixture, read, wait_for,
)
from libby.errors import KeywordError  # noqa: E402

from slitmaskgui.configure_mode.csu_link import CsuError, CsuLink  # noqa: E402
from slitmaskgui.configure_mode.csu_mask import build_mask  # noqa: E402

__all__ = ["axes_fixture", "control_fixture", "hardware_fixture"]


class ControlClient:
    """Answer libby gets and sets on lris2.csu from the daemon's keywords."""

    def __init__(self, keywords):
        self.keywords = keywords

    def get(self, name, *, timeout_s=2.0):  # pylint: disable=unused-argument
        return self._reply(name, {})

    def set(self, name, value, *, timeout_s=None):  # pylint: disable=unused-argument
        return self._reply(name, {"value": value})

    def _reply(self, name, request):
        keyword = name.removeprefix("lris2.csu.")
        if keyword not in self.keywords:
            raise KeywordError(name, f"unknown keyword {keyword}")
        reply = self.keywords[keyword].handle(request)
        if reply.get("ok", True) is False:
            raise KeywordError(name, reply.get("error", "keyword failed"))
        return reply.get("value")


@pytest.fixture(name="link")
def link_fixture(control):
    return CsuLink(lambda: ControlClient(control), peer="lris2.csu")


def test_status_names_each_placed_row_and_side(link):
    status = link.status()
    assert set(status) == {1, 2}
    assert status[1]["left"]["bar"] == "CSU-0" and status[1]["right"]["bar"] == "CSU-1"
    assert status[2]["right"] is None


def test_a_built_mask_moves_the_bars_and_settles(link, control):
    slits = [{"bar_id": 0, "x_mm": 5.0, "slit_width": 10.0},  # row 1, a full pair
             {"bar_id": 1, "x_mm": -30.0, "slit_width": 10.0},  # row 2, left bar only
             {"bar_id": 6, "x_mm": 0.0, "slit_width": 10.0}]  # row 7, no bars
    plan = build_mask(slits, link.status())
    assert plan.dropped == [7] and plan.reshaped == [2]
    link.send_mask(plan.mask)
    wait_for(lambda: read(control, "state") == "idle")
    status = link.status()
    assert status[1]["x"] == pytest.approx(5.0, abs=1e-3)
    assert status[1]["width"] == pytest.approx(7.272, abs=1e-3)
    assert status[2]["x"] == pytest.approx(plan.mask["2"][0], abs=1e-3)
    assert link.state() == "idle"


def test_a_refused_mask_carries_the_daemon_reason(link):
    with pytest.raises(CsuError, match="minimum"):
        link.send_mask({"1": [0.0, 0.1]})
    with pytest.raises(CsuError, match="no bar placed"):
        link.send_mask({"3": [0.0, 5.0]})


@pytest.mark.parametrize("axes", [("CSU-0",)], indirect=True)
def test_uncalibrated_bars_refuse_a_mask(link):
    assert link.state() == "uncalibrated"
    with pytest.raises(CsuError, match="not calibrated"):
        link.send_mask({"1": [0.0, 5.0]})


def test_stop_is_accepted(link):
    link.stop()
    wait_for(lambda: link.state() == "idle")


def test_lasterror_is_none_when_the_daemon_does_not_serve_it(link):
    assert link.lasterror() is None


def test_a_broker_that_is_down_is_a_csu_error():
    def refuse():
        raise OSError("connection refused")

    link = CsuLink(refuse)
    with pytest.raises(CsuError, match="cannot reach the broker"):
        link.state()
