"""Multiplayer session member names (read-only, best effort).

The game's online SDK keeps session members as small JSON records in its heap, e.g.
  {"userId":"<steamid64>","provider":1,"platform":0,"nickname":"<name>"}
(observed on build 26218478 in a 2-player co-op session). We read nicknames only; user IDs are used
in-process to recognise the local player and are never published.

Freed copies can linger in memory, so names are only attached to a truck when the match is
unambiguous (one remote name and one remote driven truck); otherwise clients get the name list.
"""
from __future__ import annotations

import os
import re
import threading
import time

_MEMBER = re.compile(rb'\{"userId":"(\d{5,20})","provider":\d{1,3},"platform":\d{1,3},"nickname":"([^"\\]{1,64})"\}')
CHUNK = 1 << 24
FULL_EVERY_S = 120.0
QUICK_EVERY_S = 10.0


def local_steam_id() -> str | None:
    """SteamID64 of the most recent Steam login on this machine (Linux/Windows Steam config)."""
    from ..maps.inventory import steam_roots
    cands = [os.path.join(r, "config", "loginusers.vdf") for r in steam_roots()]
    for p in cands:
        try:
            txt = open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        users = re.findall(r'"(\d{17})"\s*\{([^}]*)\}', txt)
        for sid, body in users:
            if re.search(r'"MostRecent"\s*"1"', body):
                return sid
        if len(users) == 1:
            return users[0][0]
    return None


class SessionNames:
    def __init__(self, proc, log=print, local_id: str | None = None):
        self.proc, self.log = proc, log
        self.local_id = local_id if local_id is not None else local_steam_id()
        self.members: dict[str, str] = {}          # userId -> nickname (in-process only)
        self._hot: set[int] = set()                # chunk addresses that held records
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="session-names", daemon=True)
        self._lock = threading.Lock()

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()

    def remote_names(self) -> list[str]:
        with self._lock:
            return sorted({n for uid, n in self.members.items() if uid != self.local_id})

    def _scan(self, chunks: list[tuple[int, int]]) -> tuple[dict[str, str], set[int]]:
        found, hot = {}, set()
        for addr, n in chunks:
            if self._stop.is_set():
                break
            b = self.proc.read_partial(addr, n)
            if b"nickname" in b:
                for m in _MEMBER.finditer(b):
                    found[m.group(1).decode()] = m.group(2).decode("utf-8", "replace")
                    hot.add(addr)
            time.sleep(0.002)                      # stay gentle on the game
        return found, hot

    def _all_chunks(self) -> list[tuple[int, int]]:
        out = []
        for r in self.proc.regions():
            if r.perms.startswith("rw") and r.size < (1 << 31):
                for off in range(0, r.size, CHUNK):
                    out.append((r.start + off, min(CHUNK, r.size - off)))
        return out

    def _run(self):
        last_full = 0.0
        while not self._stop.is_set():
            try:
                now = time.monotonic()
                if now - last_full > FULL_EVERY_S or not self._hot:
                    found, hot = self._scan(self._all_chunks())
                    last_full = time.monotonic()
                    self._hot = hot
                else:
                    found, _ = self._scan([(a, CHUNK) for a in sorted(self._hot)])
                with self._lock:
                    self.members = found
            except Exception as e:                 # never take the bridge down
                self.log(f"session names: {e!r}")
            self._stop.wait(QUICK_EVERY_S)
