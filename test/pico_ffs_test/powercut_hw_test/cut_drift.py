#!/usr/bin/env python3
#
# Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
#
# SPDX-License-Identifier: BSD-3-Clause
#
# Host side of flash_cut_drift: cuts each board's power at random while it erases and programs, and tallies
# what the next boot finds (bits that flicker, or programs over erased-looking flash that go wrong),
# grouped by what the cut interrupted. Usage: cut_drift.py --minutes 20 --board RELAY:PORT ...

import argparse
import collections
import random
import sys
import threading
import time

import serial

from rig import Controller, RigError


class Board:
    def __init__(self, n, port, ctl, log):
        self.n, self.ctl, self.log = n, ctl, log
        self.ser = serial.Serial(port, 115200, timeout=0.02)
        self.partial = b""
        self.op = None              # FE/FP line not yet followed by FD
        self.prev_cut = None        # what the last cut interrupted: "erase", "program" or "idle"
        self.work = False
        self.tally = collections.defaultdict(collections.Counter)
        self.error = None

    def handle(self, line):
        w = line.split()
        kind = w[0] if w else ""
        if kind in ("FE", "FP"):
            self.op = line
        elif kind == "FD":
            self.op = None
        elif kind.endswith("BOOT"):
            self.work = False
        elif kind == "WORK":
            self.work = True
        elif kind == "SCAN" and self.prev_cut:
            # SCAN flicker F, erased-looking pages programmed N, bad at once or drifted D, drifted later L
            nums = [int(x.rstrip(",")) for x in w if x.rstrip(",").isdigit()]
            t = self.tally[self.prev_cut]
            t["boots"] += 1
            for k, v in zip(("flicker", "pages programmed", "bad or drifted", "drifted later"), nums):
                t[k] += v
        elif kind in ("FLICKER", "BADPROG", "DRIFT", "LATEDRIFT"):
            self.log(f"[board {self.n}] after a cut during {self.prev_cut} ({self.prev_op}): {line}")

    def pump(self, until, stop_on_work=False):
        while time.monotonic() < until:
            data = self.ser.read(4096)
            if data:
                lines = (self.partial + data).split(b"\n")
                self.partial = lines.pop()
                for raw in lines:
                    line = raw.decode(errors="replace").strip()
                    if line:
                        self.handle(line)
            if stop_on_work and self.work:
                return True
        return False

    def run(self, stop, off_s, max_s):
        self.prev_op = None
        try:
            self.ctl.power(self.n, False)
            time.sleep(off_s)
            self.ser.reset_input_buffer()
            while not stop.is_set():
                self.ctl.power(self.n, True)
                if not self.pump(time.monotonic() + 30, stop_on_work=True):
                    raise RigError(f"board {self.n} never reached WORK")
                self.pump(time.monotonic() + random.uniform(0, max_s))
                self.ctl.power(self.n, False)
                self.pump(time.monotonic() + off_s)
                self.partial = b""
                self.prev_op = self.op
                self.prev_cut = "idle" if not self.op else "erase" if self.op.startswith("FE") else "program"
                self.op = None
        except Exception as e:
            self.error = e
            stop.set()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", action="append", required=True, metavar="N:PORT")
    ap.add_argument("--minutes", type=float, default=20)
    ap.add_argument("--off-ms", type=int, default=300)
    ap.add_argument("--max-work-s", type=float, default=0.5, help="cut at a random time up to this long into WORK")
    args = ap.parse_args()
    logf = open(f"cut_drift_{time.strftime('%Y%m%d-%H%M%S')}.log", "w")

    def log(msg):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    ctl = Controller(log)
    boards = [Board(int(s.split(":", 1)[0]), s.split(":", 1)[1], ctl, log) for s in args.board]
    stop = threading.Event()
    threads = [threading.Thread(target=b.run, args=(stop, args.off_ms / 1000, args.max_work_s), daemon=True)
               for b in boards]
    for t in threads:
        t.start()
    end = time.monotonic() + args.minutes * 60
    while not stop.is_set() and time.monotonic() < end:
        stop.wait(60)
        for b in boards:
            log(f"board {b.n}: " + "; ".join(f"after cut in {k}: {dict(v)}" for k, v in sorted(b.tally.items())))
    stop.set()
    for t in threads:
        t.join(timeout=10)
    for b in boards:
        ctl.power(b.n, False)
    errors = [b for b in boards if b.error]
    for b in errors:
        log(f"RIG ERROR on board {b.n}: {type(b.error).__name__}: {b.error}")
    log("done; boards left unpowered")
    sys.exit(2 if errors else 0)


if __name__ == "__main__":
    main()
