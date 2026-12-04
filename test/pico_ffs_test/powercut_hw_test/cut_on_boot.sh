#!/bin/sh
#
# Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
#
# SPDX-License-Identifier: BSD-3-Clause
#
# Run at boot from cron, and by udev when the relay board is plugged in: a relay board that powers up
# has every relay off, so both rig boards run uncut, wearing their flash. Cut them as soon as it answers.
# crontab: @reboot <rig directory>/cut_on_boot.sh
# udev: udev/53-usbrelay-cut.rules.in, installed, runs it as "cut_on_boot.sh plug"
# Usage: cut_on_boot.sh [REASON]   (REASON goes in the log; default "boot")

here=$(cd "$(dirname "$0")" && pwd)
why=${1:-boot}
# Settings from rig.conf if there is one: with no relays set, energise every relay, which cuts every board
RIG_LOG_DIR=$here
[ -f "$here/rig.conf" ] && . "$here/rig.conf"
mkdir -p "$RIG_LOG_DIR" 2>/dev/null || RIG_LOG_DIR=$here
log=$RIG_LOG_DIR/cut_on_boot.log
relays="${PICO_RELAY:-} ${PICO2_RELAY:-}"
[ -n "${PICO_RELAY:-}" ] && [ -n "${PICO2_RELAY:-}" ] || relays="1 2 3 4 5 6 7 8"

cut() {
    for r in $relays; do
        python3 "$here/usbrelay.py" on "$r" >/dev/null 2>&1 || return 1
    done
}

give_up=$(( $(date +%s) + 300 ))
while :; do
    if cut; then
        echo "$(date '+%Y-%m-%d %H:%M:%S') $why: rig boards cut (relays $relays)" >>"$log"
        exit 0
    fi
    if [ "$(date +%s)" -gt "$give_up" ]; then
        echo "$(date '+%Y-%m-%d %H:%M:%S') $why: FAIL: relay board not answering for 5 min; the boards may be running" >>"$log"
        exit 1
    fi
    sleep 2
done
