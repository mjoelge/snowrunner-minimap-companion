"""Windows read-only process access (ctypes, no extra dependencies). Same interface as procmem.Process.

Only PROCESS_VM_READ | PROCESS_QUERY_LIMITED_INFORMATION is requested: the handle cannot write, debug,
suspend or change memory protection. Failures degrade to None / empty reads like the Linux reader.
"""
from __future__ import annotations

import ctypes
import os
import struct
from ctypes import wintypes

from .procmem import EXE_NAME, USER_SPACE_END, Region

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS, TH32CS_SNAPMODULE, TH32CS_SNAPMODULE32 = 0x2, 0x8, 0x10
MEM_COMMIT, MEM_IMAGE = 0x1000, 0x1000000
PAGE_NOACCESS, PAGE_GUARD = 0x01, 0x100
STILL_ACTIVE = 259
INVALID_HANDLE = ctypes.c_void_p(-1).value
PAGE = 0x1000

_PERMS = {0x02: "r--p", 0x04: "rw-p", 0x08: "rw-p", 0x10: "--xp", 0x20: "r-xp", 0x40: "rwxp", 0x80: "rwxp"}


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]


class MODULEENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("th32ModuleID", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("GlblcntUsage", wintypes.DWORD), ("ProccntUsage", wintypes.DWORD),
                ("modBaseAddr", ctypes.c_void_p), ("modBaseSize", wintypes.DWORD), ("hModule", wintypes.HMODULE),
                ("szModule", ctypes.c_wchar * 256), ("szExePath", ctypes.c_wchar * 260)]


class MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                ("AllocationProtect", wintypes.DWORD), ("PartitionId", wintypes.WORD),
                ("RegionSize", ctypes.c_size_t), ("State", wintypes.DWORD), ("Protect", wintypes.DWORD),
                ("Type", wintypes.DWORD)]


_k32 = None


def k32():
    global _k32
    if _k32 is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.ReadProcessMemory.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                        ctypes.POINTER(ctypes.c_size_t)]
        k.ReadProcessMemory.restype = wintypes.BOOL
        k.VirtualQueryEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(MEMORY_BASIC_INFORMATION),
                                     ctypes.c_size_t]
        k.VirtualQueryEx.restype = ctypes.c_size_t
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k.Module32FirstW.argtypes = k.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
        k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                 ctypes.POINTER(wintypes.DWORD)]
        _k32 = k
    return _k32


def find_pids(exe_name: str = EXE_NAME) -> list[int]:
    k = k32()
    snap = k.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE:
        return []
    out = []
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.szExeFile.lower() == exe_name.lower():
                out.append(int(e.th32ProcessID))
            ok = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return sorted(out)


class WinProcess:
    """Read-only handle on a Windows process. Raises PermissionError if Windows refuses."""

    def __init__(self, pid: int):
        k = k32()
        self.pid = pid
        self._h = k.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not self._h:
            err = ctypes.get_last_error()
            if err == 5:                                   # ERROR_ACCESS_DENIED
                raise PermissionError(err, "OpenProcess denied")
            raise OSError(err, "OpenProcess failed")
        self.start_time = self._creation_time()
        self.path = self._image_path()
        self._module: tuple[int, int] | None = None

    def _creation_time(self) -> int:
        c, e, kt, ut = (wintypes.FILETIME() for _ in range(4))
        if not k32().GetProcessTimes(self._h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
            return 0
        return (c.dwHighDateTime << 32) | c.dwLowDateTime

    def _image_path(self) -> str:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(len(buf))
        return buf.value if k32().QueryFullProcessImageNameW(self._h, 0, buf, ctypes.byref(n)) else ""

    def close(self) -> None:
        if self._h:
            k32().CloseHandle(self._h)
            self._h = None

    def alive(self) -> bool:
        if not self._h:
            return False
        code = wintypes.DWORD()
        return bool(k32().GetExitCodeProcess(self._h, ctypes.byref(code))) and code.value == STILL_ACTIVE

    def module(self, name: str = EXE_NAME) -> tuple[int, int] | None:
        """(base, size) of the loaded module named `name`."""
        k = k32()
        snap = k.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, self.pid)
        if not snap or snap == INVALID_HANDLE:
            return None
        try:
            e = MODULEENTRY32W()
            e.dwSize = ctypes.sizeof(e)
            ok = k.Module32FirstW(snap, ctypes.byref(e))
            while ok:
                if e.szModule.lower() == name.lower():
                    self._module = (int(e.modBaseAddr), int(e.modBaseSize))
                    return self._module
                ok = k.Module32NextW(snap, ctypes.byref(e))
        finally:
            k.CloseHandle(snap)
        return None

    def regions(self) -> list[Region]:
        """Committed, accessible regions. The exe image's regions carry its path (as /proc/pid/maps would)."""
        k = k32()
        out, addr = [], 0
        mbi = MEMORY_BASIC_INFORMATION()
        mod = self._module or self.module(os.path.basename(self.path) or EXE_NAME)
        while addr < USER_SPACE_END:
            if not k.VirtualQueryEx(self._h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
                break
            base, size = int(mbi.BaseAddress or 0), int(mbi.RegionSize)
            if size <= 0:
                break
            prot = mbi.Protect
            if mbi.State == MEM_COMMIT and not prot & (PAGE_GUARD | PAGE_NOACCESS) and (prot & 0xFF) in _PERMS:
                in_mod = mod and mbi.Type == MEM_IMAGE and mod[0] <= base < mod[0] + mod[1]
                out.append(Region(base, base + size, _PERMS[prot & 0xFF], self.path if in_mod else ""))
            addr = base + size
        return out

    def _rpm(self, addr: int, n: int) -> tuple[bool, bytes]:
        buf = ctypes.create_string_buffer(n)
        got = ctypes.c_size_t(0)
        ok = k32().ReadProcessMemory(self._h, ctypes.c_void_p(addr), buf, n, ctypes.byref(got))
        return bool(ok), buf.raw[: got.value]

    def read(self, addr: int, n: int) -> bytes | None:
        if not self._h or not 0 < addr < USER_SPACE_END or n <= 0:
            return None
        ok, b = self._rpm(addr, n)
        return b if ok and len(b) == n else None

    def read_partial(self, addr: int, n: int) -> bytes:
        """As many bytes as are readable from `addr` (stops at the first unreadable page)."""
        if not self._h or not 0 < addr < USER_SPACE_END or n <= 0:
            return b""
        ok, b = self._rpm(addr, n)
        if ok:
            return b
        out, a, end = bytearray(), addr, addr + n
        while a < end:                                     # page by page up to the first hole
            step = min(end, (a // PAGE + 1) * PAGE) - a
            ok, b = self._rpm(a, step)
            if not ok:
                break
            out += b
            a += step
        return bytes(out)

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
