"""Read-only access to another process's memory.

Linux (incl. Wine/Proton games): opens /proc/<pid>/mem with O_RDONLY. The kernel
permits this for same-user processes when ptrace access is allowed
(yama ptrace_scope 0, or the reader is the parent/CAP_SYS_PTRACE). We never
attach, stop, write or change protections. If the kernel refuses, we report it.

Windows: OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_LIMITED_INFORMATION) + ReadProcessMemory, regions from
VirtualQueryEx, the module from a Toolhelp snapshot. Same read-only guarantees: no debug privileges, no
writes, no protection changes.
"""
from __future__ import annotations

import os
import re
import struct
import sys
from dataclasses import dataclass

EXE_NAME = "snowrunner.exe"
USER_SPACE_END = 0x7FFF_FFFF_FFFF


@dataclass(frozen=True)
class Region:
    start: int
    end: int
    perms: str
    path: str

    @property
    def size(self) -> int:
        return self.end - self.start


def find_game_pids(exe_name: str = EXE_NAME) -> list[int]:
    """PIDs whose command line names the game executable (Wine shows the Windows path)."""
    out = []
    if os.name == "nt":
        from . import winproc
        return winproc.find_pids(exe_name)
    if not sys.platform.startswith("linux"):
        return out
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open(f"/proc/{d}/cmdline", "rb") as f:
                cmd = f.read(4096)
        except OSError:
            continue
        argv0 = cmd.split(b"\0", 1)[0].decode(errors="replace").replace("\\", "/").lower()
        if argv0.endswith("/" + exe_name) or argv0 == exe_name:
            out.append(int(d))
    return sorted(out)


_MAPS_RE = re.compile(r"^([0-9a-f]+)-([0-9a-f]+) (\S{4}) \S+ \S+ \S+\s*(.*)$")


class Process:
    """Read-only handle on a process. Raises PermissionError if the kernel refuses."""

    def __new__(cls, pid: int):
        if os.name == "nt" and cls is Process:
            from . import winproc
            return winproc.WinProcess(pid)
        return super().__new__(cls)

    def __init__(self, pid: int):
        self.pid = pid
        self._fd = os.open(f"/proc/{pid}/mem", os.O_RDONLY)
        try:
            self.start_time = self._stat_start_time()
        except Exception:
            os.close(self._fd)
            raise

    def _stat_start_time(self) -> int:
        with open(f"/proc/{self.pid}/stat") as f:
            s = f.read()
        return int(s.rsplit(")", 1)[1].split()[19])

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def alive(self) -> bool:
        try:
            return self._stat_start_time() == self.start_time
        except OSError:
            return False

    def regions(self) -> list[Region]:
        out = []
        with open(f"/proc/{self.pid}/maps") as f:
            for line in f:
                m = _MAPS_RE.match(line.rstrip("\n"))
                if m:
                    out.append(Region(int(m[1], 16), int(m[2], 16), m[3], m[4]))
        return out

    def module(self, name: str = EXE_NAME) -> tuple[int, int] | None:
        """(base, size) of a PE image mapped from a file whose basename matches."""
        name = name.lower()
        regs = [r for r in self.regions() if os.path.basename(r.path).lower() == name]
        # Wine may also map the raw file elsewhere (e.g. a flat read-only view). The loaded image is
        # the mapping whose start equals the PE optional header's ImageBase (PE32+ at +24+24).
        fallback = None
        for r in sorted(regs, key=lambda r: r.size):
            hdr = self.read(r.start, 0x400)
            if not hdr or hdr[:2] != b"MZ":
                continue
            pe = struct.unpack_from("<I", hdr, 0x3C)[0]
            if pe + 24 + 64 > len(hdr) or hdr[pe:pe + 4] != b"PE\0\0":
                continue
            image_base = struct.unpack_from("<Q", hdr, pe + 24 + 24)[0]
            size_of_image = struct.unpack_from("<I", hdr, pe + 24 + 56)[0]
            if r.start == image_base:
                return r.start, size_of_image
            fallback = fallback or (r.start, size_of_image)
        return fallback

    def read(self, addr: int, n: int) -> bytes | None:
        if not 0 < addr < USER_SPACE_END or n <= 0:
            return None
        try:
            b = os.pread(self._fd, n, addr)
        except (OSError, OverflowError):
            return None
        return b if len(b) == n else None

    def read_partial(self, addr: int, n: int) -> bytes:
        if not 0 < addr < USER_SPACE_END or n <= 0:
            return b""
        try:
            return os.pread(self._fd, n, addr)
        except (OSError, OverflowError):
            return b""

    def u64(self, addr: int) -> int | None:
        b = self.read(addr, 8)
        return struct.unpack("<Q", b)[0] if b else None

    def u32(self, addr: int) -> int | None:
        b = self.read(addr, 4)
        return struct.unpack("<I", b)[0] if b else None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
