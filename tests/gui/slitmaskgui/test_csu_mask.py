"""Units, rows and one-bar rows of the mask sent to the csu daemon, and the sky projection."""
import json

import astropy.units as u
import pytest
from astropy.coordinates import SkyCoord

from slitmaskgui.backend.projection import center_from_offset, offset_mm, sexagesimal
from slitmaskgui.backend.star_list import StarList
from slitmaskgui.configure_mode.csu_mask import OPENING_MM, build_mask
from slitmaskgui.mask_configurations import MaskConfigurationsWidget

PAIR = {"left": {"bar": "CSU-6"}, "right": {"bar": "CSU-18"}}
LEFT_ONLY = {"left": {"bar": "CSU-10"}, "right": None}
RIGHT_ONLY = {"left": None, "right": {"bar": "CSU-13"}}


def slit(bar_id, x_mm=0.0, width_arcsec=0.7):
    return {"bar_id": bar_id, "x_mm": x_mm, "slit_width": width_arcsec, "name": f"star{bar_id}"}


def test_width_goes_from_arcsec_to_mm_and_row_is_bar_id_plus_one():
    plan = build_mask([slit(4, x_mm=12.5)], {5: PAIR})
    assert plan.mask == {"5": [12.5, pytest.approx(0.509, abs=1e-3)]}
    assert not plan.dropped and not plan.reshaped


def test_width_typed_as_text_is_read():
    assert build_mask([slit(4, width_arcsec="1.0")], {5: PAIR}).mask["5"][1] == pytest.approx(0.7272)


def test_rows_without_bars_are_dropped_not_renumbered():
    plan = build_mask([slit(4), slit(40), slit(71)], {5: PAIR})
    assert list(plan.mask) == ["5"]
    assert plan.dropped == [41, 72]
    assert "41, 72" in plan.summary()


def test_one_bar_rows_open_to_the_far_end():
    plan = build_mask([slit(0, x_mm=10.0, width_arcsec=10.0), slit(1, x_mm=-20.0, width_arcsec=10.0)],
                      {1: LEFT_ONLY, 2: RIGHT_ONLY})
    half = 10.0 * 0.7272 / 2
    left_edge = 130.0 + 10.0 - half  # the left bar keeps its edge; the slit runs to the right end
    assert plan.mask["1"] == [pytest.approx((left_edge + OPENING_MM) / 2 - 130.0),
                              pytest.approx(OPENING_MM - left_edge)]
    right_edge = 130.0 - 20.0 + half  # the right bar keeps its edge; the slit runs from the left end
    assert plan.mask["2"] == [pytest.approx(right_edge / 2 - 130.0), pytest.approx(right_edge)]
    assert plan.reshaped == [1, 2]


def test_a_long_slit_sends_each_row_once():
    plan = build_mask([slit(4, x_mm=1.0), slit(4, x_mm=9.0)], {5: PAIR})
    assert plan.mask["5"][0] == 1.0


def test_unreadable_width_is_reported_not_sent():
    plan = build_mask([slit(4, width_arcsec="wide")], {5: PAIR})
    assert not plan.mask
    assert plan.problems


@pytest.mark.parametrize("ra, dec", [("10 20 08.50", "-10 01 16.0"), ("00 00 30.00", "+60 05 00.0"),
                                     ("23 59 50.00", "+00 01 00.0")])
def test_center_from_offset_inverts_offset(ra, dec):
    center = SkyCoord("00 00 00.00", "+00 00 00.0" if dec.startswith("+00") else dec[:3] + " 00 00.0",
                      unit=(u.hourangle, u.deg))
    star = SkyCoord(ra, dec, unit=(u.hourangle, u.deg))
    x, y = offset_mm(star, center)
    assert center_from_offset(star, x, y).separation(center).to(u.arcsec).value < 0.1


def test_get_center_recovers_the_mask_center(qtbot):
    widget = MaskConfigurationsWidget()
    qtbot.addWidget(widget)
    stars = [{"name": "a", "ra": "10 20 12.00", "dec": "-10 03 00.0", "priority": "1", "vmag": "1"}]
    payload = StarList(json.dumps(stars), ra="10 20 10.00", dec="-10 04 00.10", slit_width=0.7).send_mask()
    ra, dec = widget.get_center(payload)
    recovered = SkyCoord(ra, dec, unit=(u.hourangle, u.deg))
    truth = SkyCoord("10 20 10.00", "-10 04 00.10", unit=(u.hourangle, u.deg))
    assert recovered.separation(truth).to(u.arcsec).value < 0.1
    assert (ra, dec) == sexagesimal(recovered)


@pytest.mark.parametrize("x_mm", [12.34567, -45.67891, 0.123456])
def test_one_bar_rows_reach_the_far_end_exactly(x_mm):
    plan = build_mask([slit(0, x_mm=x_mm, width_arcsec=0.73), slit(1, x_mm=x_mm, width_arcsec=0.73)],
                      {1: LEFT_ONLY, 2: RIGHT_ONLY})
    x, width = plan.mask["1"]
    assert abs(130.0 + x + width / 2 - OPENING_MM) < 1e-9  # not rounded away from the end
    x, width = plan.mask["2"]
    assert abs(130.0 + x - width / 2) < 1e-9
