# ffs power-cut rig

Cuts the power to a Pico and a Pico 2 at random moments while they run an ffs write workload, and checks
after every cut that each file holds its last completed write, or the write that was in progress.

## Hardware

![Rig wiring: one power relay, one BOOTSEL relay and one Debug Probe per board](wiring.svg)

| Part | Detail |
|---|---|
| Relay board | dcttech "USBRelay8", USB HID `16c0:05df`; relays 1-8 |
| Pico (RP2040) | A power relay and a BOOTSEL relay, and its own Debug Probe |
| Pico 2 (RP2350) | The same |

Any relays will do: `rig.conf` names the ones each board is wired to, and the probes' serial numbers. The examples
here use relays 1 and 2 for power and 3 and 4 for BOOTSEL. `rig.py` names each board after its power relay.

- Each relay's normally-closed contact feeds +5 V to its board's VSYS (pin 39); its normally-open contact is
  left unconnected (grounding VSYS through it caused problems with two boards). So a released relay powers
  the board, and an energised one cuts its power.
- **Never plug USB into a board in the rig**: USB's 5 V reaches VSYS through the board's VBUS-VSYS diode, so it
  would keep the board running through every cut. The boards are loaded over SWD instead (`load.sh`).
- Each board's TX (GP0) goes to its probe's UART RX. Probe TX to GP1 is disconnected so that it can't back-feed
  an unpowered board. SWD stays connected; checked: with a board's power cut, SWD can't reach it.
- `usbrelay.py` needs access to `/dev/hidrawN`: `udev/52-usbrelay.rules` gives it to `plugdev`.

## Settings

Each rig keeps its own settings in `rig.conf` (not tracked): copy `rig.conf.example` to `rig.conf` and set
the Debug Probes' serial numbers (from `ls /dev/serial/by-id/`) and `RIG_LOG_DIR`. The scripts read it
through `rig_config.sh` and stop, naming the setting, if one they need is missing.

Install the udev rules, with the user and this directory filled in:

```bash
sudo cp udev/52-usbrelay.rules /etc/udev/rules.d/
sed -e "s|@RIG_USER@|$USER|g" -e "s|@RIG_DIR@|$PWD|g" udev/53-usbrelay-cut.rules.in |
    sudo tee /etc/udev/rules.d/53-usbrelay-cut.rules >/dev/null
sudo udevadm control --reload
(crontab -l 2>/dev/null; echo "@reboot $PWD/cut_on_boot.sh") | crontab -
```

## Parts

- `dut/`: firmware for each board under test. It prints over UART: `BOOT`, `INIT rc`, a `FILE id seq len`
  line per file (or `none`, `corrupt`, `err`), `READY`, then `START w id seq len` / `START d id` and
  `DONE rc` for each write or delete. Files 0x20-0x23, up to 700 bytes, so ffs never fills.
- `rig.py`: powers each board on, reads its UART, cuts the power after a random 0.3-4 s, keeps reading what the
  board sent before the cut, then repeats. 20% of cuts aim at start-up recovery, 30-70 ms after power-on
  (measured: `BOOT` at about 40 ms, `READY` at about 60 ms). A board stops at its first file that is wrong: the
  rig reports it at once with the board's last 40 lines, and any other board carries on. A rig fault (e.g. the
  relay board) stops every board. It always leaves every board unpowered, so none runs on uncut, wearing its
  flash. Exit 0 passed, 1 an ffs failure, 2 a rig error, 3 stopped by SIGINT or SIGTERM.
- `usbrelay.py`: drives the relay board (`state`, `on N`, `off N`). A power relay on cuts its board; a BOOTSEL
  relay on holds its board's BOOTSEL (TP6) low. After the relay board is plugged in, every relay is off, so
  both boards are powered and running: cut them at once.
- After an ffs failure, `rig.py --swd-dump` powers the failed board up with BOOTSEL held, so no firmware
  runs, and reads its ffs area 8 times over SWD (`ffs_swd_dump_board<N>_*.bin`), listing any byte that
  read differently. `bootsel_check.sh` checks the BOOTSEL relays.
- `load.sh`: loads both boards over SWD, verifies them and erases the build's ffs area; for the Pico 2 that
  includes its partition table (`dut_pt.json.in`, with the 8 KB ffs partition at `RIG_FFS_OFFSET`).
- `uf2bin.py`: turns the partition table's UF2 into a binary for `load.sh`.
- `weekend.sh`: a long soak in segments, each on fresh ffs areas (see below).
- `cut_on_boot.sh`: cuts both boards, since a relay board that powers up has every relay off. Runs at boot
  (`@reboot` in the crontab) and whenever the relay board is plugged in (`udev/53-usbrelay-cut.rules.in`, via
  `systemd-run`). Logs to `$RIG_LOG_DIR/cut_on_boot.log`; it cuts the boards even with no `rig.conf`.

## Build and load

Build against the pico-sdk that holds the ffs under test:

```bash
export PICO_SDK_PATH=<that pico-sdk>
cmake -B build-pico -DPICO_BOARD=pico && make -C build-pico
cmake -B build-pico2 -DPICO_BOARD=pico2 && make -C build-pico2 all ffs_rig_pt
./load.sh            # or ./load.sh pico, ./load.sh pico2
```

## Run

```bash
. ./rig.conf
P=/dev/serial/by-id/usb-Raspberry_Pi_Debug_Probe__CMSIS-DAP__
./rig.py --hours 8 \
    --board ${PICO_RELAY}:${P}${PICO_PROBE}-if01 --board ${PICO2_RELAY}:${P}${PICO2_PROBE}-if01 \
    --swd-dump ${PICO_RELAY}:${PICO_BOOTSEL_RELAY}:${PICO_PROBE}:rp2040 \
    --swd-dump ${PICO2_RELAY}:${PICO2_BOOTSEL_RELAY}:${PICO2_PROBE}:rp2350
```

A flash program or erase that did not take is reported as a `NOTE` line and counted, and the workload carries on,
since ffs is meant to cope (W9); a file that reads back wrong still fails the run. A log `ffs_rig_<date>-<time>.log` is written to the current directory, with a progress line a minute,
and `ffs_rig_<date>-<time>_board<N>_uart.log` per board: every UART line, power-on and cut, timestamped
(roughly 10 MB per board per hour). Run it
detached (`setsid nohup ... &`) so it doesn't depend on the ssh session. Stop it early with
`kill -TERM <pid>`, where `ps -eo pid,args | grep "python3 .*rig\.py" | grep -v grep` gives the pid
(`pgrep -f` also matches the shell running it).

## Flash wear: overnight runs

Flat out, the workload erases each ffs sector about 11,000 times an hour (rated endurance 100,000), so a long
soak would wear the flash out and report it as an ffs failure. For long runs, build with the ffs area on fresh
sectors and a pause after each operation (each `BOOT` line shows both):

```bash
cmake -B build-pico-overnight -DPICO_BOARD=pico -DRIG_FFS_OFFSET=0x180000 -DRIG_OP_DELAY_MS=75
cmake -B build-pico2-overnight -DPICO_BOARD=pico2 -DRIG_FFS_OFFSET=0x300000 -DRIG_OP_DELAY_MS=75
make -C build-pico-overnight ffs_rig_dut && make -C build-pico2-overnight ffs_rig_dut ffs_rig_pt
BUILD_PICO=build-pico-overnight BUILD_PICO2=build-pico2-overnight ./load.sh
```

A 75 ms pause gives about 2,000-3,000 erases per sector an hour, but most cuts then land in the pause rather than
in an ffs operation. Pico flash is 2 MB (keep below the default area at 0x1FE000), Pico 2 flash is 4 MB.

### Wear ledger

Keep a ledger of the 8 KB areas each board has used: a line per run with its approximate erases per sector.
Move on to a fresh area before about 70,000. The UART logs give the exact count: one `FE` line per erase.

## Long soaks: weekend.sh

At a 75 ms pause each sector gets about 1,900 erases an hour (counted from the UART logs), so one area lasts
about 30 hours. `weekend.sh` splits a long soak into segments, each on its own fresh areas: it powers the boards
on, loads the segment's builds (erasing its areas), cuts the boards and runs `rig.py` with the SWD dumps. The
time to `UNTIL` is shared between the segments left, and over 30 h a segment is refused. A board that fails is
left out of later segments, cut, so its area stays as the failure left it; a rig error or a signal stops the run.

Build each segment's areas first (names must be `build-pico-wk-<offset>` and `build-pico2-wk-<offset>`):

```bash
export PICO_SDK_PATH=<that pico-sdk>
SRC=$PICO_SDK_PATH/src/rp2_common/pico_ffs     # or a copy of the ffs sources to test
for o in 0x1B0000 0x1C0000 0x1D0000; do
    cmake -B build-pico-wk-$o -DPICO_BOARD=pico -DRIG_FFS_OFFSET=$o -DRIG_OP_DELAY_MS=75 -DRIG_FFS_SRC_DIR=$SRC
    make -C build-pico-wk-$o ffs_rig_dut
done
for o in 0x340000 0x350000 0x360000; do
    cmake -B build-pico2-wk-$o -DPICO_BOARD=pico2 -DRIG_FFS_OFFSET=$o -DRIG_OP_DELAY_MS=75 -DRIG_FFS_SRC_DIR=$SRC
    make -C build-pico2-wk-$o ffs_rig_dut ffs_rig_pt
done
```

Check first with `CHECK_ONLY=1 ./weekend.sh ...` (same arguments): it checks the builds and the segment
lengths without touching the relays. Then run it detached, with `UNTIL` as a date or `+<hours>h`:

```bash
setsid nohup ./weekend.sh +48h <outdir> \
    0x1B0000:0x340000 0x1C0000:0x350000 0x1D0000:0x360000 >/dev/null 2>&1 &
```

`<outdir>/weekend.log` has a line per segment; each `<outdir>/seg<k>-*` holds `load.txt`, `console.txt` and
`rig.py`'s logs and dumps. To stop it, `kill -TERM` the `rig.py` process (not `weekend.sh`): the segment ends
with exit 3 and `weekend.sh` stops there.

`chain.sh` hands over unattended from a running soak to `weekend.sh`: it waits for the soak's `console.txt` to
end with `passed:` (or with a failure of the Pico 2 alone), reads
each board's flash chip ID with BOOTSEL held (`<dir>/flash_id_board<N>.txt`), tests `cut_on_boot.sh` and a real failure (the Pico 2 on `ffs_rig_dut_selftest`, area 0x320000, so the soak's area is never erased, while the
Pico carries on), then starts `weekend.sh` with the end time in `<dir>/until.txt` (editable until then). Any
failure stops it with both boards cut; its log is `<dir>/chain.log`.
