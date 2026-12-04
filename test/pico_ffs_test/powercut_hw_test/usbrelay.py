#!/usr/bin/env python3
#
# Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
#
# SPDX-License-Identifier: BSD-3-Clause
#
# Drives a dcttech "USBRelay" HID relay board (16c0:05df) through /dev/hidraw, with no extra packages.
# Usage: usbrelay.py [--dev /dev/hidrawN] state | on N | off N   (relays numbered from 1)

import argparse
import fcntl
import glob
import os
import sys

VID_PID = "000016C0:000005DF"
REPORT_LEN = 9      # report id 0, then 8 bytes


def _ioc(direction, nr, size):
    return (direction << 30) | (size << 16) | (ord("H") << 8) | nr


HIDIOCSFEATURE = _ioc(3, 0x06, REPORT_LEN)
HIDIOCGFEATURE = _ioc(3, 0x07, REPORT_LEN)


def find_board():
    """The /dev/hidraw device of the first USBRelay board."""
    for uevent in sorted(glob.glob("/sys/class/hidraw/hidraw*/device/uevent")):
        with open(uevent) as f:
            if f"HID_ID=0003:{VID_PID}" in f.read():
                return "/dev/" + uevent.split("/")[4]
    raise RuntimeError("no USBRelay board (16c0:05df) found")


class RelayBoard:
    def __init__(self, dev=None):
        self.dev = dev or find_board()
        self.fd = os.open(self.dev, os.O_RDWR)

    def state(self):
        """(board serial, set of relays that are on)"""
        # Byte 0 is the report id; then the board's 5-character serial, and the relay bits in byte 8
        buf = bytearray(REPORT_LEN)
        fcntl.ioctl(self.fd, HIDIOCGFEATURE, buf)
        serial = bytes(buf[1:6]).decode(errors="replace")
        bits = buf[8]
        return serial, {n for n in range(1, 9) if bits & (1 << (n - 1))}

    def set(self, relay, on):
        if not 1 <= relay <= 8:
            raise ValueError(f"relay {relay}: relays are numbered 1-8")
        report = bytes([0, 0xFF if on else 0xFD, relay, 0, 0, 0, 0, 0, 0])
        fcntl.ioctl(self.fd, HIDIOCSFEATURE, report)
        if (relay in self.state()[1]) != on:
            raise RuntimeError(f"relay {relay} did not switch {'on' if on else 'off'}")


def main():
    ap = argparse.ArgumentParser(description="Drive a dcttech USBRelay board")
    ap.add_argument("--dev", help="hidraw device (default: find the board)")
    ap.add_argument("command", choices=["state", "on", "off"])
    ap.add_argument("relay", type=int, nargs="?")
    args = ap.parse_args()

    board = RelayBoard(args.dev)
    if args.command == "state":
        serial, on = board.state()
        print(f"{board.dev}: board serial '{serial}', relays on: {sorted(on) or 'none'}")
        return
    if args.relay is None:
        sys.exit(f"{args.command}: give a relay number, 1-8")
    board.set(args.relay, args.command == "on")
    print(f"relay {args.relay} {args.command}")


if __name__ == "__main__":
    main()
