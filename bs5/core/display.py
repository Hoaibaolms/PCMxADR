"""What the settings page's Hiển thị tab sets: how large the phone's picture is sent."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

READY_MADE = (720, 900, 1080, 1600)  # max sizes always offered
MIN_SIZE, MAX_SIZE = 240, 3840


@dataclass(frozen=True, slots=True)
class DisplaySettings:
    """A max size limits the picture's longest side; it keeps the phone's shape."""

    custom: Tuple[int, ...] = ()  # the max sizes the user added
    chosen: Optional[int] = None  # one of READY_MADE or of custom; None = as the phone is

    @classmethod
    def from_json(cls, data: object) -> "DisplaySettings":
        """Whatever is missing or damaged in the saved file falls back to its default."""
        saved = data if isinstance(data, dict) else {}
        sizes, chosen = saved.get("custom"), saved.get("chosen")
        custom = tuple(
            dict.fromkeys(
                size
                for size in (sizes if isinstance(sizes, list) else ())
                if type(size) is int and MIN_SIZE <= size <= MAX_SIZE and size not in READY_MADE
            )
        )
        return cls(custom, chosen if type(chosen) is int and chosen in (*READY_MADE, *custom) else None)

    def scrcpy_args(self) -> List[str]:
        return [f"--max-size={self.chosen}"] if self.chosen else []

    def same_mirror(self, other: "DisplaySettings") -> bool:
        """Whether a mirror started with ``other`` already looks the way these settings ask for."""
        return self.chosen == other.chosen
