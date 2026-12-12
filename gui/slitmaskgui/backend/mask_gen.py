'''
this generates the slit mask with the greatest total priority
if stars are selected as must have then they must be there
'''

TOTAL_BAR_PAIRS = 72

from itertools import groupby
import json
from astropy.coordinates import SkyCoord, Angle
import astropy.units as u
from collections import OrderedDict
from slitmaskgui.backend.projection import CSU_HEIGHT, CSU_WIDTH, offset_mm


#for some reason I am splitting up everything into their own for s©tatements
#should be able to put this all into one for statement but I don't wanna think about that rnß
class SlitMask:
    """Assign stars to CSU rows (bar pairs), keeping the highest priority star on each row.

    ``available_bars`` limits the rows a star may take, as bar ids 0..71 at the
    instrument's true row pitch; None allows every row. A row's slit is then
    lengthened over the free available rows below it, up to the next star.
    """

    def __init__(self, stars, center, slit_width=0, pa=0, max_slit_length=72, available_bars=None):
        self.stars = stars
        self.center = center
        self.slit_width = slit_width
        self.pa = pa
        self.available_bars = (set(range(TOTAL_BAR_PAIRS)) if available_bars is None
                               else {int(bar) for bar in available_bars})
        self.add_slit_width()
        self.calc_y_pos()
        self.calc_bar_id()
        self.optimize()
        self.lengthen_slits(max_slit_length)

    def add_slit_width(self):
        for obj in self.stars:
            obj["slit_width"] = self.slit_width

    def calc_y_pos(self):
        for obj in self.stars:
            star = SkyCoord(obj["ra"], obj["dec"], unit=(u.hourangle, u.deg), frame='icrs')
            separation = self.center.separation(star)
            obj["center distance"] = separation.to(u.arcmin).value  # float is implicit in .value

            x_mm, y_mm = offset_mm(star, self.center)

            obj["x_mm"] = x_mm
            obj["y_mm"] = y_mm

    def calc_bar_id(self):
        """Give each star in the field its bar id; drop stars outside it or off the available rows."""
        y_step = CSU_HEIGHT / TOTAL_BAR_PAIRS
        kept = []
        for obj in self.stars:
            y, x = obj["y_mm"], obj["x_mm"]
            if not self.check_if_within(x, y):
                continue
            # Bar 0 is the top of the field; clamp so the bottom edge stays on bar 71
            bar_id = min(int(TOTAL_BAR_PAIRS / 2 - round(y / y_step)), TOTAL_BAR_PAIRS - 1)
            if bar_id in self.available_bars:
                obj["bar_id"] = bar_id
                kept.append(obj)
        self.stars = kept

    def check_if_within(self,x,y):
        return abs(x) <= CSU_WIDTH / 2 and abs(y) <= CSU_HEIGHT / 2

    def generate_pa(self):
        pass

    def optimize(self):
        """Keep the highest priority star on each row."""
        def priority(star):
            try:
                return float(star["priority"])
            except (KeyError, TypeError, ValueError):
                return 0.0

        sorted_stars = sorted(self.stars, key=lambda x: x["bar_id"])
        self.stars = [max(group, key=priority)
                      for _, group in groupby(sorted_stars, key=lambda x: x["bar_id"])]

    def lengthen_slits(self, max_length=3):
        """Extend each star's slit down over free available rows, up to the next star."""
        lengthened = []
        for index, star in enumerate(self.stars):
            next_bar = (self.stars[index + 1]["bar_id"] if index + 1 < len(self.stars)
                        else TOTAL_BAR_PAIRS)
            lengthened.append(star)
            bar = star["bar_id"] + 1
            while bar < next_bar and bar in self.available_bars and bar - star["bar_id"] < max_length:
                lengthened.append({**star, "bar_id": bar})
                bar += 1
        self.stars = lengthened

    def return_mask(self):
        unique_stars = []
        [unique_stars.append(x) for x in self.stars if x not in unique_stars]
        return json.dumps(unique_stars)
    
    def make_mask(self):
        #will return a list that will be used by the csu to configure the slits 
        #this could also be used by the interactive slit mask
        pass


def row_ranges(rows):
    """Write sorted row numbers compactly, e.g. 1-5, 7-12."""
    spans = []
    for row in rows:
        if spans and row == spans[-1][1] + 1:
            spans[-1][1] = row
        else:
            spans.append([row, row])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in spans)
