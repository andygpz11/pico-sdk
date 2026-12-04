#!/usr/bin/env python3
#
# Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
#
# SPDX-License-Identifier: BSD-3-Clause
#
# Converts a UF2 with one contiguous run of blocks to a binary for SWD loading, and prints its address.
# Usage: uf2bin.py IN.uf2 OUT.bin

import struct
import sys

UF2_MAGIC = (0x0A324655, 0x9E5D5157)


def main():
    if len(sys.argv) != 3:
        sys.exit(f"usage: {sys.argv[0]} IN.uf2 OUT.bin")
    data = open(sys.argv[1], "rb").read()
    blocks = []
    for i in range(0, len(data), 512):
        m0, m1, flags, addr, size = struct.unpack_from("<5I", data, i)
        if (m0, m1) != UF2_MAGIC:
            sys.exit(f"{sys.argv[1]}: block at byte {i} is not a UF2 block")
        blocks.append((addr, data[i + 32:i + 32 + size]))
    blocks.sort()
    base = blocks[0][0]
    out = bytearray()
    for addr, payload in blocks:
        if addr != base + len(out):
            sys.exit(f"{sys.argv[1]}: gap before 0x{addr:08x}; only contiguous images are supported")
        out += payload
    open(sys.argv[2], "wb").write(out)
    print(f"0x{base:08x}")


if __name__ == "__main__":
    main()
