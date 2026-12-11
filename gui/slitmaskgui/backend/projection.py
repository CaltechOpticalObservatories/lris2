"""Sky to slitmask projection: offsets from the mask center in mm, and back.

A star's offset is a tangent-plane approximation about the mask center: RA
offsets shrink by cos(dec of the center), then both axes scale by the plate
scale. ``center_from_offset`` inverts it, so a mask saved without its center can
recover it from any one star.
"""
import math

import astropy.units as u
from astropy.coordinates import Angle, SkyCoord

PLATE_SCALE = 0.7272  # mm per arcsecond in the slitmask plane
CSU_HEIGHT = PLATE_SCALE * 60 * 10  # mm; the CSU spans 10 arcmin
CSU_WIDTH = PLATE_SCALE * 60 * 5  # mm; the CSU spans 5 arcmin


def arcsec_to_mm(arcsec: float) -> float:
    """Return a length on the sky in arcsec as mm in the slitmask plane."""
    return float(arcsec) * PLATE_SCALE


def offset_mm(star: SkyCoord, center: SkyCoord) -> tuple[float, float]:
    """Return a star's (x, y) offset in mm from the mask center."""
    delta_ra = (star.ra - center.ra).wrap_at(180 * u.deg).to(u.arcsec).value
    delta_dec = (star.dec - center.dec).to(u.arcsec).value
    x = delta_ra * math.cos(center.dec.radian) * PLATE_SCALE
    return x, delta_dec * PLATE_SCALE


def center_from_offset(star: SkyCoord, x_mm: float, y_mm: float) -> SkyCoord:
    """Return the mask center that puts the star at (x_mm, y_mm); inverts offset_mm."""
    dec = star.dec - Angle(y_mm / PLATE_SCALE, u.arcsec)
    ra = star.ra - Angle(x_mm / PLATE_SCALE / math.cos(dec.radian), u.arcsec)
    return SkyCoord(ra=ra.wrap_at(360 * u.deg), dec=dec, frame="icrs")


def sexagesimal(coord: SkyCoord) -> tuple[str, str]:
    """Return a coordinate as the 'hh mm ss.ss' and '+dd mm ss.ss' strings the GUI uses."""
    ra = coord.ra.to_string(unit=u.hourangle, sep=" ", precision=2, pad=True)
    dec = coord.dec.to_string(unit=u.deg, sep=" ", precision=2, pad=True, alwayssign=True)
    return ra, dec


def mask_center(entries) -> tuple[str, str]:
    """Recover a saved mask's center from its first star, since a mask file doesn't store it."""
    star = entries[0]
    coord = SkyCoord(star["ra"], star["dec"], unit=(u.hourangle, u.deg), frame="icrs")
    return sexagesimal(center_from_offset(coord, float(star["x_mm"]), float(star["y_mm"])))
