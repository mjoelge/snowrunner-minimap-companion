"""Deterministic non-live providers. Always labelled `mock` / `replay`; never `live`."""
from __future__ import annotations

import json
import math
import time

from .base import Pose, TelemetryProvider, TelemetryState, norm_heading


class MockProvider(TelemetryProvider):
    """Drives a circle of `radius` m around (cx, cy) on `level` at `speed` m/s."""
    source = "mock"

    def __init__(self, level="mock_level", cx=0.0, cy=0.0, radius=150.0, speed=8.0, clock=time.monotonic,
                 truck_model=None, trailer=None, cargo=None):
        self.level, self.cx, self.cy, self.r, self.v = level, cx, cy, radius, speed
        self.clock = clock
        self.t0 = clock()
        # optional drawing demo: (trailer class, hitch distance m) towed behind; [(cargo class, metres ahead of centre)]
        self.truck_model, self.trailer, self.cargo = truck_model, trailer, cargo or []

    def _at(self, a):
        e, n = self.cx + self.r * math.cos(a), self.cy + self.r * math.sin(a)
        return e, n, norm_heading(math.degrees(math.atan2(-math.sin(a), math.cos(a))))

    def sample(self) -> TelemetryState:
        t = self.clock() - self.t0
        a = t * self.v / self.r                      # radians travelled (counter-clockwise from east)
        e, n = self.cx + self.r * math.cos(a), self.cy + self.r * math.sin(a)
        # moving CCW: velocity direction = (-sin a, cos a) in (east, north)
        hdg = norm_heading(math.degrees(math.atan2(-math.sin(a), math.cos(a))))
        st = TelemetryState("mock", "driving", levelId=self.level,
                            pose=Pose(e, n, 0.0, hdg, self.v), truckKey="mock", sessionId="mock")
        if self.truck_model:
            st.truckModel = self.truck_model
            st.vehicles, st.cargo = [], []
            if self.trailer:
                te, tn, th = self._at(a - self.trailer[1] / self.r)
                st.vehicles.append({"id": "mock-trailer", "eastM": round(te, 2), "northM": round(tn, 2),
                                    "elevationM": 0.0, "headingDeg": round(th, 1), "kind": "parked",
                                    "model": self.trailer[0]})
            for i, (cls, ahead) in enumerate(self.cargo):
                ce, cn, ch = self._at(a + ahead / self.r)
                st.cargo.append({"id": f"mock-cargo-{i}", "model": cls, "eastM": round(ce, 2),
                                 "northM": round(cn, 2), "headingDeg": round(ch, 1), "on": "self"})
        return st


class ReplayProvider(TelemetryProvider):
    """Replays a JSONL trace recorded by `serve --record` (wire-format lines), looping."""
    source = "replay"

    def __init__(self, path: str, clock=time.monotonic):
        self.rows = []
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                d = json.loads(line)
                if d.get("pose") and d.get("valid"):
                    self.rows.append(d)
        if not self.rows:
            raise ValueError("replay trace has no valid samples")
        self.clock = clock
        self.t0 = clock()
        self.start_ms = self.rows[0]["capturedAtUnixMs"]
        self.span_ms = max(1, self.rows[-1]["capturedAtUnixMs"] - self.start_ms)

    def sample(self) -> TelemetryState:
        el = ((self.clock() - self.t0) * 1000) % self.span_ms
        target = self.start_ms + el
        row = self.rows[0]
        for r in self.rows:                       # traces are small; linear is fine
            if r["capturedAtUnixMs"] > target:
                break
            row = r
        p = row["pose"]
        return TelemetryState("replay", "driving", levelId=row["levelId"],
                              pose=Pose(p["eastM"], p["northM"], p["elevationM"], p["headingDeg"],
                                        p.get("speedMps")),
                              truckKey=row.get("truckKey"), sessionId="replay")
