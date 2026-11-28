"""Planar helpers in the public east/north frame."""
from __future__ import annotations

import math

from ..telemetry.base import norm_heading


def distance_bearing(e0: float, n0: float, e1: float, n1: float) -> tuple[float, float]:
    de, dn = e1 - e0, n1 - n0
    return math.hypot(de, dn), norm_heading(math.degrees(math.atan2(de, dn)))
