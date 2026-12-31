"""Icons must carry enough pixels for the screen's scale; a 1x pixmap on a 125% screen looks blurry."""

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from bs5.ui import theme

_APP = QApplication.instance() or QApplication([])


class IconSharpnessTests(unittest.TestCase):
    def test_icons_are_rendered_at_the_screen_scale(self) -> None:
        for dpr, pixels in ((1.0, 24), (1.25, 30), (1.5, 36), (2.0, 48)):
            with patch.object(theme, "sharpest_screen_dpr", return_value=dpr):
                for pm in (
                    theme.load_pixmap("keymapIOS_logo.png", 24, 24),
                    theme.load_pixmap("GearBlack", 24, 24),
                    theme.render_svg_tinted("CrosshairCross", 24, 24, "#FF0000"),
                    theme.SvgIconButton("TitlebarClose", icon_size=24).icon().pixmap(QSize(24, 24), dpr),
                ):
                    self.assertEqual((pm.width(), pm.height()), (pixels, pixels))
                    self.assertAlmostEqual(pm.devicePixelRatio(), dpr)

    def test_an_explicit_scale_wins_over_the_screen(self) -> None:
        with patch.object(theme, "sharpest_screen_dpr", return_value=1.25):
            self.assertEqual(theme.load_pixmap("EditorPan", 40, 40, dpr=2.0).width(), 80)

    def test_app_icon_has_native_sizes_for_common_windows_scales(self) -> None:
        sizes = {s.width() for s in QIcon(str(theme.APP_ROOT / "assets" / "keymapIOS.ico")).availableSizes()}
        self.assertLessEqual({16, 20, 24, 30, 32, 36, 40, 48, 60, 72, 96, 256}, sizes)


if __name__ == "__main__":
    unittest.main()
