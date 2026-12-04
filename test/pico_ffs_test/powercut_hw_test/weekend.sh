#!/bin/sh
#
# Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
#
# SPDX-License-Identifier: BSD-3-Clause
#
# Runs rig.py in segments, each on fresh ffs areas, so that no area wears out during a long soak.
# A board that fails is left out of later segments; a rig error or a signal stops the whole run.
# Usage: weekend.sh UNTIL OUTDIR PICO_OFF:PICO2_OFF ...
#   UNTIL: when the last segment ends, as "YYYY-MM-DD HH:MM", or "+<hours>h" from now
#   each PICO_OFF:PICO2_OFF (e.g. 0x1B0000:0x340000) needs builds build-pico-wk-<off>, build-pico2-wk-<off>
# Stop it by signalling rig.py: kill -TERM <pid of python3 rig.py>
# CHECK_ONLY=1 checks the arguments and builds, without touching the relays or the boards

set -u
here=$(cd "$(dirname "$0")" && pwd)
P=/dev/serial/by-id/usb-Raspberry_Pi_Debug_Probe__CMSIS-DAP__
rig_need="PICO_PROBE PICO2_PROBE PICO_RELAY PICO2_RELAY PICO_BOOTSEL_RELAY PICO2_BOOTSEL_RELAY"
. "$here/rig_config.sh"
OP_DELAY_MS=75
MAX_SEGMENT_H=30    # about 1,900 erases per sector an hour: stay well under 70,000

[ $# -ge 3 ] || { echo "usage: $0 UNTIL OUTDIR PICO_OFF:PICO2_OFF ..." >&2; exit 2; }
case $1 in
+*h) h=${1#+}; until_s=$(( $(date +%s) + ${h%h} * 3600 )) ;;
*)   until_s=$(date -d "$1" +%s) || { echo "FAIL: bad UNTIL '$1'" >&2; exit 2; } ;;
esac
out=$2
shift 2
mkdir -p "$out" || exit 1
out=$(cd "$out" && pwd)
wlog=$out/weekend.log

say() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') $*" | tee -a "$wlog"
}

# Stop here, saying why, with every board unpowered
die() {
    say "FAIL: $*"
    [ "${CHECK_ONLY:-0}" = 1 ] && exit 1
    python3 "$here/usbrelay.py" on $PICO_RELAY >/dev/null && python3 "$here/usbrelay.py" on $PICO2_RELAY >/dev/null \
        || say "RIG ERROR: could not power the boards off, so they may still be running"
    exit 1
}

relay() {   # relay pico|pico2: the relay that powers that board
    case $1 in pico) echo $PICO_RELAY ;; pico2) echo $PICO2_RELAY ;; esac
}

cache() {   # cache VARIABLE BUILDDIR
    sed -n "s/^$1:[A-Z]*=//p" "$2/CMakeCache.txt"
}

check_build() {   # check_build BUILDDIR OFFSET FILE
    [ -f "$1/$3" ] || die "$1/$3 is missing: build it first"
    [ "$(cache RIG_FFS_OFFSET "$1")" = "$2" ] || die "$1 is built for ffs area $(cache RIG_FFS_OFFSET "$1"), not $2"
    [ "$(cache RIG_OP_DELAY_MS "$1")" = "$OP_DELAY_MS" ] \
        || die "$1 is built with a $(cache RIG_OP_DELAY_MS "$1") ms pause, not $OP_DELAY_MS ms"
}

# Check everything before starting, so a bad argument can't stop the run half-way
n=0
for areas in "$@"; do
    n=$((n + 1))
    po=${areas%%:*}
    p2o=${areas#*:}
    [ "$po" != "$areas" ] && [ -n "$po" ] && [ -n "$p2o" ] || die "bad areas '$areas': want PICO_OFF:PICO2_OFF"
    check_build "$here/build-pico-wk-$po" "$po" ffs_rig_dut.elf
    check_build "$here/build-pico2-wk-$p2o" "$p2o" ffs_rig_dut.bin
    check_build "$here/build-pico2-wk-$p2o" "$p2o" ffs_rig_pt.uf2
done
hours=$(( (until_s - $(date +%s)) / n / 36 ))   # hundredths of an hour per segment
[ "$hours" -gt 0 ] || die "UNTIL is in the past"
[ "$hours" -le $((MAX_SEGMENT_H * 100)) ] \
    || die "$n segments to $(date -d "@$until_s" '+%a %H:%M') would be $((hours / 100)) h each, over $MAX_SEGMENT_H h: add areas"

if [ "${CHECK_ONLY:-0}" = 1 ]; then
    say "check passed: $n segments of $((hours / 100)).$(printf %02d $((hours % 100))) h to $(date -d "@$until_s" '+%a %Y-%m-%d %H:%M')"
    exit 0
fi
boards="pico pico2"
say "weekend soak: $n segments to $(date -d "@$until_s" '+%a %Y-%m-%d %H:%M'), logs in $out"
k=0
for areas in "$@"; do
    k=$((k + 1))
    po=${areas%%:*}
    p2o=${areas#*:}
    left=$(( n - k + 1 ))
    # Share the time left between the segments left, so load times don't push the end out
    hours=$(( (until_s - $(date +%s)) / left / 36 ))
    [ "$hours" -gt 0 ] || { say "out of time before segment $k"; break; }
    seg=$out/seg$k-$po-$p2o
    mkdir -p "$seg" || die "cannot make $seg"

    say "segment $k/$n: $boards, areas Pico $po, Pico 2 $p2o, $((hours / 100)).$(printf %02d $((hours % 100))) h"
    # Release BOOTSEL and power only the boards still in the run: a failed one stays cut, its area as it was
    for r in $PICO_BOOTSEL_RELAY $PICO2_BOOTSEL_RELAY $(for b in $boards; do relay $b; done); do
        python3 "$here/usbrelay.py" off $r >/dev/null || die "relay $r did not switch"
    done
    sleep 1
    BUILD_PICO=$here/build-pico-wk-$po BUILD_PICO2=$here/build-pico2-wk-$p2o "$here/load.sh" $boards \
        >"$seg/load.txt" 2>&1 || die "load.sh failed: see $seg/load.txt"
    # Cut both boards at once: loaded, they run their workload with no cuts
    python3 "$here/usbrelay.py" on $PICO_RELAY >/dev/null && python3 "$here/usbrelay.py" on $PICO2_RELAY >/dev/null \
        || die "could not cut the boards after loading"

    args=""
    case " $boards " in *" pico "*) args="$args --board $PICO_RELAY:${P}${PICO_PROBE}-if01 --swd-dump $PICO_RELAY:$PICO_BOOTSEL_RELAY:$PICO_PROBE:rp2040" ;; esac
    case " $boards " in *" pico2 "*) args="$args --board $PICO2_RELAY:${P}${PICO2_PROBE}-if01 --swd-dump $PICO2_RELAY:$PICO2_BOOTSEL_RELAY:$PICO2_PROBE:rp2350" ;; esac
    # shellcheck disable=SC2086
    (cd "$seg" && python3 "$here/rig.py" --hours "$((hours / 100)).$(printf %02d $((hours % 100)))" $args \
        >console.txt 2>&1)
    rc=$?
    say "segment $k: $(tail -n 1 "$seg/console.txt")"
    case $rc in
    0) ;;
    1)
        grep -q "FAIL on board $PICO_RELAY " "$seg"/ffs_rig_*[0-9].log && boards=$(echo "$boards" | sed 's/\bpico\b//')
        grep -q "FAIL on board $PICO2_RELAY " "$seg"/ffs_rig_*[0-9].log && boards=$(echo "$boards" | sed 's/\bpico2\b//')
        boards=$(echo $boards)
        [ -n "$boards" ] || { say "FAILED: no board left without a failure; stopping"; exit 1; }
        say "carrying on with $boards only; the failed board's area, UART log and dump are in $seg"
        ;;
    *)  say "STOPPED: rig.py exit $rc (2 rig error, 3 signal); see $seg/console.txt"; exit "$rc" ;;
    esac
done
case $boards in
"pico pico2") say "passed: every segment ran to the end with no ffs failure" ;;
*)            say "FAILED: ffs failed on at least one board (see the segments above); $boards ran to the end" ; exit 1 ;;
esac
