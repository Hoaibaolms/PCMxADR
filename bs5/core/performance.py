"""What the settings page's Hiệu suất tab sets: how the phone's picture is encoded, limited and drawn, and how the camera
pan answers the mouse."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

from bs5.core.spline import PAN_CURVES

MAX_BIT_RATE = 30  # Mbps
AUTO_BIT_RATE = 8  # Mbps, what scrcpy uses when it is not told
MAX_FPS = 120
CODECS = ("auto", "h264", "h265")


@dataclass(frozen=True, slots=True)
class PerformanceSettings:
    auto_bit_rate: bool = True
    bit_rate: int = AUTO_BIT_RATE  # Mbps; 0 leaves it to scrcpy, like auto_bit_rate
    codec: str = "auto"  # auto = scrcpy's own choice, H.264
    max_fps: int = 60  # 0 = as many as the phone draws
    vsync: bool = True
    show_fps: bool = False
    pan_curve: str = "k7xd"  # one of PAN_CURVES

    @classmethod
    def from_json(cls, data: object) -> "PerformanceSettings":
        """Whatever is missing or damaged in the saved file falls back to its default."""
        saved = data if isinstance(data, dict) else {}
        default = cls()

        def flag(name: str) -> bool:
            return saved[name] if isinstance(saved.get(name), bool) else getattr(default, name)

        def number(name: str, top: int) -> int:
            return max(0, min(top, saved[name])) if type(saved.get(name)) is int else getattr(default, name)

        return cls(
            auto_bit_rate=flag("auto_bit_rate"),
            bit_rate=number("bit_rate", MAX_BIT_RATE),
            codec=saved["codec"] if saved.get("codec") in CODECS else default.codec,
            max_fps=number("max_fps", MAX_FPS),
            vsync=flag("vsync"),
            show_fps=flag("show_fps"),
            pan_curve=saved["pan_curve"] if saved.get("pan_curve") in PAN_CURVES else default.pan_curve,
        )

    def scrcpy_args(self) -> List[str]:
        args = []
        if self.bit_rate and not self.auto_bit_rate:
            args.append(f"--video-bit-rate={self.bit_rate}M")
        if self.codec == "h265":
            args.append("--video-codec=h265")
        if self.max_fps:
            args.append(f"--max-fps={self.max_fps}")
        return args

    def scrcpy_env(self) -> dict:
        """scrcpy has no option for it, but SDL, which draws its picture, reads this."""
        return {"SDL_RENDER_VSYNC": "1" if self.vsync else "0"}

    def same_mirror(self, other: "PerformanceSettings") -> bool:
        """Whether a mirror started with ``other`` already runs the way these settings ask for."""
        return (self.scrcpy_args(), self.vsync) == (other.scrcpy_args(), other.vsync)
