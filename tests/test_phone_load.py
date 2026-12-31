"""Reading how busy and how hot the phone is."""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

from bs5.core.phone_load import LOAD_SCRIPT, LoadParser, PhoneLoad

_SH = shutil.which("sh")


class LoadParserTests(unittest.TestCase):
    def test_reads_what_a_real_phone_said(self) -> None:
        parser = LoadParser()
        # Galaxy Z Flip3, two readings one second apart.
        self.assertIsNone(parser.feed("cpu  1591255 84765 1263231 6229508 7758 125812 30456 0 0 0|23 %| 57700 63100| 48100 46800"))
        self.assertEqual(
            parser.feed("cpu  1591479 84767 1263389 6229936 7759 125825 30458 0 0 0|23 %| 57700 63100| 48100 46800"),
            PhoneLoad(cpu=48, gpu=23, cpu_temp=60, gpu_temp=47),
        )

    def _second(self, line: str) -> PhoneLoad:
        parser = LoadParser()
        parser.feed("cpu  0 0 0 0 0 0 0 0 0 0|||")
        return parser.feed(line)

    def test_what_the_phone_does_not_tell_stays_unknown(self) -> None:
        self.assertEqual(self._second("cpu  50 0 0 50 0 0 0 0 0 0|||"), PhoneLoad(cpu=50))

    def test_other_phones_write_it_differently(self) -> None:
        # Whole degrees, a GPU file of three numbers, sensors that are switched off.
        self.assertEqual(self._second("cpu  30 0 0 70 0 0 0 0 0 0|41 0 59| 57 61| 0 -274000 44500"), PhoneLoad(30, 41, 59, 44))
        self.assertIsNone(self._second("cpu  30 0 0 70 0 0 0 0 0 0|| 0 -274000|").cpu_temp)

    def test_one_core_at_work_does_not_make_the_whole_chip_jump(self) -> None:
        # Measured on the Z Flip3: at rest, then two cores get work for a while, then rest again.
        rest, work = [36000] * 8, [81000, 60000, 60000, 60000, 60000, 60000, 60000, 60000]
        parser, shown = LoadParser(), []
        for i, cores in enumerate([rest] * 3 + [work] * 12 + [rest] * 12):
            load = parser.feed(f"cpu  {i} 0 0 {i} 0 0 0 0 0 0||{' '.join(map(str, cores))}|")
            if load is not None:
                shown.append(load.cpu_temp)
        self.assertEqual(shown[0], 36)
        self.assertLessEqual(max(abs(a - b) for a, b in zip(shown, shown[1:])), 7)
        self.assertAlmostEqual(max(shown), 62, delta=2, msg="lasting heat is still told")
        self.assertAlmostEqual(shown[-1], 36, delta=2)

    def test_a_sensor_that_goes_quiet_starts_over(self) -> None:
        parser = LoadParser()
        lines = [f"cpu  {i} 0 0 {i} 0 0 0 0 0 0||{heat}|" for i, heat in enumerate(("40", "40", "", "80"))]
        self.assertEqual([load and load.cpu_temp for load in map(parser.feed, lines)], [None, 40, None, 80])

    def test_waiting_for_storage_is_idle_and_guests_count_once(self) -> None:
        self.assertEqual(self._second("cpu  25 0 0 50 25 0 0 0 25 0|||").cpu, 25)

    def test_anything_else_is_passed_over(self) -> None:
        parser = LoadParser()
        same = "cpu  30 0 0 70 0 0 0 0 0 0|||"
        for line in ("", "error: closed", "cpu|||", "cpu  1 2|||", "cpu0 1 2 3 4 5|||", same, same):
            self.assertIsNone(parser.feed(line), line)


@unittest.skipUnless(_SH, "needs a POSIX shell")
class LoadScriptTests(unittest.TestCase):
    def _run(self, files: dict[str, str]) -> list[str]:
        """Two rounds of the real script on a pretend phone."""
        with tempfile.TemporaryDirectory() as folder:
            for name, text in {"proc/stat": "cpu  0 0 0 0 0 0 0 0 0 0\ncpu0 1 1 1 1\n", **files}.items():
                path = pathlib.Path(folder, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="ascii", newline="\n")
            stubs = 'sleep() { [ $again ] && exit; again=1; echo "cpu  10 0 0 30 0 0 0 0 0 0" > proc/stat; }\n'
            script = LOAD_SCRIPT.replace("/sys/", "sys/").replace("/proc/", "proc/")
            done = subprocess.run([_SH, "-c", stubs + script], cwd=folder, capture_output=True, text=True, timeout=20)
            return done.stdout.splitlines()

    def _load(self, files: dict[str, str]) -> PhoneLoad:
        parser = LoadParser()
        first, second = [parser.feed(line) for line in self._run(files)]
        self.assertIsNone(first)
        return second

    @staticmethod
    def _zones(**sensors: int) -> dict[str, str]:
        return {
            f"sys/class/thermal/thermal_zone{i}/{file}": f"{text}\n"
            for i, (name, value) in enumerate(sensors.items())
            for file, text in (("type", name.replace("_", "-")), ("temp", value))
        }

    def test_picks_the_right_sensors_on_each_chip(self) -> None:
        snapdragon = self._zones(battery=29100, cpu_1_1_usr=63100, cpu_0_0_usr=57700, gpuss_0_usr=48800, ddr_usr=99000)
        self.assertEqual(
            self._load({**snapdragon, "sys/class/kgsl/kgsl-3d0/gpu_busy_percentage": "23 %\n"}), PhoneLoad(25, 23, 60, 49)
        )
        exynos = self._zones(BIG=71000, LITTLE=55000, G3D=60000, ISP=90000)
        self.assertEqual(self._load({**exynos, "sys/kernel/gpu/gpu_busy": "7%\n"}), PhoneLoad(25, 7, 63, 60))
        mediatek = self._zones(mtktscpu=66000, mtktsgpu=52000, mtktsbattery=80000)
        self.assertEqual(self._load({**mediatek, "sys/kernel/ged/hal/gpu_utilization": "41 0 59\n"}), PhoneLoad(25, 41, 66, 52))

    def test_a_phone_that_hides_its_sensors_still_tells_the_cpu(self) -> None:
        self.assertEqual(self._load({}), PhoneLoad(cpu=25))


if __name__ == "__main__":
    unittest.main()
