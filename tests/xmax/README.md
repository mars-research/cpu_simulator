# Xeon Max 9462 (HBM) ground truth for the memory model

Everything needed to keep developing `memsys.py` without the machine: the measured numbers, the raw logs they come
from, the native program and scripts that produced them, and the uiCA kernels that reproduce the same loop.

| file | what |
|---|---|
| `ground_truth.json` | measured per-test numbers (built from the raw logs by `make_truth.py`) |
| `compare.py` | simulates every test with uiCA and prints model vs measured; `--set key=value` overrides memsys parameters |
| `gen.sh` | builds a uiCA kernel + state: the prefetch-only loop exactly as gcc compiled it (`native/bw_roi_loops.s`) |
| `runcore.py` | uiCA with EMR core parameters overridden (`Param=value -- <uiCA args>`), for core experiments |
| `native/` | `bw_roi.c` (program), `run_roi.sh` (perf ROI runner), `pebs.sh`, `an_*.py` (analysis), `METHOD.md` (how the counters are measured and combined), `fbmodel.py` (the standalone FB queueing model used before uiCA), `bw_roi_loops.s` (the compiled loops and their alignment) |
| `../results/xmax/README.md` | the data behind each modelling decision (core calibration, overflow evidence, model sweeps) |
| `../results/xmax/logs/` | every raw run: `<tag>.out` (program output, ROI seconds), `<tag>.core.perf` / `<tag>.unc.perf` (perf stat CSV), `pebs_*.lat` (PEBS load-latency samples) |

Usage (from this directory, after `../../setup.sh`-equivalent setup and `pip install unicorn` into `../../.venv`):

    python3 make_truth.py                                    # rebuild ground_truth.json from the logs (optional)
    ../../.venv/bin/python compare.py                        # current model vs measured (about 15 s)
    ../../.venv/bin/python compare.py --only mem --set nOverflow=12 fbArb=new

Tests in `ground_truth.json`:
- `core_only`: prefetch-only t0 loop over 256 L1-resident lines, pad 0-48 dependent `add` per line: front end /
  rename only (cycles per line, uop sources).
- `pfo_t0_misses`: the same loop over 1 GiB on HBM (every prefetch misses), pads 0 / 16 / 48: cycles per line,
  U and W (offcore occupancy), p (hwpf share), fb_full, xq_full, L1 fills per prefetch.
- `pfo_sweep` / `pfo_sweep_nop`: t0 and t1, pads 0-120, `add` vs `nop` pad (same columns); `pfo_t0_replay`:
  swpf_hit, fb_full_periods at pads 0 / 48 / 120.
- `pfo_smtoff`: t0 pads 0 / 16 with the sibling hyperthread offline (full ROB; run uiCA without `-smt`). All other
  truth is SMT-on (sibling polling, structures halved: uiCA `-smt`, which compare.py passes automatically).
- `pebs_smton`, `pebs_extra`: PEBS prefetch latency quantiles (dispatch -> FB grant); raw samples in `logs/*.lat`.
- `facts`: measured core-side constraints (top-down at pad 0, stall fractions, slots per cycle and uop drops with
  SMT on / off, load-port uops per t0 ~1.01, t1 offcore share per prefetch, PEBS in-flight window in lines) and
  the documented structure sizes the model uses.

Design study, scorer (69 trend laws) and the best memory-model design so far: `../results/xmax/MODEL_DESIGN.md`,
`../results/xmax/designs/` (`bash designs/run_base.sh <uiCA dir> TAG key=val ...; python3 designs/score.py
<uiCA dir>/tests/xmax/build/compare_TAG`).

Log tags in `../results/xmax/logs` (all 1 thread on 1 core unless `8x1` = 8 cores; `pfo` = prefetch-only,
`hint` / `pfohint` = l2_rqsts.hwpf_miss / swpf_miss runs, `dld` = demand-load hit counts, `roi` = with demand
load, `_p<N>` = pad N, `_hot` = L1-resident; see `native/METHOD.md` for the counters of each kind of run).
