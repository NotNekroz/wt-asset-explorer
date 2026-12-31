"""Pure-Python War Thunder VROMFS (.vromfs.bin) reader with zero-extract byte-offset support.

Supports both:
  - VRFs (uncompressed, e.g. ui/atlases.vromfs.bin): header-only table peek (~10 ms) + direct seek() reads.
  - VRFx (XOR-obfuscated Zstd, e.g. lang.vromfs.bin): in-memory decompression + streaming entry iteration.
"""

from __future__ import annotations

from pathlib import Path
import struct
from typing import Callable, Iterator

from util.decompression import zstdDecompress

_K_HEAD = struct.pack("<4I", 0xAA55AA55, 0xF00FF00F, 0xAA55AA55, 0x12481248)
_K_TAIL = struct.pack("<4I", 0x12481248, 0xAA55AA55, 0xF00FF00F, 0xAA55AA55)


def _deobfuscate(buf: bytearray) -> None:
    n = len(buf)
    if n >= 16:
        for i in range(16):
            buf[i] ^= _K_HEAD[i]
    if n >= 32:
        base = (n & ~3) - 16
        for i in range(16):
            buf[base + i] ^= _K_TAIL[i]


def _parse_header(raw_head: bytes) -> tuple[int, int, int, bool]:
    """Parse 32-byte VROMFS prefix -> (body_start_offset, orig_size, packed_size, is_uncompressed)."""
    magic, _plat, orig_sz, packed_flags = struct.unpack_from("<4s4sII", raw_head, 0)
    if magic not in (b"VRFs", b"VRFx"):
        raise ValueError(f"Unsupported VROMFS magic: {magic!r}")
    hdr_end = 16
    if magic == b"VRFx":
        ext_sz = struct.unpack_from("<H", raw_head, 16)[0]
        hdr_end = 16 + ext_sz
    packed_sz = packed_flags & 0x03FFFFFF
    is_raw = (packed_sz == 0) or (packed_flags == 0x80000000)
    return hdr_end, orig_sz, packed_sz, is_raw


def peek_uncompressed_entries(vromfs_path: Path) -> dict[str, tuple[int, int]] | None:
    """For an uncompressed VRFs archive (like ui/atlases.vromfs.bin), read ONLY the directory table
    and return {lower_rel_path: (abs_file_offset, byte_size)} without loading the archive body.
    Returns None if the archive is compressed."""
    p = Path(vromfs_path)
    if not p.is_file():
        return None
    with open(p, "rb") as f:
        head = f.read(32)
        if len(head) < 24:
            return None
        body_start, _orig_sz, _packed_sz, is_raw = _parse_header(head)
        if not is_raw:
            return None
        f.seek(body_start)
        dir_head = f.read(24)
        fn_ofs, fn_cnt, _, _, di_ofs, di_cnt = struct.unpack_from("<IIIIII", dir_head, 0)
        count = min(fn_cnt, di_cnt)
        if count == 0:
            return {}
        # Read from body_start through the end of the data_info table (typically <1 MB for 12k files)
        table_end = max(fn_ofs + count * 8, di_ofs + count * 16)
        # String pool sits between fn_ofs + count*8 and di_ofs (or after di_ofs); peek last name offset to cover strings
        f.seek(body_start + fn_ofs + (count - 1) * 8)
        last_name_ofs = struct.unpack("<Q", f.read(8))[0]
        read_len = max(table_end, last_name_ofs + 512)
        f.seek(body_start)
        buf = f.read(read_len)

    entries: dict[str, tuple[int, int]] = {}
    for i in range(count):
        s_ofs = struct.unpack_from("<Q", buf, fn_ofs + i * 8)[0]
        zero = buf.find(b"\x00", s_ofs)
        if zero == -1:
            continue
        rel = buf[s_ofs:zero].decode("utf-8", errors="ignore").replace("\\", "/").lstrip("/").lower()
        d_ofs, d_sz, _, _ = struct.unpack_from("<IIII", buf, di_ofs + i * 16)
        entries[rel] = (body_start + d_ofs, d_sz)
    return entries


def read_slice(vromfs_path: Path, offset: int, size: int) -> bytes:
    """Read an exact (offset, size) byte slice directly from an uncompressed VROMFS archive."""
    with open(vromfs_path, "rb") as f:
        f.seek(offset)
        return f.read(size)


def iter_entries(
    vromfs_path: Path,
    predicate: Callable[[str], bool] | None = None,
) -> Iterator[tuple[str, bytes]]:
    """Decompress a VROMFS archive in RAM and yield (rel_path, raw_bytes) for matching entries."""
    raw = Path(vromfs_path).read_bytes()
    body_start, orig_sz, packed_sz, is_raw = _parse_header(raw[:32])
    if is_raw:
        body = raw[body_start : body_start + orig_sz]
    else:
        buf = bytearray(raw[body_start : body_start + packed_sz])
        _deobfuscate(buf)
        body = zstdDecompress(bytes(buf))

    fn_ofs, fn_cnt, _, _, di_ofs, di_cnt = struct.unpack_from("<IIIIII", body, 0)
    count = min(fn_cnt, di_cnt)
    for i in range(count):
        s_ofs = struct.unpack_from("<Q", body, fn_ofs + i * 8)[0]
        zero = body.find(b"\x00", s_ofs)
        if zero == -1:
            continue
        rel = body[s_ofs:zero].decode("utf-8", errors="ignore").replace("\\", "/").lstrip("/")
        if predicate is not None and not predicate(rel):
            continue
        d_ofs, d_sz, _, _ = struct.unpack_from("<IIII", body, di_ofs + i * 16)
        yield rel, body[d_ofs : d_ofs + d_sz]
