"""What the settings page's Đồ họa tab sets: which processor decodes and draws the phone's picture, how long pictures are
held against stutter, and what the phone's own screen does meanwhile."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import List

PROCESSORS = ("auto", "cpu", "gpu")
VIDEO_BUFFERS = (0, 20, 50, 100)  # ms
_SCRCPY_ARGS = {
    "auto": [],  # scrcpy's own choice: the GPU where it can, the CPU for the rest
    "cpu": ["--hwdec=disabled", "--render-driver=software"],
    # Decoding stays on "auto": asked for by name, scrcpy quits on a PC whose GPU cannot decode the video.
    "gpu": ["--hwdec=auto", "--render-driver=direct3d11,direct3d12,direct3d,opengl"],
}


@dataclass(frozen=True, slots=True)
class GraphicsSettings:
    processor: str = "auto"
    stay_awake: bool = True  # the phone neither dims nor locks while it is mirrored
    screen_off: bool = False  # the phone's own screen is black while its picture goes on here
    video_buffer: int = 0  # ms every picture is held, so that late ones do not show as a stutter; 0 shows each at once

    @classmethod
    def from_json(cls, data: object) -> "GraphicsSettings":
        """Whatever is missing or damaged in the saved file falls back to its default."""
        saved = data if isinstance(data, dict) else {}
        default = cls()
        buffer = saved.get("video_buffer")

        def flag(name: str) -> bool:
            return saved[name] if isinstance(saved.get(name), bool) else getattr(default, name)

        return cls(
            processor=saved["processor"] if saved.get("processor") in PROCESSORS else default.processor,
            stay_awake=flag("stay_awake"),
            screen_off=flag("screen_off"),
            video_buffer=buffer if type(buffer) is int and buffer in VIDEO_BUFFERS else default.video_buffer,
        )

    def scrcpy_args(self) -> List[str]:
        buffer = [f"--video-buffer={self.video_buffer}"] if self.video_buffer else []
        return _SCRCPY_ARGS[self.processor] + buffer

    def same_mirror(self, other: "GraphicsSettings") -> bool:
        """Whether a mirror started with ``other`` already runs the way these settings ask for, or can be told to."""
        return replace(self, screen_off=other.screen_off) == other
