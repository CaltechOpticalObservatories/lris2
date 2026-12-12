"""Where each slit's spectrum falls on the CCD, for the spectral view; no Qt, so the web page uses it too."""

CCD_HEIGHT = 61.2  # mm
CCD_WIDTH = 61.2  # mm
MAGNIFICATION_FACTOR = 7.35  # CSU mm per CCD mm

# id -> (label, passband (low nm, high nm), cubic coefficients (a, b, c, d) giving the CCD
# position in mm of a wavelength x in microns as a*x**3 + b*x**2 + c*x + d)
GRISMS = {
    "red_low_res": ("[RED] Low Res Grism", (550, 1000), (21.979, -60.775, 183.657, -115.552)),
    "red_high_blue": ("[RED] High Res Grism (Blue End)", (550, 775), (117.366, -273.597, 461.561, -219.310)),
    "red_high_red": ("[RED] High Res Grism (Red End)", (775, 1000), (76.897, -235.837, 479.807, -292.794)),
    "blue_low_res": ("[BLUE] Low Res Grism", (310, 550), (276.612, -424.636, 413.464, -120.251)),
    "blue_high_blue": ("[BLUE] High Res Grism (Blue End)", (310, 435), (1694.055, -2185.377, 1398.040, -303.935)),
    "blue_high_red": ("[BLUE] High Res Grism (Red End)", (430, 565), (791.523, -1338.208, 1171.084, -348.142)),
}


def spectrum_length(grism, passband=None):
    """How long, in CCD mm, a slit's spectrum is across the grism's passband (or the one given)."""
    _, default_passband, (a, b, c, d) = GRISMS[grism]
    low, high = (nm / 1000 for nm in (passband or default_passband))

    def position(x):
        return a * x**3 + b * x**2 + c * x + d

    return max(0.0, position(high) - position(low))
