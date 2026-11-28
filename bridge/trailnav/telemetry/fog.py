"""Read the named sslFOG_OF_WAR grid in the attached game. No writes or process stops."""
from __future__ import annotations

import struct
import threading

from ..maps.exploration import COVERED, Exploration
from .pe import vtables_for

RTTI = ".?AU?$sslHOST_WRAPPER@VsslFOG_OF_WAR@@@@"


class SessionFog:
    def __init__(self, proc, image):
        self.proc = proc
        tables = [v for v, off in vtables_for(image, RTTI) if off == 0]
        self.table = tables[0] if len(tables) == 1 else None
        self.level = None
        self.snapshot = (None, COVERED)
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True, name="session-fog")
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self.thread.join()

    def get(self, level):
        self.level = level
        current, grid = self.snapshot
        return grid if level and current == level else COVERED

    def _header(self, addr, level):
        b = self.proc.read(addr, 80)
        if not b or struct.unpack_from("<Q", b)[0] != self.table:
            return None
        ptr, w, h, *bounds = struct.unpack_from("<Q2I4f", b, 16)
        name = level.encode("ascii") + b"\0"
        if struct.unpack_from("<I", b, 48)[0] != len(name) - 1 or not (1 <= w <= 4096 and 1 <= h <= 4096):
            return None
        actual = b[56:56+len(name)] if len(name) <= 16 else self.proc.read(struct.unpack_from("<Q", b, 56)[0], len(name))
        if actual != name:
            return None
        return ptr, w, h, tuple(bounds)

    def _find(self, level):
        needle = struct.pack("<Q", self.table)
        found = []
        for region in self.proc.regions():
            if not region.perms.startswith("rw") or region.path not in ("", "[heap]"):
                continue
            for addr in range(region.start, region.end, 4 << 20):
                if self.stop_event.is_set() or level != self.level:
                    return []
                data = self.proc.read_partial(addr, min(4 << 20, region.end - addr))
                offset = data.find(needle)
                while offset >= 0:
                    if offset % 8 == 0 and self._header(addr + offset, level):
                        found.append(addr + offset)
                    offset = data.find(needle, offset + 1)
        return found

    def _run(self):
        import time
        addresses, previous, rescan = [], None, 0
        while not self.stop_event.is_set():
            level = self.level
            grid = COVERED
            try:
                if level and self.table:
                    if level != previous or time.monotonic() >= rescan:
                        addresses = self._find(level)
                        previous = level
                        rescan = time.monotonic() + (30 if addresses else 5)
                    # Ambiguous owners (e.g. while changing sessions) must not reveal either map.
                    if len(addresses) == 1:
                        addr = addresses[0]
                        header = self._header(addr, level)
                        if header:
                            ptr, w, h, bounds = header
                            cells = self.proc.read(ptr, w*h)
                            if cells is not None and self._header(addr, level) == header:
                                grid = Exploration.from_grid((w,h), bounds, cells)
                        else:
                            rescan = 0
            except (OSError, ValueError, OverflowError):
                pass
            self.snapshot = level, grid
            self.stop_event.wait(1)
