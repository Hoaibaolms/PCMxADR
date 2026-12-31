"""Where the phone picture sits inside the preview, and how preview pixels map onto the phone screen."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass(frozen=True, slots=True)
class TouchGeometry:
    video_width: int = 0
    video_height: int = 0
    turns: int = -1
    density_dpi: int = 0  # 0 = the phone did not say

    @property
    def can_map(self) -> bool:
        return self.video_width > 0 and self.video_height > 0 and self.turns >= 0


def compute_content_rect(
    width: float,
    height: float,
    video_width: int,
    video_height: int,
) -> Tuple[float, float, float, float]:
    """Largest centered rect with the video's aspect ratio, as (left, top, w, h)."""
    if width <= 0.0 or height <= 0.0 or video_width <= 0 or video_height <= 0:
        return 0.0, 0.0, 0.0, 0.0
    aspect = float(video_width) / float(video_height)
    image_w = min(width, height * aspect)
    image_h = min(height, width / aspect)
    if (
        (width - image_w) < 1.0
        and (height - image_h) < 1.0
        and abs((width / height) - aspect) / aspect <= 1.0 / max(width, height)
    ):
        return 0.0, 0.0, width, height
    return (width - image_w) * 0.5, (height - image_h) * 0.5, image_w, image_h


def map_normalized_point(x: float, y: float, turns: int) -> Tuple[float, float]:
    """Rotate a point by clockwise quarter turns. A point outside [0..1] stays outside: the camera finger goes there."""
    t = turns % 4
    if t == 1:
        return y, 1.0 - x
    if t == 2:
        return 1.0 - x, 1.0 - y
    if t == 3:
        return 1.0 - y, x
    return x, y


def map_direct_touch_pixel(
    px: float,
    py: float,
    view_w: float,
    view_h: float,
    geometry: TouchGeometry,
    *,
    clamp_outside: bool = False,
    edge_px: float = 2.0,
    bottom_edge_px: float = 14.0,
) -> Optional[Tuple[float, float]]:
    """Map preview pixels to [0..1] phone space, forgiving presses just past an edge.

    The bottom edge forgives more: the swipe-up gesture starts there.
    """
    if not geometry.can_map:
        return None
    left, top, rect_w, rect_h = compute_content_rect(view_w, view_h, geometry.video_width, geometry.video_height)
    if rect_w <= 0.0 or rect_h <= 0.0:
        return None
    if not clamp_outside:
        if px < (left - edge_px) or px > (left + rect_w + edge_px):
            return None
        if py < (top - edge_px) or py > (top + rect_h + bottom_edge_px):
            return None
    nx = max(0.0, min(1.0, (px - left) / rect_w))
    ny = max(0.0, min(1.0, (py - top) / rect_h))
    return map_normalized_point(nx, ny, geometry.turns)
