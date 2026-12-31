"""What the kinds of camera pan share: k7xd_pan.K7xdPanCamera and batkey_pan.BatkeyPanCamera."""

from __future__ import annotations

import struct
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PcmPoint:
    x: float
    y: float


# The settings page's kinds of camera pan, the first being the default.
PAN_CURVES = ("k7xd", "batkey")


def single(value: float) -> float:
    """Round to single precision, which both apps reckon in: near a whole pixel it decides which one it is."""
    return struct.unpack("f", struct.pack("f", value))[0]
