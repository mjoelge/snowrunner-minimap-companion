"""Short-lived single-use pairing codes -> revocable device sessions (optionally persisted as hashes)."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time


class Pairing:
    CODE_TTL = 600            # seconds a pairing code stays valid
    SESSION_TTL = 12 * 3600
    MAX_ATTEMPTS_PER_MIN = 10

    def __init__(self, clock=time.monotonic, path: str | None = None):
        """`path`: optional file persisting sessions across restarts. Only SHA-256 hashes of session
        tokens are stored, with wall-clock expiry."""
        self.clock = clock
        self.path = path
        self.lock = threading.Lock()
        self.codes: dict[str, float] = {}          # code -> expiry (monotonic)
        self.sessions: dict[str, dict] = {}        # sha256(sid) -> {expires(wall), ip, created, id}
        self.attempts: dict[str, list[float]] = {}
        self._t0 = clock()
        if path and os.path.exists(path):
            try:
                with open(path) as f:
                    self.sessions = {k: v for k, v in json.load(f).items() if v["expires"] > time.time()}
            except (OSError, ValueError, KeyError, AttributeError):
                self.sessions = {}

    @staticmethod
    def _h(sid: str) -> str:
        return hashlib.sha256(sid.encode()).hexdigest()

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.sessions, f)
        os.replace(tmp, self.path)

    def issue(self) -> str:
        code = secrets.token_urlsafe(12)
        with self.lock:
            now = self.clock()
            self.codes = {c: e for c, e in self.codes.items() if e > now}
            self.codes[code] = now + self.CODE_TTL
        return code

    def redeem(self, code: str, ip: str) -> str | None:
        with self.lock:
            now = self.clock()
            att = [t for t in self.attempts.get(ip, []) if t > now - 60]
            att.append(now)
            self.attempts[ip] = att
            if len(att) > self.MAX_ATTEMPTS_PER_MIN:
                return None
            match = next((c for c in self.codes if hmac.compare_digest(c, code)), None)
            if match is None or self.codes[match] < now:
                return None
            del self.codes[match]                  # single use
            sid = secrets.token_urlsafe(32)
            self.sessions[self._h(sid)] = {"expires": self._wall() + self.SESSION_TTL,
                                           "ip": ip, "created": time.time(), "id": secrets.token_hex(4)}
            self._save()
            return sid

    def valid_session(self, sid: str | None) -> bool:
        if not sid:
            return False
        with self.lock:
            k = self._h(sid)
            s = self.sessions.get(k)
            if not s:
                return False
            if s["expires"] < self._wall():
                del self.sessions[k]
                self._save()
                return False
            return True

    def _wall(self) -> float:
        # wall clock, shifted by the injected monotonic clock so tests can advance time
        return time.time() + (self.clock() - self._t0)

    def revoke(self, sid: str | None):
        with self.lock:
            if self.sessions.pop(self._h(sid or ""), None):
                self._save()

    def devices(self) -> list[dict]:
        with self.lock:
            return [{"id": s["id"], "ip": s["ip"], "created": int(s["created"])} for s in self.sessions.values()]
