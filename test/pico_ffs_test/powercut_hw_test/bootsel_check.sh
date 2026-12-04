#!/bin/sh
#
# Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
#
# SPDX-License-Identifier: BSD-3-Clause
#
# Checks each board's BOOTSEL relay: powered with it closed, no firmware runs; without it, firmware boots.
set -u
here=$(cd "$(dirname "$0")" && pwd)
cd "$here" || exit 1
rig_need="PICO_PROBE PICO2_PROBE PICO_RELAY PICO2_RELAY PICO_BOOTSEL_RELAY PICO2_BOOTSEL_RELAY"
. "$here/rig_config.sh"
P=/dev/serial/by-id/usb-Raspberry_Pi_Debug_Probe__CMSIS-DAP__
fail=0

uart() {   # capture the board's UART for 1.5 s
    stty -F "$1" 115200 raw || exit 1
    timeout 1.5 cat "$1" | tr -d '\0' | head -c 400
}

pc() {     # halt the core over SWD and print its pc
    openocd -f interface/cmsis-dap.cfg -c "adapter serial $1" -c "adapter speed 5000" -f "target/$2.cfg" \
        -c init -c halt -c "reg pc" -c resume -c shutdown 2>&1 | grep -m1 -i "pc (/32)\|^pc\|error"
}

for spec in "$PICO_RELAY $PICO_BOOTSEL_RELAY $PICO_PROBE rp2040" "$PICO2_RELAY $PICO2_BOOTSEL_RELAY $PICO2_PROBE rp2350"; do
    set -- $spec
    pwr=$1; bs=$2; probe=$3; target=$4; port=$P${probe}-if01
    echo "== board $pwr (BOOTSEL relay $bs, $target)"
    python3 usbrelay.py on "$pwr" >/dev/null
    python3 usbrelay.py on "$bs" >/dev/null
    sleep 0.5
    python3 usbrelay.py off "$pwr" >/dev/null
    out=$(uart "$port")
    echo "  BOOTSEL held: UART said: [$(echo "$out" | head -3 | tr '\n' '|')]"
    swd=$(pc "$probe" "$target")
    echo "  BOOTSEL held: $swd"
    case $out in *BOOT*) echo "  FAIL: firmware ran with BOOTSEL held"; fail=1 ;; esac
    # The core must be readable over SWD and sitting in the boot ROM (below 0x10000)
    case $swd in
    *"pc (/32): 0x0000"*) ;;
    *) echo "  FAIL: SWD did not show the core in the boot ROM (is probe $probe answering?)"; fail=1 ;;
    esac
    python3 usbrelay.py on "$pwr" >/dev/null
    python3 usbrelay.py off "$bs" >/dev/null
    sleep 0.5
    python3 usbrelay.py off "$pwr" >/dev/null
    out=$(uart "$port")
    python3 usbrelay.py on "$pwr" >/dev/null
    echo "  control: UART said: [$(echo "$out" | head -2 | tr '\n' '|')]"
    case $out in *BOOT*) ;; *) echo "  FAIL: firmware did not boot without BOOTSEL"; fail=1 ;; esac
done
python3 usbrelay.py state
[ $fail -eq 0 ] && echo "BOOTSEL check passed" || { echo "BOOTSEL check FAILED"; exit 1; }
