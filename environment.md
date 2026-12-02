# Environment

Two toolchains: a Python virtualenv for the simulator, and a pinned nix shell for the native programs.
Everything generated goes to `build/` or `.venv/` (both ignored by git).

## System packages (Ubuntu 24.04)

    sudo apt-get install gcc python3-venv python3-dev wget git        # simulator
    sudo apt-get install msr-tools numactl                          # measuring on the Xeon Max
    # nix (https://nixos.org/download): only for scripts/build_native.sh

`libnuma-dev` is not needed: the native build takes numactl from nix.

## Python (simulator, tests, analysis): `.venv`

    scripts/setup_env.sh          # FORCE=1 to rebuild everything

It does, idempotently:
1. `git submodule update --init src/XED-to-XML src/mbuild`
2. `python3 -m venv .venv`; `pip install -r scripts/requirements.txt` (unicorn: the emulator behind `-state`;
   setuptools: needed by the XED build; matplotlib, numpy: plots; plotly: upstream `-graph`)
3. XED as a Python extension: `src/XED-to-XML/mfile.py pymodule` -> `build/xed.cpython-<ver>-<arch>.so`. It only
   loads in the Python it was built with, so always run with `.venv/bin/python`.
4. Instruction tables: uops.info `instructions.xml` -> `src/convertXML.py` -> `build/instrData/`.
5. Check: a 2-instruction loop must simulate at 2.00 cycles per iteration.

`src/buildpath.py` puts `build/` on `sys.path`, so `src/uiCA.py` finds `xed` and `instrData` from any directory.

Do not run upstream uiCA's `setup.sh` (removed here): it ends with `git submodule deinit` and
`rm -rf .git/modules/*`, which destroys a submodule checkout such as DRAMHiT's `tools/uiCA`.

## Native programs: `shell.nix`

    scripts/build_native.sh       # -> build/bw_roi, build/bw_roi_nop, build/steptrace

The script enters `nix-shell shell.nix` itself. The shell pins DRAMHiT's toolchain: mars-research/nixpkgs
`e0a42267`, gcc 11.3 (nix wrapper), numactl, `NIX_ENFORCE_NO_NATIVE=0` (otherwise the wrapper strips
`-march=native`).

The pinning is load-bearing. The ground truth depends on the alignment of the measured loops in a 64-byte line
(`scripts/make_truth.py` OFF / OFFNOP, passed to uiCA as `-alignmentOffset`), and the alignment depends on the
compiler. This shell reproduces all 64 offsets and the committed numbers. Ubuntu's gcc 13 gives different loops: it
reloads the buffer pointer every iteration and runs about 10 % slower at pad 0. After building, the script runs
`scripts/loops.py --check` and deletes binaries whose layout differs (`ALLOW_LAYOUT=1` keeps them).

## Machine state (Xeon Max 9462, for measurements)

    scripts/setup_hbm.sh          # apply (sudo); `check` to verify; `undo` to revert. Reset by a reboot.

Sets: core 2.7 GHz fixed, turbo off, all C-states off (so the idle sibling hyperthread never halts and the core's
structures stay split: part of the truth), prefetchers off (MSR 0x1a4 = 0x2f via `scripts/prefetch_control_hbm.sh`;
0xf leaves one running on this part), 4096 x 2 MiB pages on HBM node 2. Checks: uncore at 2.5 GHz (set by firmware),
sibling cpu64 online (SMT on is the default truth). `scripts/run_roi.sh` and `scripts/pebs.sh` refuse to run unless
the check passes (`FORCE=1` skips it). This replaces DRAMHiT's `scripts/setup_hbm.sh`, with differences: the stock msr
driver instead of msr-safe, and no 1 GiB pages, THP change or `/mnt/huge` mount (bw_roi does not use them).
