# Usage

uiCA (uops.info Code Analyzer) extended with an execution-driven memory model, calibrated on a Xeon Max 9462
(Sapphire Rapids + HBM). Set up first: `environment.md`. All commands run from the repo root.

## Layout

| path | what |
|---|---|
| `usage.md`, `environment.md` | how to run / how to set up |
| `src/` | all source: the simulator (`uiCA.py` entry point, `memsys.py` memory model, `execstate.py` / `tracestate.py` execution-driven input, `instructions.py`, `microArchConfigs.py`, `facile.py`, `convertXML.py`, ...), the native programs (`bw_roi.c`, `steptrace.c`), the XED submodules (`XED-to-XML/`, `mbuild/`) |
| `scripts/` | helpers: environment (`setup_env.sh`, `requirements.txt`), machine (`setup_hbm.sh`, `prefetch_control_hbm.sh`), native build (`build_native.sh`, `loops.py`, `src/cpus_shim.c`), measurement (`run_roi.sh`, `pebs.sh`, `lbr.sh`, `sweep_pad*.sh`, `smt_nop_runs.sh`, `t1_pebs_runs.sh`, `t1_core_runs.sh`, `t1_smtoff_runs.sh`, `fbper_runs.sh`, `cha_tor.sh`, `pad0_grid_runs.sh`, `pad8_sweep_runs.sh`), analysis of raw logs (`an_*.py`, `analyze.py`, `make_truth.py`), simulation helpers (`gen.sh`, `runcore.py`, `run_base.sh`), plots (`plot_pebs.py`, `draw_model.py`, `plot_t1.py`, `plot_pad8.py`) |
| `test/` | `compare.py` (model vs ground truth), `score.py` (69 trend laws), `test_execstate.py`, `test_rename_exec_alias.py`, `exec_kernels/`, `exec_probe.json` |
| `reports/` | `DESIGN.md` (fill-buffer model design rounds, open problems, next measurements), `DATA.md` (data behind each modelling decision), `NOTE.md` (how counters are measured and combined), `CHANGES.md` (changes vs upstream uiCA), figures (`*.png`) |
| `data/` | `xmax_logs/` (every raw run), `xmax_ground_truth.json` (truth built from them), `designs/` (memory-model design patches, unmerged), `sweep_pad.csv`, `bw_roi_loops.s` (loops of the early runs' binary) |
| `build/` | generated, ignored: `xed*.so`, `instrData/`, native binaries, uiCA kernels/states (`build/xmax/`), compare outputs |
| `shell.nix` | pinned native toolchain (`environment.md`) |

## Simulate

    echo ".intel_syntax noprefix; l: add rax, rbx; add rbx, rax; dec r15; jnz l" > build/t.s
    as build/t.s -o build/t.o
    .venv/bin/python src/uiCA.py build/t.o -arch EMR          # -arch SKL, ICL, ... or all; -TPonly; -trace out.html
    .venv/bin/python src/uiCA.py k.o -arch EMR -state s.json -branchPredictor tage   # branch mispredictions (-state only; see src/branchpred.py, data/mispredict)

With the memory model: `-state <state.json>` (initial registers and memory; format in the `src/execstate.py`
docstring; example `test/exec_probe.json`), `-memJson <out.json>` (memory-model statistics), `-smt` (sibling
hyperthread active: ROB / load / store buffers / IDQ halved). Options of upstream uiCA: `src/uiCA.py -h`.

## Step through a kernel interactively (learning view)

    ./run_emulator kernel.s                                   # web view at http://127.0.0.1:8765/ (Intel syntax; default state: cold 1 GiB `buf` at rdi, 200 rounds)
    ./run_emulator build/xmax/pfo_t0_p0.o --state build/xmax/states/pfo_t0_p0.json --smt --open   # --open: also open the browser
    ./run_emulator kernel.s --port 9000                       # another port (e.g. two kernels side by side)
    ./run_emulator kernel.s --tui                             # terminal (curses) view instead
    ./run_emulator kernel.s --rounds 20 --dump 400            # no UI: print the screen after 400 cycles

Web interface: every structure (IDQ, ROB, RS, LB, SB, ports, LFB, homeless queues, PRQ, stalled misses, L1->L2 path,
XQ and the queues in front of it, in-flight lines, L1 / L2 / LLC contents) has an occupancy bar; click one to list
every entry with all its fields (sortable columns, filter box). Also: code with breakpoints (click the number),
registers, memory at any expression, event log, the memory-model parameters; step / step N / next retire / next round
/ go to any cycle, also backward (◀ back, ◀ back N; rewinding re-simulates from cycle 0, about 20k cycles/s) / continue / play at 1-25 cycles per second or as fast as possible (keys: space, n, i, p, c, b = back).

A gdb-like curses view (`src/learn.py`), one cycle per step: code, architectural registers (as of the oldest
unretired instruction), memory, IDQ / ROB / RS / LB / SB occupancy and stall flags, scheduler ports (per port: unit,
uops waiting in the RS and ready ones held back, a dispatch timeline of the last cycles where each character is the
CODE index of the dispatched instruction, `.` idle, `!` ready but not dispatched, busy / wait %, and what it did last
cycle), every ROB entry
with its state (deps, ready, exec, mem, FBwait, done) and why the head waits, fill buffers, PRQ, XQ and the queues in
front of them, cache occupancy, and an event log. Keys: p = play / pause (1 cycle per second; + / - = 2x faster / slower), space = 1 cycle, n = next retire, i = next round,
c = continue, g = go N cycles, b = breakpoint on an instruction, x = memory address (`rsp`, `buf+0x40`, `rdi+rax`),
r = XQ entry list, arrows / PgUp / PgDn = scroll the ROB, h = help, q = quit. Best at 230+ columns.

## Check the model against the Xeon Max truth

    .venv/bin/python test/compare.py                          # core-only + misses, ~10 s; mean abs error
    .venv/bin/python test/compare.py --only sweep             # pad sweep t0/t1 0..120 (--padins nop, --only smtoff)
    .venv/bin/python test/compare.py --set nPRQ=12 prqMode=replay   # memsys overrides (src/memsys.py PRESETS)
    bash scripts/run_base.sh $PWD X key=val ...; .venv/bin/python test/score.py build/xmax/compare_X -v   # trend-law score
    git apply --directory=src data/designs/fbid_t1.diff      # try a design patch (reports/DESIGN.md §6.5)

Unit tests: `.venv/bin/python test/test_execstate.py`, `.venv/bin/python test/test_rename_exec_alias.py`.

## Measure on the Xeon Max

    scripts/setup_hbm.sh                                      # once per boot; `scripts/setup_hbm.sh check` to verify
    scripts/build_native.sh                                   # pinned build + loop-layout check
    BW_PFONLY=1 PAD=16 scripts/run_roi.sh t0 1 my_pfo_t0_p16  # -> data/xmax_logs/my_pfo_t0_p16.{out,core.perf,unc.perf}
    python3 scripts/an_roi.py my_pfo_t0_p16 1                 # summary (also an_hint.py, an_pebs.py, an_sweep.py)
    scripts/pebs.sh t0 16 pebs_my_t0_p16                      # PEBS latency samples -> data/xmax_logs/<tag>.lat
    scripts/lbr.sh t1 48 lbr_my_t1_p48                        # timed LBR retire gaps -> data/xmax_logs/<tag>.gaps
    .venv/bin/python scripts/make_truth.py                    # rebuild data/xmax_ground_truth.json from the logs

`run_roi.sh` env: `PAD`, `BW_PFONLY=1` (prefetch-only loop), `CORE=<events>` (3 fixed + at most 4 programmable),
`BW_BIN=build/bw_roi_nop` (nop pads), `BW_MEM=512mb` (per-thread footprint, default 1gb), `BW_CPUS=0,64` (pin the threads to these cpus, e.g. both siblings of core 0,
through the LD_PRELOAD `build/cpus_shim.so`; bw_roi itself is unchanged), `LOGS=<dir>`, `OVERWRITE=1` (an existing tag is refused otherwise),
`FORCE=1` (skip the machine-state check). New runs land next to the committed ones in `data/xmax_logs/`; add them to
`scripts/make_truth.py` to make them truth. Run sets behind the truth: `scripts/sweep_pad.sh`,
`scripts/sweep_pad_nop.sh`, `scripts/smt_nop_runs.sh`. Counters per kind of run: `reports/NOTE.md`.

## Ground truth (`data/xmax_ground_truth.json`)

- `core_only`: prefetch-only t0 loop over 256 L1-resident lines, pad 0-48 dependent `add` per line: front end /
  rename only (cycles per line, uop sources).
- `pfo_t0_misses`: the same loop over 1 GiB on HBM (every prefetch misses), pads 0 / 16 / 48: cycles per line,
  U and W (offcore occupancy), p (hwpf share), fb_full, xq_full, L1 fills per prefetch.
- `pfo_sweep` / `pfo_sweep_nop`: t0 and t1, pads 0-120, `add` vs `nop` pad (same columns); `pfo_t0_replay`:
  swpf_hit, fb_full_periods at pads 0 / 48 / 120.
- `pfo_smtoff`: t0 pads 0 / 16 with the sibling hyperthread offline (full ROB; uiCA without `-smt`). All other
  truth is SMT-on (sibling polling, structures halved: uiCA `-smt`, which compare.py passes automatically).
- `pebs_smton`, `pebs_extra`: PEBS prefetch latency quantiles (dispatch -> FB grant); raw samples in
  `data/xmax_logs/*.lat`.
- `pfo_t1_pebs`: t1 pads 0-48, counters and PEBS from back-to-back runs (`scripts/t1_pebs_runs.sh`): drops, swpf /
  hwpf, swpf_hit, fb_full periods, PEBS quantiles and the share served at first dispatch (`le8`).
- Not in the JSON: timed LBR retire gaps `data/xmax_logs/lbr_*.gaps` (`scripts/lbr.sh`; model: `retire_gaps` in
  `-memJson`), and the t1 core-side runs `t1disp_*`, `t1stall_*`, `t1hot_*`, `t1tlb_*`, `t0tlb_*`, `t1fp_*`
  (reports/DESIGN.md §6.7).
- `facts`: measured core-side constraints (top-down at pad 0, stall fractions, slots per cycle and uop drops with
  SMT on / off, load-port uops per t0 ~1.01, t1 offcore share per prefetch, PEBS in-flight window in lines) and
  the documented structure sizes the model uses.

Log tags in `data/xmax_logs` (1 thread on 1 core unless `8x1` = 8 cores): `pfo` = prefetch-only, `hint` /
`pfohint` = l2_rqsts.hwpf_miss / swpf_miss runs, `dld` = demand-load hit counts, `roi` = with demand load,
`_p<N>` = pad N, `_hot` = L1-resident, `nop_` = nop pad, `smtoff_` = sibling offline, `pebs_*.lat` / `t1pebs_*.lat` = PEBS samples, `lbr_*.gaps` = timed LBR, `_llc` = 64 MiB footprint (LLC hits), `fbp_*` = FB-full episodes (`fbper_runs.sh`), `smt2_*` = 2 threads on the two siblings of core 0, `sw8[fb]_*` = pad sweep 0–80 (`pad8_sweep_runs.sh`).
