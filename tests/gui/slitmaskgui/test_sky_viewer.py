"""The sky view tries the fetch and says so when it fails, instead of tracking online state."""
import numpy as np

from slitmaskgui.mask_widgets.sky_viewer import UNAVAILABLE, SkyImageView


class Mask:
    def __init__(self, image=None, error=None):
        self.image, self.error = image, error

    def generate_skyview(self):
        if self.error:
            raise self.error
        return self.image


def test_a_failed_fetch_shows_unavailable(qtbot):
    view = SkyImageView()
    qtbot.addWidget(view)
    view.update_image(Mask(error=OSError("no network")))
    assert view.message == UNAVAILABLE


def test_a_fetched_image_replaces_the_message(qtbot):
    view = SkyImageView()
    qtbot.addWidget(view)
    view.update_image(Mask(image=np.zeros((1000, 900))))
    assert view.message == ""
    assert view.canvas.axes.images
