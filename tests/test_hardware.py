from __future__ import annotations

import os
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel

from bs5.core import hardware
from bs5.core.hardware import CpuInfo, GpuInfo, HardwareInfo, read_hardware
from bs5.ui.graphics_tab import GraphicsTab

_APP = QApplication.instance() or QApplication([])


class HardwareTests(unittest.TestCase):
    def test_names_lose_what_nobody_says(self) -> None:
        for full, short in (
            ("AMD Ryzen 7 4800H with Radeon Graphics         ", "AMD Ryzen 7 4800H"),
            ("AMD Ryzen 7 7840HS w/ Radeon 780M Graphics", "AMD Ryzen 7 7840HS"),
            ("AMD Ryzen 9 5900X 12-Core Processor            ", "AMD Ryzen 9 5900X"),
            ("Intel(R) Core(TM) i7-9750H CPU @ 2.60GHz", "Intel Core i7-9750H"),
            ("Intel(R) Xeon(R) CPU E5-2670 v3 @ 2.30GHz", "Intel Xeon E5-2670 v3"),
            ("12th Gen Intel(R) Core(TM) i5-12400F", "12th Gen Intel Core i5-12400F"),
            ("Intel(R) Arc(TM) A750 Graphics", "Intel Arc A750 Graphics"),
            ("AMD Radeon(TM) RX 6600M", "AMD Radeon RX 6600M"),
            ("NVIDIA GeForce RTX 2060", "NVIDIA GeForce RTX 2060"),
        ):
            self.assertEqual(hardware._short(full), short)

    def test_this_pc_can_be_read(self) -> None:
        info = read_hardware()
        self.assertTrue(info.cpu.name)
        self.assertGreater(info.cpu.mhz, 500)
        self.assertGreaterEqual(info.cpu.threads, info.cpu.cores)
        self.assertGreater(info.cpu.cores, 0)
        self.assertGreater(info.ram_gb, 0)
        self.assertTrue(info.gpu is None or info.gpu.name)

    def test_one_part_failing_leaves_the_others(self) -> None:
        def read_gpu():
            raise OSError("no dxcore.dll")

        with patch.object(hardware, "read_gpu", read_gpu), self.assertLogs("bs5.hardware", "WARNING"):
            info = read_hardware()
        self.assertIsNone(info.gpu)
        self.assertIsNotNone(info.cpu)
        self.assertIsNotNone(info.ram_gb)


class GraphicsTabHardwareTests(unittest.TestCase):
    def _tab(self, info: HardwareInfo) -> GraphicsTab:
        with patch("bs5.ui.graphics_tab.read_hardware", return_value=info) as read:
            tab = GraphicsTab()
            self.addCleanup(tab.deleteLater)
            tab.resize(565, 420)
            read.assert_not_called()
            tab.show()
            end = time.monotonic() + 5
            while not (tab.ram.name.text() or tab.cpu.name.text()) and time.monotonic() < end:
                _APP.processEvents()
            tab.hide()
            tab.show()
            _APP.processEvents()
            read.assert_called_once_with()
        return tab

    @staticmethod
    def _texts(box) -> list:
        return [label.text() for label in box.findChildren(QLabel)]

    def test_the_three_boxes_stand_above_the_choice(self) -> None:
        tab = self._tab(
            HardwareInfo(CpuInfo("AMD Ryzen 7 4800H", 2895, 8, 16), GpuInfo("NVIDIA GeForce RTX 2060", 2100, 1920, 6), 16)
        )
        self.assertEqual(
            self._texts(tab.cpu),
            ["CPU", "AMD Ryzen 7 4800H", "Clock", "2.9 GHz", "Cores", "8", "Threads", "16"],
        )
        self.assertEqual(
            self._texts(tab.gpu),
            ["GPU", "NVIDIA GeForce RTX 2060", "Clock", "2100 MHz", "Cores", "1920", "VRAM", "6 GB"],
        )
        self.assertEqual(self._texts(tab.ram), ["RAM", "16 GB"])
        boxes = [tab.cpu, tab.gpu, tab.ram]
        self.assertEqual(len({(box.y(), box.height()) for box in boxes}), 1, "side by side, equally tall")
        self.assertLess(max(box.width() for box in boxes) - min(box.width() for box in boxes), 3)
        self.assertGreater(tab.processor.button(0).y(), tab.cpu.geometry().bottom())
        self.assertFalse(tab.is_changed())

    def test_a_pc_without_a_card_of_its_own_leaves_that_box_blank(self) -> None:
        tab = self._tab(HardwareInfo(CpuInfo("Intel Core i5-8250U", 1800, 4, 8), None, 8))
        self.assertEqual(self._texts(tab.gpu), ["GPU", ""])
        self.assertEqual(tab.gpu.height(), tab.cpu.height())

    def test_figures_the_driver_does_not_tell_are_left_out(self) -> None:
        tab = self._tab(HardwareInfo(None, GpuInfo("AMD Radeon RX 6600M", 2400, 0, 8), 32))
        self.assertEqual(self._texts(tab.gpu), ["GPU", "AMD Radeon RX 6600M", "Clock", "2400 MHz", "VRAM", "8 GB"])
        self.assertEqual(self._texts(tab.cpu), ["CPU", ""])


if __name__ == "__main__":
    unittest.main()
