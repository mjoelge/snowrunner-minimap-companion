"""Windows process reader against this very process (runs on Windows only, e.g. in CI)."""
import ctypes
import os
import sys

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows only")


def test_reads_own_memory():
    from trailnav.telemetry import winproc
    from trailnav.telemetry.procmem import Process
    marker = ctypes.create_string_buffer(b"trailnav-winproc-marker\0" * 4)
    addr = ctypes.addressof(marker)
    exe = os.path.basename(sys.executable)
    assert os.getpid() in winproc.find_pids(exe)
    p = Process(os.getpid())
    assert isinstance(p, winproc.WinProcess) and p.alive() and p.start_time
    assert p.read(addr, 23) == b"trailnav-winproc-marker"
    assert p.read_partial(addr, 23) == b"trailnav-winproc-marker"
    assert p.u32(addr) == int.from_bytes(b"trai", "little")
    base, size = p.module(exe)
    assert size > 0 and p.read(base, 2) == b"MZ"
    regs = p.regions()
    assert any(r.start <= addr < r.end and "rw" in r.perms for r in regs)
    assert any(r.path and os.path.basename(r.path).lower() == exe.lower() for r in regs)
    assert p.read(0x10, 8) is None                    # unmapped: no crash, no data
    p.close()
    assert not p.alive()
