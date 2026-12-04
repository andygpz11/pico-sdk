#!/bin/sh
#
# Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
#
# SPDX-License-Identifier: BSD-3-Clause
#
# Unattended hand-over from one soak to the next: waits for the running soak to pass, tests the rig on
# the real boards (cut_on_boot.sh, a board failing while the other carries on), then starts weekend.sh.
# Usage: chain.sh DIR SOAK_CONSOLE DEADLINE AREAS...
#   DIR: holds until.txt (weekend.sh's UNTIL, read at the start) and gets chain.log and the tests' logs
#   SOAK_CONSOLE: the running soak's console.txt; DEADLINE: give up if it hasn't ended by then (e.g. 17:15)
# Stops at the first failure with both boards cut. Stop it early with kill -TERM.

set -u
here=$(cd "$(dirname "$0")" && pwd)
P=/dev/serial/by-id/usb-Raspberry_Pi_Debug_Probe__CMSIS-DAP__
rig_need="PICO_PROBE PICO2_PROBE RIG_LOG_DIR PICO_RELAY PICO2_RELAY PICO_BOOTSEL_RELAY PICO2_BOOTSEL_RELAY"
. "$here/rig_config.sh"

[ $# -ge 4 ] || { echo "usage: $0 DIR SOAK_CONSOLE DEADLINE AREAS..." >&2; exit 2; }
dir=$(cd "$1" && pwd) || exit 1
soak=$2
deadline_s=$(date -d "$3" +%s) || { echo "FAIL: bad DEADLINE '$3'" >&2; exit 2; }
shift 3
log=$dir/chain.log

say() {
    echo "$(date '+%Y-%m-%d %H:%M:%S') $*" >>"$log"
}

relay() {
    python3 "$here/usbrelay.py" "$1" "$2" >/dev/null
}

cut_all() {
    relay off $PICO_BOOTSEL_RELAY; relay off $PICO2_BOOTSEL_RELAY
    relay on $PICO_RELAY && relay on $PICO2_RELAY || say "RIG ERROR: could not cut the boards, so they may still be running"
}

rigpid=""

die() {
    say "FAIL: $*"
    if [ -n "$rigpid" ]; then
        # Stop the test's rig.py first, or it would carry on switching the relays
        kill -TERM "$rigpid" 2>/dev/null && wait "$rigpid"
    fi
    cut_all
    say "stopped; both boards cut; the weekend run was NOT started"
    exit 1
}

power_on() {
    for r in $PICO_BOOTSEL_RELAY $PICO2_BOOTSEL_RELAY $PICO_RELAY $PICO2_RELAY; do
        relay off $r || die "relay $r did not switch"
    done
    sleep 1
}

trap 'die "chain.sh was stopped by a signal"' TERM INT HUP

say "chain started: waiting for the soak ($soak) to end, by $(date -d "@$deadline_s" '+%a %H:%M')"

# 1. The running soak: its last line is its verdict
while :; do
    last=$(tail -n 1 "$soak" 2>/dev/null)
    case $last in
    *" passed: "*) say "soak: $last"; break ;;
    *" FAILED: "*)
        # A failure of the Pico 2 alone doesn't stop the next run
        grep -q "RIG ERROR" "$soak" && die "the soak failed with a rig error: see $soak"
        grep -q "FAIL: board $PICO_RELAY" "$soak" && die "the soak failed on board $PICO_RELAY (Pico): see $soak"
        grep -q "FAIL: board $PICO2_RELAY" "$soak" || die "the soak failed, but on no board I know of: see $soak"
        say "soak: board $PICO2_RELAY failed ($(grep -m1 "FAIL: board $PICO2_RELAY" "$soak" | cut -c1-150)); board $PICO_RELAY did not"
        say "carrying on regardless; board $PICO2_RELAY's area is left as it is"
        break
        ;;
    *" STOPPED "*) die "the soak did not pass: $last" ;;
    esac
    [ "$(date +%s)" -lt "$deadline_s" ] || die "the soak had not ended by the deadline; last line: $last"
    sleep 30
done
sleep 5

# 1b. For the record: each board's flash chip ID, read in the boot ROM (BOOTSEL held). Information
# only, so a failed read is logged but doesn't stop the weekend run.
flash_id() {   # flash_id BOARD BOOTSEL_RELAY PROBE TARGET
    out=$dir/flash_id_board$1.txt
    extra=""
    [ "$4" = rp2040 ] && extra="-c 'rp2xxx rom_api_call IF' -c 'rp2xxx rom_api_call CX'"
    relay on "$1" && sleep 0.3 && relay on "$2" && relay off "$1" && sleep 0.5 || die "relays failed for the flash ID read"
    # No 'flash info': rp2xxx has no protection check, so it always fails
    eval openocd -f interface/cmsis-dap.cfg -c "'adapter serial $3'" -c "'adapter speed 5000'" -f "target/$4.cfg" \
        -c init -c halt -c "'reg pc'" $extra -c "'flash probe 0'" -c shutdown >"$out" 2>&1
    rc=$?
    relay on "$1" && relay off "$2" || die "relays failed after the flash ID read"
    found=$(grep -m1 "QSPI Flash .* id = 0x" "$out" | sed 's/^Info : //')
    if [ $rc -eq 0 ] && [ -n "$found" ]; then
        say "flash ID, board $1: $found"
    else
        say "FLASH ID NOT READ for board $1 (openocd exit $rc): see $out; carrying on, as it's information only"
    fi
}
flash_id $PICO_RELAY $PICO_BOOTSEL_RELAY "$PICO_PROBE" rp2040
flash_id $PICO2_RELAY $PICO2_BOOTSEL_RELAY "$PICO2_PROBE" rp2350

# 2. cut_on_boot.sh must cut both boards from powered
power_on
"$here/cut_on_boot.sh" || die "cut_on_boot.sh failed: see $RIG_LOG_DIR/cut_on_boot.log"
state=$(python3 "$here/usbrelay.py" state) || die "could not read the relay state"
# usbrelay.py lists the energised relays in order
if [ "$PICO_RELAY" -lt "$PICO2_RELAY" ]; then cut="[$PICO_RELAY, $PICO2_RELAY]"; else cut="[$PICO2_RELAY, $PICO_RELAY]"; fi
case $state in
*"relays on: $cut") say "test 1 passed: cut_on_boot.sh cut both boards ($state)" ;;
*) die "after cut_on_boot.sh the relays read: $state" ;;
esac

# 3. A board failing (the self-test build on the Pico 2) while the other carries on
t=$dir/carry_on_test
mkdir -p "$t" || die "cannot make $t"
power_on
DUT=ffs_rig_dut BUILD_PICO=$here/build-pico-fresh "$here/load.sh" pico >"$t/load.txt" 2>&1 \
    || die "load.sh failed for the Pico: see $t/load.txt"
DUT=ffs_rig_dut_selftest BUILD_PICO2=$here/build-pico2-test-0x320000 "$here/load.sh" pico2 >>"$t/load.txt" 2>&1 \
    || die "load.sh failed for the Pico 2: see $t/load.txt"
relay on $PICO_RELAY && relay on $PICO2_RELAY || die "could not cut the boards after loading"
say "test 2: Pico 2 with the self-test build, which fails on purpose, Pico with the normal build, ${TEST_HOURS:-0.1} h"
(cd "$t" && exec python3 "$here/rig.py" --hours "${TEST_HOURS:-0.1}" --max-on-s 60 --early-fraction 0 \
    --board "$PICO_RELAY:${P}${PICO_PROBE}-if01" --board "$PICO2_RELAY:${P}${PICO2_PROBE}-if01" \
    --swd-dump "$PICO_RELAY:$PICO_BOOTSEL_RELAY:$PICO_PROBE:rp2040" \
    --swd-dump "$PICO2_RELAY:$PICO2_BOOTSEL_RELAY:$PICO2_PROBE:rp2350" >console.txt 2>&1) &
rigpid=$!
wait "$rigpid"
rc=$?
rigpid=""
rlog=$(ls "$t"/ffs_rig_*[0-9].log 2>/dev/null | head -n 1)
[ -n "$rlog" ] || die "test 2: rig.py wrote no log (exit $rc); see $t/console.txt"
[ $rc -eq 1 ] || die "test 2: rig.py exit $rc, not 1; see $t/console.txt"
grep -q "FAIL on board $PICO2_RELAY " "$rlog" || die "test 2: board $PICO2_RELAY did not fail; see $rlog"
grep -q "FAIL on board $PICO_RELAY " "$rlog" && die "test 2: board $PICO_RELAY failed too; see $rlog"
grep -q "board $PICO2_RELAY: ffs area at .* read 8 times over SWD" "$rlog" \
    || die "test 2: no SWD dump of board $PICO2_RELAY; see $rlog"
tail -n 1 "$rlog" | grep -q "no failure on board $PICO_RELAY" || die "test 2: board $PICO_RELAY did not run to the end; see $rlog"
say "test 2 passed: board $PICO2_RELAY failed and was dumped, board $PICO_RELAY ran to the end ($(tail -n 1 "$rlog" | cut -c10-))"

# 4. The weekend run
until=$(head -n 1 "$dir/until.txt") || die "no $dir/until.txt"
CHECK_ONLY=1 "$here/weekend.sh" "$until" "$dir/run" "$@" || die "weekend.sh's check failed: see $dir/run/weekend.log"
say "starting weekend.sh to $until; its log: $dir/run/weekend.log"
trap - TERM INT HUP
exec "$here/weekend.sh" "$until" "$dir/run" "$@"
