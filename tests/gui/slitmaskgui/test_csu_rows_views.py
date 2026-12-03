"""The views draw only the rows the CSU has bars on, and find rows by bar id."""
from slitmaskgui.mask_widgets.slitmask_view import interactiveSlitMask
from slitmaskgui.mask_widgets.waveband_view import WavelengthView
from slitmaskgui.mask_widgets.mask_objects import interactiveBars
from slitmaskgui.slit_position_table import SlitDisplay

LAB = frozenset({0, 1, 2, 3, 4, 6, 7, 8, 9, 10, 11})  # rows 1-5 and 7-12


def test_slit_view_draws_only_the_csu_rows(qtbot):
    view = interactiveSlitMask()
    qtbot.addWidget(view)
    assert len(view.all_bars) == 72
    view.set_rows(LAB)
    assert [bar.check_id() for bar in view.all_bars] == sorted(LAB)
    view.set_rows(None)
    assert len(view.all_bars) == 72


def test_slit_view_finds_rows_by_bar_id(qtbot):
    view = interactiveSlitMask()
    qtbot.addWidget(view)
    view.set_rows(LAB)
    with qtbot.waitSignal(view.row_selected) as selected:
        view.select_corresponding_row(7)
    assert selected.args == [7]
    view.select_corresponding_row(5)  # row 6 has no bars: nothing to select
    assert not view.scene.selectedItems()


def test_slits_follow_the_rows_and_skip_rows_not_drawn(qtbot):
    view = interactiveSlitMask()
    qtbot.addWidget(view)
    view.update_slit_and_star({2: (5.0, "a"), 40: (0.0, "b")})
    assert {slit.get_bar_id() for slit in view.all_slits} == {2, 40}
    with qtbot.waitSignal(view.new_slit_positions):
        view.set_rows(LAB)
    assert [(slit.get_bar_id(), slit.get_star_name()) for slit in view.all_slits] == [(2, "a")]
    with qtbot.waitSignal(view.select_star) as star:
        view.select_corresponding_row(2)
    assert star.args == ["a"]


def test_spectral_view_draws_and_selects_the_csu_rows(qtbot):
    view = WavelengthView()
    qtbot.addWidget(view)
    view.set_rows(LAB)
    bars = [item for item in view.scene.items() if isinstance(item, interactiveBars)]
    assert len(bars) == len(LAB)
    view.select_corresponding_row(7)  # row 8 is the 7th drawn row
    selected = view.scene.selectedItems()
    assert len(selected) == 1
    assert selected[0].y_pos == sorted(bar.y_pos for bar in bars)[6]


def test_slit_table_lists_the_csu_rows_until_a_mask_is_shown(qtbot):
    table = SlitDisplay()
    qtbot.addWidget(table)
    table.set_rows(LAB)
    assert [row[0] for row in table.model._data] == [1, 2, 3, 4, 5, 7, 8, 9, 10, 11, 12]
    table.change_data([[3, 1.0, 0.7]])
    table.set_rows(None)  # a mask is shown: leave it
    assert table.model._data == [[3, 1.0, 0.7]]
