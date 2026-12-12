"""The slitmask design page's API: the same masks as the desktop GUI, without Qt or a CSU."""
import json
from pathlib import Path

import numpy as np
import pytest

from slitmask_web.web import NO_SLITS, create_app, load_row_presets
from slitmaskgui.backend.input_targets import TargetList
from slitmaskgui.backend.projection import mask_center
from slitmaskgui.backend.spectral import GRISMS, MAGNIFICATION_FACTOR, spectrum_length
from slitmaskgui.backend.star_list import StarList

REPO = Path(__file__).resolve().parents[3]
STARLIST = REPO / "tests" / "gui" / "slitmaskgui" / "testfiles" / "gaia_starlist.txt"
CENTER = "10 20 10.00 -10 08 00.00"  # puts stars on the lab CSU's rows
LAB_ROWS = load_row_presets(REPO / "config" / "csu" / "csu.yaml")


@pytest.fixture
def fetched():
    return []


@pytest.fixture
def client(fetched):
    def fetcher(center):
        fetched.append(center)
        if center.dec.deg > 80:
            raise OSError("no network")
        return np.arange(100 * 90, dtype=float).reshape(100, 90)

    return create_app(row_presets=LAB_ROWS, fetcher=fetcher).test_client()


def request_mask(client, **overrides):
    body = {"starlist": STARLIST.read_text(), "center": CENTER, "slit_width": "0.7",
            "rows": "all", "name": "m31"} | overrides
    return client.post("/api/mask", json=body)


def test_the_page_and_its_files_are_served(client):
    assert b"slitmask.js" in client.get("/").data
    assert client.get("/static/slitmask.js").status_code == 200
    assert client.get("/static/slitmask.css").status_code == 200


def test_config_names_the_lab_rows_from_csu_yaml(client):
    presets = {p["id"]: p for p in client.get("/api/config").get_json()["presets"]}
    assert presets["all"]["bars"] is None
    assert presets["lab"]["label"] == "Lab CSU: rows 1-5, 7-12"
    assert presets["lab"]["bars"] == [0, 1, 2, 3, 4, 6, 7, 8, 9, 10, 11]


def test_no_csu_config_offers_all_rows_only():
    assert list(load_row_presets(None)) == ["all"]
    assert list(load_row_presets(Path("/no/such/csu.yaml"))) == ["all"]


def test_the_mask_matches_the_desktop_gui(client):
    response = request_mask(client)
    assert response.status_code == 200
    data = response.get_json()
    desktop = StarList(TargetList(STARLIST).send_json(), "10 20 10.00", "-10 08 00.00",
                       slit_width="0.7").send_mask()
    assert data["mask"] == json.loads(json.dumps(desktop))
    assert data["center"] == {"ra": "10 20 10.00", "dec": "-10 08 00.00"}
    assert data["name"] == "m31"


def test_the_lab_rows_keep_slits_on_the_csu_rows_only(client):
    data = request_mask(client, rows="lab").get_json()
    bars = {entry["bar_id"] for entry in data["mask"] if "bar_id" in entry}
    assert bars and bars <= {0, 1, 2, 3, 4, 6, 7, 8, 9, 10, 11}


def test_center_of_priority_ignores_the_typed_center(client):
    data = request_mask(client, center="", use_center_of_priority=True).get_json()
    assert data["center"]["ra"].startswith("10 20")


def test_a_center_far_from_the_stars_is_refused_with_a_hint(client):
    response = request_mask(client, center="00 00 00.00 +00 00 00.00")
    assert response.status_code == 422
    assert response.get_json()["error"] == NO_SLITS


@pytest.mark.parametrize("overrides, reason", [
    ({"center": "somewhere"}, "Can't read the center"),
    ({"slit_width": "0"}, "more than 0"),
    ({"slit_width": "nan"}, "more than 0"),
    ({"slit_width": "wide"}, "not a number"),
    ({"starlist": "# nothing here\n"}, "no targets"),
    ({"rows": "attic"}, "Unknown rows"),
])
def test_bad_input_is_refused_with_a_reason(client, overrides, reason):
    response = request_mask(client, **overrides)
    assert response.status_code == 400
    assert reason in response.get_json()["error"]


def test_unreadable_starlist_lines_are_counted_not_sent(client):
    starlist = STARLIST.read_text() + "a line that is not a star\n"
    data = request_mask(client, starlist=starlist).get_json()
    assert data["unread_lines"] == 1
    assert not any(entry["ra"] == "Not Provided" for entry in data["mask"])


def test_an_opened_mask_gets_its_center_back(client):
    entries = request_mask(client).get_json()["mask"]
    assert client.post("/api/center", json={"mask": entries}).get_json() == \
        dict(zip(("ra", "dec"), mask_center(entries)))
    assert client.post("/api/center", json={"mask": [{"name": "x"}]}).status_code == 400
    assert client.post("/api/center", json={"mask": "nope"}).status_code == 400


def test_the_sky_image_comes_back_as_png(client, fetched):
    response = client.post("/api/skyview", json={"ra": "10 20 10.00", "dec": "-10 08 00.00"})
    assert response.status_code == 200
    assert response.mimetype == "image/png"
    assert response.data.startswith(b"\x89PNG")
    assert fetched[0].dec.deg == pytest.approx(-10.1333, abs=1e-3)


def test_a_failed_sky_fetch_says_unavailable(client):
    response = client.post("/api/skyview", json={"ra": "00 00 00.00", "dec": "+85 00 00.0"})
    assert response.status_code == 502
    assert response.get_json()["error"].startswith("Sky image unavailable")


def test_target_list_reads_text_as_it_reads_a_file():
    assert TargetList.from_text(STARLIST.read_text()).objects == TargetList(STARLIST).objects
    target_list = TargetList(STARLIST)
    assert target_list.send_json() == target_list.send_json()  # no longer double-encodes


def test_config_gives_each_grism_its_spectrum_length_on_the_ccd(client):
    data = client.get("/api/config").get_json()
    grisms = {g["id"]: g for g in data["grisms"]}
    assert list(grisms) == list(GRISMS)
    assert grisms["blue_low_res"]["passband"] == [310, 550]
    assert grisms["blue_low_res"]["length"] == pytest.approx(spectrum_length("blue_low_res"))
    assert all(0 < g["length"] <= data["ccd_width"] for g in grisms.values())
    assert data["magnification"] == MAGNIFICATION_FACTOR


def test_a_narrower_passband_gives_a_shorter_spectrum():
    full = spectrum_length("red_low_res")
    assert spectrum_length("red_low_res", (550, 1000)) == full
    assert 0 < spectrum_length("red_low_res", (600, 900)) < full
    assert spectrum_length("red_low_res", (900, 600)) == 0.0  # backwards is empty, not negative
