#!/usr/bin/env python3
#
# Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
#
# SPDX-License-Identifier: BSD-3-Clause
#
# Lists every record in a dump of an ffs area (2 chunks), classified as ffs.c's
# check_for_file_at_address() does. Usage: ffs_decode.py DUMP.bin [FLASH_OFFSET]

import struct
import sys

MAGIC = (0x654C6946, 0xBE83F5C0)
HDR = 20                    # magic[2], data_len, file_id, status, crc0, crc1
STATUS_VALID = 0x56
CHUNK_HEADER = 255


def crc32(crc, data):
    # Reflected CRC-32 (0xEDB88320), no final xor, as ffs_internal.c's crc32_block_of_bytes()
    for b in data:
        for _ in range(8):
            crc = (crc >> 1) ^ (0xEDB88320 if (crc ^ b) & 1 else 0)
            b >>= 1
    return crc


def classify(area, o, chunk_end):
    """(state, id, data_len) of the record at offset o, as ffs reads it."""
    if struct.unpack_from("<I", area, o)[0] == 0xFFFFFFFF:
        return "virgin", None, None
    m0, m1, data_len, fid, status, crc0, crc1 = struct.unpack_from("<IIHBBII", area, o)
    if (m0, m1) != MAGIC or data_len > 0xFFFF or o + HDR + data_len > chunk_end:
        return "junk", None, None
    hdr_to_status = area[o:o + 11]
    data = area[o + HDR:o + HDR + data_len]
    if crc32(crc32(crc32(0xFFFFFFFF, hdr_to_status), data), area[o + 12:o + 16]) != 0:
        return "BAD-CRC0", fid, data_len
    crc1_calc = crc32(crc0, area[o + 11:o + 16])
    if crc32(crc1_calc, area[o + 16:o + 20]) == 0 and status == STATUS_VALID:
        return "valid", fid, data_len
    if status & STATUS_VALID == STATUS_VALID:
        return f"nascent(status 0x{status:02x})", fid, data_len
    if status & ~STATUS_VALID & 0xFF == 0:
        return f"deprecated(status 0x{status:02x})", fid, data_len
    return f"BAD-STATUS 0x{status:02x}", fid, data_len


def decode(area, base=0):
    lines = []
    chunk = len(area) // 2
    for c in range(2):
        start, end = c * chunk, (c + 1) * chunk
        lines.append(f"chunk {c} at flash offset 0x{base + start:06x}:")
        o = start
        run_start, run_kind = None, None
        while o + 4 <= end:
            if struct.unpack_from("<I", area, o)[0] == 0xFFFFFFFF:
                state, fid, dl = "virgin", None, None
            elif o + HDR <= end:
                state, fid, dl = classify(area, o, end)
            else:
                state, fid, dl = "junk", None, None
            if state in ("virgin", "junk"):
                if run_kind != state:
                    if run_kind:
                        lines.append(f"  0x{base + run_start:06x} {run_kind} x{(o - run_start)} bytes")
                    run_start, run_kind = o, state
                o += 4
                continue
            if run_kind:
                lines.append(f"  0x{base + run_start:06x} {run_kind} x{(o - run_start)} bytes")
                run_kind = None
            name = "chunk header" if fid == CHUNK_HEADER else f"file 0x{fid:02x} len {dl}"
            seq = ""
            if fid != CHUNK_HEADER and dl >= 8:
                seq = f" seq {struct.unpack_from('<I', area, o + HDR)[0]}"
            lines.append(f"  0x{base + o:06x} {state:24} {name}{seq}")
            o += 4 if state == "BAD-CRC0" else (HDR + dl + 3) & ~3
        if run_kind:
            lines.append(f"  0x{base + run_start:06x} {run_kind} x{(o - run_start)} bytes")
    return "\n".join(lines)


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit(f"usage: {sys.argv[0]} DUMP.bin [FLASH_OFFSET]")
    area = open(sys.argv[1], "rb").read()
    base = int(sys.argv[2], 0) if len(sys.argv) == 3 else 0
    print(decode(area, base))


if __name__ == "__main__":
    main()
