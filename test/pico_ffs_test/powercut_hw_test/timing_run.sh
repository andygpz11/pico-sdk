#!/bin/sh
#
# Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
#
# SPDX-License-Identifier: BSD-3-Clause
#
# Loads a chunk-swap timing build (ffs_timing_old or ffs_timing_new) into one board over SWD,
# erases its ffs area and prints its UART report. Usage: timing_run.sh pico|pico2 old|new

set -eu
here=$(cd "$(dirname "$0")" && pwd)
board=$1
variant=ffs_timing_$2
serial_dir=/dev/serial/by-id/usb-Raspberry_Pi_Debug_Probe__CMSIS-DAP__
rig_need="PICO_PROBE PICO2_PROBE RIG_LOG_DIR"
. "$here/rig_config.sh"

ocd() {
    probe=$1
    target=$2
    shift 2
    openocd -f interface/cmsis-dap.cfg -c "adapter serial $probe" -c "adapter speed 5000" -f "target/$target.cfg" "$@" 2>&1
}

ffs_addr() {
    off=$(sed -n "s/^RIG_FFS_OFFSET:STRING=//p" "$1/CMakeCache.txt")
    [ -n "$off" ] || { echo "FAIL: no RIG_FFS_OFFSET in $1/CMakeCache.txt" >&2; exit 1; }
    printf "0x%08x" $((0x10000000 + off))
}

case $board in
pico)  probe=$PICO_PROBE; b=$here/build-pico-timing ;;
pico2) probe=$PICO2_PROBE; b=$here/build-pico2-timing ;;
*)     echo "usage: $0 pico|pico2 old|new" >&2; exit 2 ;;
esac
[ -f "$b/$variant.elf" ] || { echo "FAIL: no $b/$variant.elf" >&2; exit 1; }
a=$(ffs_addr "$b")

# Capture the UART first, so the report is not missed
log=$(mktemp -p "$here" timing.XXXXXX)
python3 -I -c "
import serial, sys, time
s = serial.Serial(sys.argv[1], 115200, timeout=1)
end = time.time() + 180
while time.time() < end:
    line = s.readline().decode(errors=\"replace\").rstrip()
    if line:
        print(line, flush=True)
    if line.startswith(\"DONE ffs_timing\") or line.startswith(\"FAIL\"):
        sys.exit(0 if line.startswith(\"DONE\") else 1)
print(\"FAIL: no DONE line within 180 s\", flush=True)
sys.exit(1)
" "${serial_dir}${probe}-if01" > "$log" 2>&1 &
reader=$!
sleep 1

if [ "$board" = pico ]; then
    ocd $probe rp2040 -c "rp2040.core0 configure -event reset-init { rp2xxx rom_api_call CX }" \
        -c "program $b/$variant.elf verify" -c "flash erase_address $a 0x2000" -c "reset run" -c shutdown \
        | grep -q "Verified OK" || { kill $reader; echo "FAIL: $variant not loaded into the Pico" >&2; exit 1; }
else
    base=$(python3 -I "$here/uf2bin.py" "$b/ffs_rig_pt.uf2" "$b/ffs_rig_pt.bin")
    ocd $probe rp2350 -c "program $b/ffs_rig_pt.bin $base verify" -c "program $b/$variant.bin 0x10002000 verify" \
        -c "flash erase_address $a 0x2000" -c "reset run" -c shutdown | grep -c "Verified OK" | grep -q "^2$" \
        || { kill $reader; echo "FAIL: $variant not loaded into the Pico 2" >&2; exit 1; }
fi

rc=0
wait $reader || rc=$?
grep -aE "^(TIMING|INIT|RESULT|DONE|FAIL)" "$log"
grep -ac "^SWAP" "$log" | sed "s/^/swap lines: /"
mkdir -p "$RIG_LOG_DIR/ffs-timing"
mv "$log" "$RIG_LOG_DIR/ffs-timing/${board}_$2.log"
exit $rc
