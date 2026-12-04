#!/bin/sh
#
# Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
#
# SPDX-License-Identifier: BSD-3-Clause
#
# Loads the rig firmware into the boards over SWD, verifies it and erases the build's ffs area
# (RIG_FFS_OFFSET), so the boards never need USB and each load starts with an empty ffs.
# Usage: [BUILD_PICO=dir] [BUILD_PICO2=dir] [DUT=ffs_rig_dut_selftest] load.sh [pico] [pico2]   (default both)

set -eu
here=$(cd "$(dirname "$0")" && pwd)
openocd=${OPENOCD:-openocd}
rig_need="PICO_PROBE PICO2_PROBE"
. "$here/rig_config.sh"
pico_probe=$PICO_PROBE
pico2_probe=$PICO2_PROBE
build_pico=${BUILD_PICO:-$here/build-pico}
build_pico2=${BUILD_PICO2:-$here/build-pico2}
dut=${DUT:-ffs_rig_dut}

ocd() {
    probe=$1
    target=$2
    shift 2
    "$openocd" -f interface/cmsis-dap.cfg -c "adapter serial $probe" \
        -c "adapter speed 5000" -f "target/$target.cfg" "$@" 2>&1
}

# The ffs area's XIP address, from the build's CMake cache
ffs_addr() {
    off=$(sed -n 's/^RIG_FFS_OFFSET:STRING=//p' "$1/CMakeCache.txt")
    [ -n "$off" ] || { echo "FAIL: no RIG_FFS_OFFSET in $1/CMakeCache.txt" >&2; exit 1; }
    printf '0x%08x' $((0x10000000 + off))
}

load_pico() {
    a=$(ffs_addr "$build_pico")
    echo "== Pico (RP2040), probe $pico_probe, $build_pico, ffs area $a"
    # This openocd's rp2040.cfg passes rom_api_call an extra argument; override its reset-init
    ocd $pico_probe rp2040 -c 'rp2040.core0 configure -event reset-init { rp2xxx rom_api_call CX }' \
        -c "program $build_pico/$dut.elf verify" -c "flash erase_address $a 0x2000" -c "reset run" \
        -c shutdown | tee /dev/stderr | grep -q "Verified OK" || { echo "FAIL: Pico not loaded" >&2; exit 1; }
}

load_pico2() {
    b=$build_pico2
    a=$(ffs_addr "$b")
    echo "== Pico 2 (RP2350), probe $pico2_probe, $b: partition table, firmware in partition 0, ffs area $a"
    base=$(python3 -I "$here/uf2bin.py" "$b/ffs_rig_pt.uf2" "$b/ffs_rig_pt.bin")
    ocd $pico2_probe rp2350 -c "program $b/ffs_rig_pt.bin $base verify" \
        -c "program $b/$dut.bin 0x10002000 verify" -c "flash erase_address $a 0x2000" -c "reset run" \
        -c shutdown | tee /dev/stderr | grep -c "Verified OK" | grep -q '^2$' \
        || { echo "FAIL: Pico 2 not loaded" >&2; exit 1; }
}

for board in ${*:-pico pico2}; do
    case $board in
    pico)  load_pico ;;
    pico2) load_pico2 ;;
    *)     echo "usage: $0 [pico] [pico2]" >&2; exit 2 ;;
    esac
done
echo "loaded and verified; ffs areas erased"
