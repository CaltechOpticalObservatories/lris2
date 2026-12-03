"""Mask generation limited to the rows the CSU has bars on."""
import astropy.units as u
from astropy.coordinates import Angle, SkyCoord

from slitmaskgui.backend.mask_gen import TOTAL_BAR_PAIRS, SlitMask
from slitmaskgui.backend.projection import CSU_HEIGHT, PLATE_SCALE
from slitmaskgui.mask_gen_widget import MaskGenWidget

CENTER = SkyCoord("10 00 00.00", "+00 00 00.0", unit=(u.hourangle, u.deg))
ROW_MM = CSU_HEIGHT / TOTAL_BAR_PAIRS


def star_on_bar(name, bar_id, priority="1", x_arcsec=0.0):
    """A star at the middle of a bar's row; bar 0 is the top of the field."""
    y_mm = (TOTAL_BAR_PAIRS / 2 - bar_id) * ROW_MM
    coord = SkyCoord(ra=CENTER.ra + Angle(x_arcsec, u.arcsec),
                     dec=CENTER.dec + Angle(y_mm / PLATE_SCALE, u.arcsec))
    return {"name": name, "ra": coord.ra.to_string(u.hourangle, sep=" ", precision=2, pad=True),
            "dec": coord.dec.to_string(sep=" ", precision=2, pad=True, alwayssign=True),
            "priority": priority, "vmag": "10"}


def bars_of(mask):
    return {(star["name"], star["bar_id"]) for star in mask.stars}


def test_every_row_is_used_by_default():
    mask = SlitMask([star_on_bar("a", 3), star_on_bar("b", 40)], CENTER, max_slit_length=1)
    assert bars_of(mask) == {("a", 3), ("b", 40)}


def test_stars_off_the_available_rows_are_dropped():
    mask = SlitMask([star_on_bar("a", 3), star_on_bar("b", 40)], CENTER, max_slit_length=1,
                    available_bars=range(12))
    assert bars_of(mask) == {("a", 3)}


def test_slits_lengthen_only_over_available_rows():
    available = {0, 1, 2, 4, 5, 6}  # bar 3 has no bars, as row 6 doesn't in the lab
    mask = SlitMask([star_on_bar("a", 1), star_on_bar("b", 5)], CENTER, available_bars=available)
    assert bars_of(mask) == {("a", 1), ("a", 2), ("b", 5), ("b", 6)}


def test_priority_is_compared_as_a_number():
    mask = SlitMask([star_on_bar("low", 3, "9"), star_on_bar("high", 3, "1500", x_arcsec=20)],
                    CENTER, max_slit_length=1)
    assert bars_of(mask) == {("high", 3)}


def test_the_bottom_edge_stays_on_the_last_bar():
    mask = SlitMask([star_on_bar("edge", TOTAL_BAR_PAIRS - 0.5)], CENTER, max_slit_length=1)
    assert bars_of(mask) == {("edge", TOTAL_BAR_PAIRS - 1)}


def test_mask_gen_widget_names_the_rows_it_will_use(qtbot):
    widget = MaskGenWidget()
    qtbot.addWidget(widget)
    assert "all 72" in widget.rows_label.text()
    widget.set_available_rows(frozenset({0, 1, 2, 3, 4, 6, 7, 8, 9, 10, 11}))
    assert widget.rows_label.text() == "Rows: 1-5, 7-12 (11 on the CSU)"
    widget.set_available_rows(None)
    assert widget.available_bars is None
