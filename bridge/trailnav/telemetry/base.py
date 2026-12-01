"""Telemetry contract shared by all providers. Game-native layouts never leave the adapters."""
from __future__ import annotations

import math
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field

SOURCES = ("live", "replay", "mock", "saved_snapshot")
STATUSES = ("game_not_running", "connecting", "loading", "driving", "paused", "garage",
            "unsupported_build", "telemetry_unavailable", "error")


@dataclass
class Pose:
    """Public convention: east/north/up metres; heading clockwise from map north in [0, 360)."""
    eastM: float
    northM: float
    elevationM: float
    headingDeg: float
    speedMps: float | None = None

    def valid(self) -> bool:
        vals = [self.eastM, self.northM, self.elevationM, self.headingDeg]
        if self.speedMps is not None:
            vals.append(self.speedMps)
        return all(math.isfinite(v) for v in vals) and 0 <= self.headingDeg < 360 and \
            (self.speedMps is None or self.speedMps >= 0)


@dataclass
class TelemetryState:
    source: str
    status: str
    levelId: str | None = None
    pose: Pose | None = None
    truckKey: str | None = None          # opaque per-truck identity, changes on vehicle switch
    sessionId: str | None = None         # changes when the game process changes
    gameBuild: str | None = None
    reasons: list[str] = field(default_factory=list)
    truckModel: str | None = None        # the game's class name of the driven truck (e.g. chevrolet_ck1500)
    truckOrigin: list[float] | None = None   # [forward, left] m from the pose to the drawing's origin (see game.py)
    # other vehicles on the level (public frame): [{id, eastM, northM, headingDeg, kind: player|parked, model?}]
    vehicles: list[dict] | None = None
    # cargo loaded on vehicles: [{id, model, eastM, northM, headingDeg, on: vehicle id | "self"}]
    cargo: list[dict] | None = None
    sessionPlayers: list[str] | None = None   # remote multiplayer nicknames (best effort), never IDs
    gameRoute: list[dict] | None = None       # destination points placed on the in-game map (local player)
    gameRouteStatus: str | None = None        # "ok" | "not_found" (why gameRoute is missing)
    capturedMono: float = field(default_factory=time.monotonic)
    capturedAtUnixMs: int = field(default_factory=lambda: int(time.time() * 1000))

    def __post_init__(self):
        if self.source not in SOURCES:
            raise ValueError(f"bad source {self.source}")
        if self.status not in STATUSES:
            raise ValueError(f"bad status {self.status}")

    @property
    def valid(self) -> bool:
        return self.status == "driving" and self.pose is not None and self.pose.valid() \
            and self.levelId is not None

    def to_wire(self) -> dict:
        d = asdict(self)
        d.pop("capturedMono")
        d["valid"] = self.valid
        if not self.valid:
            # never publish a pose that failed validation
            d["pose"] = None if self.pose is None or not self.pose.valid() else d["pose"]
            d["vehicles"] = None
            d["cargo"] = None
            d["gameRoute"] = None
        return d


def norm_heading(deg: float) -> float:
    h = math.fmod(deg, 360.0)
    if h < 0:
        h += 360.0
    return 0.0 if h >= 360.0 else h


def angle_diff(a: float, b: float) -> float:
    """Shortest signed difference b - a in (-180, 180]."""
    d = math.fmod(b - a, 360.0)
    if d <= -180:
        d += 360
    elif d > 180:
        d -= 360
    return d


class TelemetryProvider(ABC):
    source: str = "mock"

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    @abstractmethod
    def sample(self) -> TelemetryState:
        """Return the latest state. Must not block for long; never raise for game absence."""

    def diagnostics(self) -> dict:
        return {"source": self.source}
