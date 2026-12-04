#!/usr/bin/env python3
#
# Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
#
# SPDX-License-Identifier: BSD-3-Clause
#
# Host side of the ffs power-cut rig: cuts each board's power at random moments through the relay board,
# reads the board's UART, and checks every file after each cut (see README.md)

import argparse
import collections
import random
import re
import signal
import subprocess
import sys
import threading
import time

import serial

from ffs_decode import decode
from usbrelay import RelayBoard


class RigError(Exception):
    """The rig itself failed (not ffs): e.g. the relay board stopped answering."""


class Controller:
    """Board power through the relay board: an energised relay cuts its board's supply and grounds it."""

    RETRY_FOR_S = 20

    def __init__(self, log):
        self.log = log
        self.relays = RelayBoard()
        self.lock = threading.Lock()
        self.retries = 0

    def power(self, n, on):
        self.relay(n, not on)

    # A BOOTSEL relay grounds the board's BOOTSEL (TP6), so it powers up in the boot ROM
    def bootsel(self, n, held):
        self.relay(n, held)

    # A USB request to the relay board can fail now and then: reopen the board and retry
    def relay(self, n, energised):
        with self.lock:
            give_up = time.monotonic() + self.RETRY_FOR_S
            while True:
                try:
                    self.relays.set(n, energised)
                    return
                except OSError as e:
                    if time.monotonic() > give_up:
                        raise RigError(f"relay board not answering for {self.RETRY_FOR_S} s, last error: {e}")
                    self.retries += 1
                    self.log(f"relay {n}: {e}; reopening the relay board and retrying")
                    time.sleep(1)
                    try:
                        self.relays = RelayBoard()
                    except OSError:
                        pass


class Failure(Exception):
    pass


FFS_AREA_SIZE = 0x2000
SWD_DUMP_READS = 8


# Powers the failed board up in its boot ROM (BOOTSEL held), so no firmware touches its flash, and reads
# its ffs area several times over SWD, since a weak cell may read differently each time
def swd_dump(ctl, b, spec, args, log):
    bootsel_relay, probe, target = spec
    if b.ffs_offset is None:
        raise RigError("no BOOT line gave the ffs area's offset")
    stamp = time.strftime('%Y%m%d-%H%M%S')
    paths = [f"ffs_swd_dump_board{b.n}_{stamp}_{k}.bin" for k in range(SWD_DUMP_READS)]
    cmd = ["openocd", "-f", "interface/cmsis-dap.cfg", "-c", f"adapter serial {probe}", "-c", "adapter speed 5000",
           "-f", f"target/{target}.cfg", "-c", "init", "-c", "halt", "-c", "reg pc"]
    if target == "rp2040":
        # The RP2040 boot ROM leaves flash out of XIP mode, so reads return zeros without these
        cmd += ["-c", "rp2xxx rom_api_call IF", "-c", "rp2xxx rom_api_call CX"]
    for path in paths:
        cmd += ["-c", f"flash read_bank 0 {path} 0x{b.ffs_offset:x} 0x{FFS_AREA_SIZE:x}"]
    cmd += ["-c", "shutdown"]

    ctl.power(b.n, False)
    time.sleep(args.off_ms / 1000)
    try:
        ctl.bootsel(bootsel_relay, True)
        ctl.power(b.n, True)
        time.sleep(0.5)
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    finally:
        ctl.power(b.n, False)
        ctl.bootsel(bootsel_relay, False)
    out = r.stdout + r.stderr
    if r.returncode != 0 or out.count(f"wrote {FFS_AREA_SIZE} bytes") != SWD_DUMP_READS:
        raise RigError(f"openocd failed (exit {r.returncode}):\n" + "\n".join(out.splitlines()[-8:]))
    m = re.search(r"pc \(/32\): (0x[0-9a-f]+)", out)
    if not m:
        raise RigError("openocd did not report the halted pc")
    if int(m.group(1), 16) >= 0x10000000:
        raise RigError(f"pc {m.group(1)} is in flash, so BOOTSEL did not hold the board in the boot ROM; "
                       "its firmware may have changed the flash before the dump")

    reads = [open(path, "rb").read() for path in paths]
    report = [f"board {b.n}: ffs area at 0x{b.ffs_offset:06x} read {SWD_DUMP_READS} times over SWD, "
              f"BOOTSEL held (pc {m.group(1)}), saved to {paths[0]} ... {paths[-1]}:"]
    report += [f"    {line}" for line in decode(reads[0], b.ffs_offset).splitlines()]
    flicker = [o for o in range(FFS_AREA_SIZE) if len({rd[o] for rd in reads}) > 1]
    for o in flicker[:20]:
        report.append(f"  byte 0x{b.ffs_offset + o:06x} read differently: "
                      + " ".join(f"{rd[o]:02x}" for rd in reads))
    if not flicker:
        report.append(f"  all {SWD_DUMP_READS} reads were the same")
    log("\n".join(report))


class Board:
    """One board under test: its UART, its relay, and the oracle for its files."""

    def __init__(self, n, port, ctl, args, log, uart_log_path, dump_spec):
        self.n, self.ctl, self.args, self.log = n, ctl, args, log
        self.dump_spec = dump_spec      # (BOOTSEL relay, probe, target) for an SWD dump, or None
        self.ser = serial.Serial(port, 115200, timeout=0.02)
        self.uart_log = open(uart_log_path, "w")
        self.committed = None           # file id -> seq (0 = absent); None until the first boot
        self.inflight = None            # (id, seq or 0 for a delete) between START and DONE
        self.booted = False             # READY seen since the last BOOT
        self.seen = {}                  # FILE lines of the current boot
        self.partial = b""
        self.unread = []                # lines after the one being handled, from the same read
        self.recent = collections.deque(maxlen=40)
        self.stats = collections.Counter()
        self.error = None
        self.frozen = False             # power cut on a failure, to keep the flash as it was
        self.flash_op = None            # an FE/FP line not yet followed by FD
        self.ffs_offset = None          # the ffs area, from the BOOT line
        self.failed_at = None           # when an ffs failure stopped this board
        self.dump_error = None          # why the SWD dump after the failure failed

    def say(self, msg):
        self.log(f"[board {self.n}] {msg}")

    # Every UART line and power change, timestamped, so a failure can be traced back over many cuts
    def record(self, text):
        now = time.time()
        self.uart_log.write(f"{time.strftime('%H:%M:%S', time.localtime(now))}.{int(now * 1000) % 1000:03d} {text}\n")

    # Collect what the board says next. If it halted itself it dumps its ffs area first; if it
    # carries on, cut its power at once so its flash stays as the failure left it.
    def fail(self, msg):
        after, dump, halted = [], {}, False
        buf = b"".join(line + b"\n" for line in self.unread) + self.partial
        end = time.monotonic() + 6
        while time.monotonic() < end and not halted:
            data = self.ser.read(4096)
            parts = (buf + data).split(b"\n")
            buf = parts.pop()
            running = False
            for raw in parts:
                line = raw.decode(errors="replace").strip()
                if line:
                    self.record(line)
                if line.startswith("DUMP "):
                    _, off, hexs = line.split()
                    dump[int(off, 16)] = bytes.fromhex(hexs)
                elif line:
                    after.append(line)
                    halted |= line == "HALTED"
                    running |= line.startswith(("START", "READY"))
            if running:
                break
        report = [f"board {self.n}: {msg}", "  last lines:"] + [f"    {l}" for l in self.recent]
        report += ["  then:"] + [f"    {l}" for l in after[:20]]
        if dump:
            base = min(dump)
            area = b"".join(dump[k] for k in sorted(dump))
            path = f"ffs_dump_relay{self.n}_{time.strftime('%Y%m%d-%H%M%S')}.bin"
            with open(path, "wb") as f:
                f.write(area)
            report += [f"  ffs area saved to {path}:"] + [f"    {l}" for l in decode(area, base).splitlines()]
        if not halted:
            self.ctl.power(self.n, False)
            self.record("~~ power cut to keep the flash as the failure left it")
            self.frozen = True
            report.append("  the board did not halt itself, so its power was cut at once to keep its flash as it was")
        raise Failure("\n".join(report))

    def check_files(self):
        if self.committed is None:
            self.committed = dict(self.seen)
            self.say(f"baseline: {self.seen}")
            return
        for fid, seq in self.seen.items():
            want = {self.committed.get(fid, 0)}
            if self.inflight and self.inflight[0] == fid:
                want.add(self.inflight[1])
            if seq not in want:
                self.fail(f"file {fid} holds seq {seq or 'none'}, but must hold "
                          f"{' or '.join(str(s or 'none') for s in sorted(want))}")
        self.committed = dict(self.seen)
        self.inflight = None

    # Every line the board sends, in order, whatever the timing of the cuts
    def handle(self, line):
        w = line.split()
        kind = w[0] if w else ""
        # Flash operation markers: kept out of the recent lines except where a cut interrupts one
        if kind in ("FE", "FP") and len(w) == 2:
            self.flash_op = line
            return
        if kind == "FD":
            self.flash_op = None
            return
        self.recent.append(line)
        if kind.endswith("BOOT"):
            # A power-up glitch on the UART can put a stray byte in front
            self.booted = False
            self.seen = {}
            self.stats["boots"] += 1
            m = re.search(r"ffs 0x([0-9a-fA-F]+)", line)
            if m:
                self.ffs_offset = int(m.group(1), 16)
        elif kind == "INIT" and len(w) == 2:
            if w[1] != "0":
                self.fail(f"ffs_initialise() returned {w[1]}")
        elif kind == "FILE" and len(w) >= 3:
            if w[2] in ("corrupt", "err"):
                self.fail(f"file {w[1]} is {w[2]} after a power cut: {line}")
            self.seen[int(w[1])] = 0 if w[2] == "none" else int(w[2])
        elif kind == "READY":
            self.check_files()
            self.booted = True
        elif kind == "START" and len(w) >= 3:
            if not self.booted:
                self.fail(f"a write started before start-up finished: {line}")
            self.inflight = (int(w[2]), int(w[3]) if w[1] == "w" else 0)
        elif kind == "DONE" and len(w) == 2:
            if w[1] != "0":
                self.fail(f"a write or delete failed with {w[1]} without any power cut")
            if self.inflight:
                self.committed[self.inflight[0]] = self.inflight[1]
                self.stats["ops"] += 1
            self.inflight = None
        elif kind == "ERROR":
            self.fail(line)
        elif kind == "NOTE":
            self.stats["flash faults noted"] += 1
            self.say(line)
        else:
            # A line the power cut broke off part-way
            self.stats["broken lines"] += 1

    def pump(self, until):
        while time.monotonic() < until:
            data = self.ser.read(4096)
            if not data:
                continue
            lines = (self.partial + data).split(b"\n")
            self.partial = lines.pop()
            for i, raw in enumerate(lines):
                line = raw.decode(errors="replace").strip()
                if line:
                    self.record(line)
                    self.unread = lines[i + 1:]
                    self.handle(line)

    # Report the failure and keep its evidence at once, while any other board carries on
    def after_failure(self):
        self.failed_at = time.strftime('%H:%M:%S')
        self.log(f"FAIL: {self.error}")
        self.log(f"board {self.n} stopped by that failure; any other board carries on")
        if self.dump_spec is None:
            if not self.frozen:
                self.ctl.power(self.n, False)
                self.record("~~ power cut after the failure")
            return
        try:
            swd_dump(self.ctl, self, self.dump_spec, self.args, self.log)
        except Exception as e:
            self.dump_error = e
            self.log(f"RIG ERROR: SWD dump of board {self.n} failed: {type(e).__name__}: {e}")

    def run(self, stop):
        try:
            self.ctl.power(self.n, False)
            time.sleep(self.args.off_ms / 1000)
            self.ser.reset_input_buffer()
            while not stop.is_set():
                self.ctl.power(self.n, True)
                self.record("~~ power on")
                # Some cuts fall during start-up recovery itself
                if random.random() < self.args.early_fraction:
                    on_for = random.uniform(*self.args.early_window)
                else:
                    on_for = random.uniform(0.3, self.args.max_on_s)
                self.pump(time.monotonic() + on_for)
                self.ctl.power(self.n, False)
                self.record("~~ power cut")
                self.stats["cuts"] += 1
                if not self.booted:
                    self.stats["cuts during start-up"] += 1
                # Lines sent just before the cut are still arriving: they count too
                self.pump(time.monotonic() + self.args.off_ms / 1000)
                if self.partial:
                    self.record(f"~~ broken off: {self.partial.decode(errors='replace').strip()}")
                self.partial = b""
                op = self.flash_op
                if op:
                    self.stats["cuts in erase" if op.startswith("FE") else "cuts in program"] += 1
                self.recent.append(f"~~ power cut{f' during {op}' if op else ''}")
                self.flash_op = None
        except Failure as e:
            self.error = e
            self.after_failure()
        except Exception as e:
            # A rig fault, e.g. the relay board, may affect every board: stop them all
            self.error = e
            stop.set()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--board", action="append", required=True, metavar="N:PORT",
                    help="board powered through relay N, its UART on PORT (repeat per board)")
    ap.add_argument("--swd-dump", action="append", default=[], metavar="N:RELAY:PROBE:TARGET",
                    help="after a failure of board N, hold its BOOTSEL with RELAY and dump its ffs area over SWD "
                         "with the Debug Probe of serial PROBE (TARGET rp2040 or rp2350)")
    ap.add_argument("--hours", type=float, default=1.0)
    ap.add_argument("--off-ms", type=int, default=300, help="power-off time; long enough for 3V3 to fall")
    ap.add_argument("--max-on-s", type=float, default=4.0)
    ap.add_argument("--early-fraction", type=float, default=0.2,
                    help="fraction of cuts aimed at start-up recovery")
    ap.add_argument("--early-window", type=lambda v: tuple(float(x) for x in v.split(",")), default=(0.03, 0.07),
                    metavar="FROM,TO", help="seconds after power-on that start-up recovery runs (measured: 0.04-0.06)")
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()

    random.seed(args.seed)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    logf = open(f"ffs_rig_{stamp}.log", "w")

    def log(msg):
        line = f"{time.strftime('%H:%M:%S')} {msg}"
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    ctl = Controller(log)
    dumps = {}
    for spec in args.swd_dump:
        n, relay, probe, target = spec.split(":")
        if target not in ("rp2040", "rp2350"):
            sys.exit(f"--swd-dump {spec}: TARGET must be rp2040 or rp2350")
        dumps[int(n)] = (int(relay), probe, target)
        ctl.bootsel(int(relay), False)
    boards = []
    for spec in args.board:
        n, port = spec.split(":", 1)
        boards.append(Board(int(n), port, ctl, args, log, f"ffs_rig_{stamp}_board{n}_uart.log", dumps.get(int(n))))

    stop = threading.Event()
    # A shell starts a background job with SIGINT ignored, so handle both signals explicitly
    stopped_by = []

    def on_signal(signum, frame):
        stopped_by.append(signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    threads = [threading.Thread(target=b.run, args=(stop,), daemon=True) for b in boards]
    for t in threads:
        t.start()
    end = time.monotonic() + args.hours * 3600
    while not stop.is_set() and time.monotonic() < end and any(t.is_alive() for t in threads):
        stop.wait(60)
        log("  ".join(f"board {b.n}{f' (FAILED {b.failed_at})' if b.failed_at else ''}: {dict(b.stats)}"
                      for b in boards) + f"  relay retries: {ctl.retries}")
    if stopped_by:
        log(f"stopped early by {stopped_by[0]}")
    stop.set()
    # Long enough for an SWD dump still in progress (openocd's own timeout is 60 s)
    for t in threads:
        t.join(timeout=90)
    for b in boards:
        b.uart_log.close()

    # Report first, so that a failure while powering the boards off can't hide it
    ffs_failures = [b for b in boards if isinstance(b.error, Failure)]
    rig_errors = [b for b in boards if b.error and not isinstance(b.error, Failure)]
    for b in ffs_failures:
        log(f"FAIL on board {b.n} at {b.failed_at}: see its report above")
    for b in rig_errors:
        log(f"RIG ERROR (not an ffs result) on board {b.n}: {type(b.error).__name__}: {b.error}")
    for b in boards:
        if b.dump_error:
            log(f"RIG ERROR: SWD dump of board {b.n} failed: {type(b.dump_error).__name__}: {b.dump_error}")
            rig_errors.append(b)
    for b, t in zip(boards, threads):
        if t.is_alive():
            log(f"RIG ERROR: board {b.n}'s thread did not stop")
            rig_errors.append(b)

    # Leave every board unpowered: a powered board runs its workload with no cuts, wearing its flash
    for b in boards:
        if b.frozen:
            log(f"board {b.n} left unpowered, its flash as the failure left it")
            continue
        try:
            ctl.power(b.n, False)
            log(f"board {b.n} left unpowered")
        except Exception as e:
            log(f"RIG ERROR: could not power board {b.n} off, so it may still be running: {e}")
            rig_errors.append(b)

    ok = [b.n for b in boards if b not in ffs_failures and b not in rig_errors]
    if ffs_failures:
        log(f"FAILED: ffs lost or corrupted a file on board {', '.join(str(b.n) for b in ffs_failures)}"
            + (f"; no failure on board {', '.join(map(str, ok))}" if ok else ""))
    elif rig_errors:
        log("STOPPED by a rig error: no ffs failure seen up to then")
    elif stopped_by:
        log(f"STOPPED early by {stopped_by[0]}: no ffs failure seen up to then")
    else:
        log("passed: no file lost or corrupted by any power cut")
    sys.exit(1 if ffs_failures else 2 if rig_errors else 3 if stopped_by else 0)


if __name__ == "__main__":
    main()
