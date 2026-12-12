"""Flask routes for designing slitmasks in a browser, with no CSU and no Qt.

The page sends a starlist and the mask parameters; the server runs the same
mask generation as the desktop GUI (``slitmaskgui.backend``) and returns the
mask as the list of entries the desktop GUI saves and opens. Nothing is kept on
the server: the page holds the mask until it is downloaded.
"""
from __future__ import annotations

import io
import json
import logging
import math
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Final

import astropy.units as u
import numpy as np
import yaml
from astropy.coordinates import SkyCoord
from flask import Flask, Response, jsonify, render_template, request
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle

from slitmaskgui.backend.input_targets import TargetList
from slitmaskgui.backend.mask_gen import TOTAL_BAR_PAIRS, row_ranges
from slitmaskgui.backend.projection import (CSU_HEIGHT, CSU_WIDTH, PLATE_SCALE, mask_center,
                                            sexagesimal)
from slitmaskgui.backend.spectral import (CCD_HEIGHT, CCD_WIDTH, GRISMS, MAGNIFICATION_FACTOR,
                                          spectrum_length)
from slitmaskgui.backend.star_list import StarList

logger = logging.getLogger(__name__)

DEFAULT_SLIT_WIDTH: Final = 0.7  # arcsec
MAX_UPLOAD_BYTES: Final = 2 * 1024 * 1024
NOT_PROVIDED: Final = "Not Provided"  # TargetList's RA and Dec for a line it can't read
NO_SLITS: Final = ("No star falls on a usable row. The center may be too far from the "
                   "stars: try \"use center of priority\" or a closer center.")

SkyFetcher = Callable[[SkyCoord], np.ndarray]
# id -> (label, bar ids to use, or None for all 72)
RowPresets = Mapping[str, tuple[str, list[int] | None]]


def load_row_presets(csu_config: Path | None) -> dict[str, tuple[str, list[int] | None]]:
    """All 72 rows, plus the rows the lab CSU has bars on, read from its csu.yaml placement."""
    presets: dict[str, tuple[str, list[int] | None]] = {"all": ("All 72 rows", None)}
    if csu_config is None or not csu_config.is_file():
        return presets
    with csu_config.open() as file:
        placement = (yaml.safe_load(file) or {}).get("placement") or {}
    rows = sorted({int(slot["row"]) for slot in (placement.get("bars") or {}).values()})
    if rows:
        presets["lab"] = (f"Lab CSU: rows {row_ranges(rows)}", [row - 1 for row in rows])
    return presets


def fetch_sky(center: SkyCoord) -> np.ndarray:
    """Fetch the DSS image around a mask center, as the desktop GUI's sky view does."""
    ra, dec = sexagesimal(center)
    return StarList("[]", ra=ra, dec=dec, auto_run=False).generate_skyview()


def sky_png(image: np.ndarray) -> bytes:
    """Render the sky image with the slitmask's field outlined, as the desktop sky view does."""
    height, width = image.shape[:2]
    figure = Figure(figsize=(width / 100, height / 100), dpi=100)
    axes = figure.add_axes((0, 0, 1, 1))
    axes.imshow(image, origin="lower", cmap="gray")
    axes.add_patch(Rectangle((width / 4, 0), width / 2, height, linewidth=4,
                             edgecolor="green", facecolor="none", alpha=0.4))
    axes.axis("off")
    buffer = io.BytesIO()
    FigureCanvasAgg(figure).print_png(buffer)
    return buffer.getvalue()


def parse_center(text: str) -> SkyCoord:
    """Read a center typed as 'hh mm ss.ss +dd mm ss.ss' (or any form astropy reads)."""
    try:
        return SkyCoord(str(text), unit=(u.hourangle, u.deg), frame="icrs")
    except (ValueError, TypeError) as error:
        raise ValueError(f"Can't read the center {text!r}; write it as hh mm ss.ss +dd mm ss.ss") \
            from error


def parse_slit_width(value: Any) -> float:
    """Return a slit width in arcsec, refusing anything but a positive number."""
    try:
        width = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"Slit width {value!r} is not a number") from error
    if not math.isfinite(width) or width <= 0:
        raise ValueError(f"Slit width must be more than 0 arcsec, not {value!r}")
    return width


def parse_starlist(text: str) -> tuple[list[dict[str, Any]], int]:
    """Return the starlist's targets, and how many lines couldn't be read and were left out."""
    targets = TargetList.from_text(str(text)).objects
    stars = [star for star in targets if star["ra"] != NOT_PROVIDED]
    if not stars:
        raise ValueError("The starlist has no targets in the Keck format "
                         "(name  hh mm ss.ss +dd mm ss.ss  equinox  priority=... vmag=...)")
    return stars, len(targets) - len(stars)


def create_app(*, row_presets: RowPresets | None = None,
               fetcher: SkyFetcher = fetch_sky) -> Flask:
    """Build the app; ``fetcher`` gets the sky image (replaced in tests, which run offline)."""
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES
    presets = dict(row_presets or load_row_presets(None))

    def refuse(message: str, status: int = 400) -> tuple[Response, int]:
        return jsonify(error=message), status

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/api/config")
    def config() -> Response:
        return jsonify(
            plate_scale=PLATE_SCALE, csu_width=CSU_WIDTH, csu_height=CSU_HEIGHT,
            rows=TOTAL_BAR_PAIRS, default_slit_width=DEFAULT_SLIT_WIDTH,
            presets=[{"id": key, "label": label, "bars": bars}
                     for key, (label, bars) in presets.items()],
            ccd_width=CCD_WIDTH, ccd_height=CCD_HEIGHT, magnification=MAGNIFICATION_FACTOR,
            grisms=[{"id": key, "label": label, "passband": list(passband),
                     "length": spectrum_length(key)}
                    for key, (label, passband, _) in GRISMS.items()])

    @app.post("/api/mask")
    def make_mask() -> Response | tuple[Response, int]:
        body = request.get_json(silent=True) or {}
        try:
            stars, unread = parse_starlist(body.get("starlist", ""))
            width = parse_slit_width(body.get("slit_width", DEFAULT_SLIT_WIDTH))
            preset = str(body.get("rows", "all"))
            if preset not in presets:
                raise ValueError(f"Unknown rows {preset!r}")
            use_priority = bool(body.get("use_center_of_priority"))
            ra, dec = ("00 00 00.00", "+00 00 00.00") if use_priority else \
                sexagesimal(parse_center(body.get("center", "")))
        except ValueError as error:
            return refuse(str(error))
        try:
            star_list = StarList(json.dumps(stars), ra=ra, dec=dec, slit_width=f"{width:g}",
                                 use_center_of_priority=use_priority,
                                 available_bars=presets[preset][1])
        except (ValueError, TypeError, KeyError, ZeroDivisionError) as error:
            logger.warning("mask generation failed", exc_info=True)
            return refuse(f"Couldn't generate the mask: {error}", 422)
        entries = star_list.send_mask()
        if not any("bar_id" in entry for entry in entries):
            return refuse(NO_SLITS, 422)
        center_ra, center_dec = sexagesimal(star_list.center)
        return jsonify(name=str(body.get("name") or "untitled"), rows=preset,
                       center={"ra": center_ra, "dec": center_dec}, pa=0, mask=entries,
                       unread_lines=unread)

    @app.post("/api/center")
    def center() -> Response | tuple[Response, int]:
        """Recover an opened mask file's center, which the file doesn't store."""
        entries = (request.get_json(silent=True) or {}).get("mask")
        try:
            ra, dec = mask_center(entries)
        except (TypeError, KeyError, IndexError, ValueError) as error:
            return refuse(f"Not a slitmask file: {error!r}")
        return jsonify(ra=ra, dec=dec)

    @app.post("/api/skyview")
    def skyview() -> Response | tuple[Response, int]:
        body = request.get_json(silent=True) or {}
        try:
            center_coord = parse_center(f"{body.get('ra', '')} {body.get('dec', '')}")
        except ValueError as error:
            return refuse(str(error))
        try:
            image = fetcher(center_coord)
        except Exception as error:  # network and archive errors come in many types
            logger.warning("sky image fetch failed", exc_info=True)
            return refuse(f"Sky image unavailable: {error}", 502)
        return Response(sky_png(np.asarray(image)), mimetype="image/png")

    return app
