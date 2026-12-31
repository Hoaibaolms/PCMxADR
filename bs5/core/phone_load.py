"""How busy and how hot the phone's CPU and GPU are, read over ``adb shell`` without root."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Tuple

# Prints "first line of /proc/stat|GPU busy|CPU temperatures|GPU temperatures" every 2 seconds, a part staying empty
# when the phone keeps it to itself. Only the shell's own commands read the files, so the game hardly notices.
# Which sensor is which stands in its name: cpu-1-3-usr and gpuss-0-usr on Snapdragon, BIG and G3D on Exynos and Tensor,
# mtktscpu and mtktsgpu on MediaTek. The shell's own echo fails and ends the loop once the PC side is gone.
LOAD_SCRIPT = (
    "exec 2>/dev/null; cpu=; gpu=; busy=; "
    "for zone in /sys/class/thermal/thermal_zone*; do name=; read name < $zone/type; case $name in "
    '*cpu*|*CPU*|BIG|MID|LITTLE) cpu="$cpu $zone/temp";; *gpu*|*GPU*|G3D) gpu="$gpu $zone/temp";; esac; done; '
    "for file in /sys/class/kgsl/kgsl-3d0/gpu_busy_percentage /sys/kernel/gpu/gpu_busy "
    "/sys/class/misc/mali0/device/utilization /sys/kernel/ged/hal/gpu_utilization; do "
    "read value < $file && busy=$file && break; done; "
    "while read stat < /proc/stat; use=; [ $busy ] && read use < $busy; "
    'hot=; for file in $cpu; do read value < $file && hot="$hot $value"; done; '
    'warm=; for file in $gpu; do read value < $file && warm="$warm $value"; done; '
    'echo "$stat|$use|$hot|$warm"; do sleep 2; done'
)

_NUMBER = re.compile(r"-?\d+")
# How far the shown temperature moves towards each new reading. A single core jumps by 30 °C within half a second
# of getting work, and back as fast; the chip itself needs several seconds, which is what 0.25 every 2 seconds follows.
_HEAT_STEP = 0.25


@dataclass(frozen=True, slots=True)
class PhoneLoad:
    """None is what the phone does not tell."""

    cpu: Optional[int] = None  # %
    gpu: Optional[int] = None  # %
    cpu_temp: Optional[int] = None  # °C
    gpu_temp: Optional[int] = None  # °C


def _average(text: str) -> Optional[float]:
    """All sensors together in °C; most phones count in thousandths, a few in whole degrees."""
    values = [int(n) for n in _NUMBER.findall(text)]
    degrees = [v / 1000 if abs(v) >= 1000 else v for v in values]
    real = [d for d in degrees if 0 < d < 150]  # a sensor that is switched off says 0 or -274
    return sum(real) / len(real) if real else None


def _follow(shown: Optional[float], now: Optional[float]) -> Optional[float]:
    return now if shown is None or now is None else shown + (now - shown) * _HEAT_STEP


class LoadParser:
    """Reads what ``LOAD_SCRIPT`` prints. The CPU only counts its time, so how busy it was takes two lines."""

    def __init__(self) -> None:
        self._times: Optional[Tuple[int, int]] = None  # (busy, all) since the phone started
        self._cpu_temp: Optional[float] = None
        self._gpu_temp: Optional[float] = None

    def feed(self, line: str) -> Optional[PhoneLoad]:
        parts = line.split("|")
        if len(parts) != 4 or not parts[0].startswith("cpu "):
            return None
        # user nice system idle iowait irq softirq steal; what follows is already part of user and nice.
        times = [int(n) for n in _NUMBER.findall(parts[0])[:8]]
        if len(times) < 5:
            return None
        self._cpu_temp = _follow(self._cpu_temp, _average(parts[2]))
        self._gpu_temp = _follow(self._gpu_temp, _average(parts[3]))
        total = sum(times)
        before, self._times = self._times, (total - times[3] - times[4], total)
        if before is None or total <= before[1]:
            return None
        cpu = round(100 * (self._times[0] - before[0]) / (total - before[1]))
        gpu = _NUMBER.search(parts[1])
        return PhoneLoad(
            max(0, min(100, cpu)),
            max(0, min(100, int(gpu.group()))) if gpu else None,
            None if self._cpu_temp is None else round(self._cpu_temp),
            None if self._gpu_temp is None else round(self._gpu_temp),
        )
