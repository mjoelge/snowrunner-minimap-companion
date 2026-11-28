"""Minimal PE64 image helpers and MSVC x64 RTTI lookup over a read-only process handle.

Independent implementation of the standard MSVC RTTI layout:
  vtable[-1] -> RTTICompleteObjectLocator {u32 signature(=1), u32 offset, u32 cdOffset,
                u32 pTypeDescriptor(RVA), u32 pClassHierarchy(RVA), u32 pSelf(RVA)}
  TypeDescriptor {void* vftable; void* spare; char name[]}  (name like ".?AVFoo@ns@@")
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Section:
    name: str
    rva: int
    vsize: int
    characteristics: int

    @property
    def writable(self) -> bool:
        return bool(self.characteristics & 0x80000000)


@dataclass
class Image:
    base: int
    size: int
    data: bytes
    sections: list[Section]

    def section(self, name: str) -> Section | None:
        return next((s for s in self.sections if s.name == name), None)


def parse_sections(hdr: bytes) -> list[Section]:
    pe = struct.unpack_from("<I", hdr, 0x3C)[0]
    nsec = struct.unpack_from("<H", hdr, pe + 6)[0]
    opt_size = struct.unpack_from("<H", hdr, pe + 20)[0]
    off = pe + 24 + opt_size
    out = []
    for i in range(nsec):
        s = off + 40 * i
        name = hdr[s:s + 8].split(b"\0")[0].decode(errors="replace")
        vsize, rva = struct.unpack_from("<II", hdr, s + 8)
        ch = struct.unpack_from("<I", hdr, s + 36)[0]
        out.append(Section(name, rva, vsize, ch))
    return out


def read_image(proc, base: int, size: int, chunk: int = 1 << 20) -> Image:
    """Copy the mapped module image. Unreadable pages stay zero (bounded: one module)."""
    buf = bytearray(size)
    for off in range(0, size, chunk):
        b = proc.read_partial(base + off, min(chunk, size - off))
        buf[off:off + len(b)] = b
    data = bytes(buf)
    return Image(base, size, data, parse_sections(data[:0x1000]))


def vtables_for(img: Image, mangled: str) -> list[tuple[int, int]]:
    """[(vtable_address, subobject_offset)] for classes whose RTTI name is exactly `mangled`."""
    d = img.data
    needle = mangled.encode() + b"\0"
    u32 = np.frombuffer(d[: len(d) // 4 * 4], "<u4")
    u64 = np.frombuffer(d[: len(d) // 8 * 8], "<u8")
    out = []
    i = d.find(needle)
    while i >= 0:
        td_rva = i - 0x10
        # COL is 4-aligned; its 4th dword (index +3) is the TypeDescriptor RVA.
        for k in np.nonzero(u32 == td_rva)[0].tolist():
            col = (k - 3) * 4
            if col < 0:
                continue
            sig, off, _cd, td, _chd, self_rva = struct.unpack_from("<6I", d, col)
            if sig != 1 or td != td_rva or self_rva != col:
                continue
            for q in np.nonzero(u64 == img.base + col)[0].tolist():
                out.append((img.base + q * 8 + 8, off))
        i = d.find(needle, i + 1)
    return out


def class_name(proc, obj: int) -> str | None:
    """Mangled RTTI name of the polymorphic object at `obj`, or None."""
    vt = proc.u64(obj)
    if not vt:
        return None
    col = proc.u64(vt - 8)
    if not col:
        return None
    b = proc.read(col, 24)
    if not b:
        return None
    sig, _off, _cd, td_rva, _chd, self_rva = struct.unpack("<6I", b)
    if sig != 1:
        return None
    imgbase = col - self_rva
    nm = proc.read_partial(imgbase + td_rva + 0x10, 128)
    if not nm.startswith(b".?A"):
        return None
    return nm.split(b"\0", 1)[0].decode(errors="replace")
