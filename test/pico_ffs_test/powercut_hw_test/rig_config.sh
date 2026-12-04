#
# Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
#
# SPDX-License-Identifier: BSD-3-Clause
#
# Reads this rig's settings from rig.conf (copy rig.conf.example), failing clearly if one is missing.
# Usage, in a rig script after setting $here: rig_need="PICO_PROBE ..."; . "$here/rig_config.sh"

if [ ! -f "$here/rig.conf" ]; then
    echo "FAIL: no $here/rig.conf: copy rig.conf.example to it and fill it in" >&2
    exit 2
fi
. "$here/rig.conf"
for v in ${rig_need:-}; do
    eval "val=\${$v:-}"
    [ -n "$val" ] || { echo "FAIL: $v is not set in $here/rig.conf" >&2; exit 2; }
done
