# pico_ffs tests

Two kinds of test check that `pico_ffs` keeps the guarantees in `src/rp2_common/pico_ffs/README_ffs.md`, above all
that a power cut never loses or corrupts a file.

| | `host_sw_test` | `powercut_hw_test` |
|---|---|---|
| What it is | The real `ffs.c`, built for Linux and run on a simulated NOR flash | Real Picos whose power a USB relay board cuts at random moments |
| What it covers | A power cut at every flash operation in every fault mode, flash errors, and a second cut during recovery; the same every run | What real flash does when its power is cut, such as weak cells; random cuts, many thousands of them |
| What it needs | A Linux PC with CMake and a C compiler | A Linux host, a USB HID relay board, a Debug Probe per board, and some wiring |
| How long | Minutes to hours | Hours to days |

The host tests are the ones to run on every change. The hardware rig checks that their flash model is realistic:
when it finds a new kind of flash fault, add it to the host tests as a mode, so every later change is tested
against it.

## When to run what

| When | Run | Time |
|---|---|---|
| After any change to ffs | The host tests' quick check | 2–4 min |
| Before committing a change to ffs | The host tests' full suite | 54 min with `-j6` |
| After changing ffs or the host tests | The mutation check | 35 min |
| Before a release | The host tests with `--nested`, each port | 4 h each |
| For confidence on real hardware, or on a new board or flash chip | A soak on the rig | 6 h to a weekend |

## Quick start: host tests

From the SDK's root:

```bash
cmake -S test/pico_ffs_test/host_sw_test -B build-ffs-host-sw-test
cmake --build build-ffs-host-sw-test -j8
build-ffs-host-sw-test/ffs_host_sw_test_rp2040 --modes clean,err-before,err-after,err-twice   # quick check
ctest --test-dir build-ffs-host-sw-test -j6 --output-on-failure                                # full suite
test/pico_ffs_test/host_sw_test/mutation/run_mutants.sh                                         # mutation check
```

Each exits with 1 if anything fails.

## Details

- [`host_sw_test/README.md`](host_sw_test/README.md): how the simulation works, every fault mode and option, more
  commands with their run times, the mutation check, and the limits of a simulated flash.
- [`powercut_hw_test/README.md`](powercut_hw_test/README.md): the hardware and its wiring, settings, running a
  soak, long soaks, and reading a failure.
