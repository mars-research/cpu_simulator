# Branch misprediction microbenchmark (Xeon Max 9462, cpu0, 2.7 GHz fixed, prefetchers off)

Ground truth for adding a misprediction model to uiCA (which today assumes perfect prediction).

| file | what |
|---|---|
| `mispred.s` | loop body (same `.include` format as `test/exec_kernels`, label `1:` supplied by the wrapper): `jnz` on a byte that is 1 with probability p. Both sides do one add, and both paths are 8 instructions. |
| `nobranch.s` | control: the same loads and counts done as data flow; no data-dependent branch |
| `wrap.S`, `bench.c` | harness: one 16 KiB slice of random bytes (L1-resident), reused 4000 times; perf_event_open counts only the kernel calls |
| `run.sh`, `fit.py` | builds both, sweeps p, writes `results.csv`, fits cycles/iter vs mispredicts/iter |

## Result (`results.csv`)

    mispred : cycles/iter = 2.52 + 25.4 * mispredicts/iter    (linear from 0.01 to 0.40 misp/iter)
    nobranch: cycles/iter = 1.52, flat at every p

**About 25 cycles per mispredict** in this loop, where the branch resolves about 6 cycles after
its L1-hit load. That includes the flush, the resteer and the refill, minus whatever overlap the core
gets from independent loop work. The predictor partly learns the repeated 16 KiB pattern, so p=0.5 gives
0.40 misp/iter, not 0.50. That doesn't affect the slope, because the x axis is the measured
mispredict count.

## The uiCA misprediction model (`src/branchpred.py`, `FrontEnd.cycle`; `-state` only)

    uiCA.py k.o -arch EMR -state s.json -branchPredictor tage [-mispredictPenalty 13]

1. **Which executions mispredict.** A predictor runs online over the executed conditional branches, in
   execution order: `bimodal` (2-bit counters per branch), `gshare`, or `tage`, a small TAGE with 4 tagged
   tables, histories of 8/16/32/64, and use-alt-on-new-allocation. jmp, call and ret are assumed correct.
   For a macro-fused cmp+jcc the flag goes on the fused uop.
2. **What a mispredict costs.** The trace has only the correct path, so wrong-path uops are not simulated.
   Their entire effect on correct-path work is a bubble: once the mispredicted branch enters the IDQ, the
   front end delivers nothing younger until

       resume = (cycle the branch uop executes) + mispredictPenalty

   Uops the front end decoded in the meantime wait (`heldUops`) and then go into the IDQ. The cost per
   mispredict is therefore not a constant. It is the **resolve wait** (branch in IDQ → issue → its
   load and compare execute) plus the penalty (redirect, RAT recovery, refill), **minus the work already
   in the ROB that keeps executing during the bubble**.
3. **Output.** Mispredicts per round, the average resolve wait, front-end stall cycles per round, and the
   mispredicts per branch offset (`-memJson` → `mispredict`).

### Calibration on mispred.s (emulation, one 16 KiB pass; `state_p*.json`)

The model gives cycles/iter = 2.00 + (12 + penalty) × mispredicts/iter. The resolve wait is 13 cycles:
IDQ → issue → L1 load (5) → test → jnz, with about 1 cycle of overlap. **A penalty of 13 matches the
measured 25.4 cycles per mispredict**, and is now the EMR default. The measured intercept, 2.52 against
uiCA's 2.00, is a separate front-end issue with taken branches (see below).

### Validation on DRAMHiT D_scalar (fill 10%, 1 thread; cycles per find, 1 round = 4 finds)

| | measured | uiCA, no mispredicts | uiCA + tage | mispredicts/find model / real | cycles per mispredict model / real |
|---|---|---|---|---|---|
| trace, SMT off | 16.86 | 12.21 | **17.53** | 0.29 / 0.25 | 18.4 / ~17 |
| emulation, SMT off | 16.86 | 11.49 | **14.87** | 0.21 / 0.25 | 16.4 / ~17 |
| trace, SMT on | 20.58 | 13.78 | 14.87 | 0.07 / 0.25 | (trace snapshot unrepresentative) |
| emulation, SMT on | 20.58 | 13.21 | **16.60** | 0.21 / 0.25 | 15.3 / – |
| D_best trace (control), SMT off | 11.77 | 10.43 | 10.13 | 0.015 / 0.001 | – |

What this shows:
- **The cost is the resolve wait, not the pipeline penalty.** In D_scalar the slot-0 `jne` waits about
  20 cycles (30 with SMT) from IDQ to execution, because its bucket load waits on a prefetch that is
  still in flight. That wait is longer than the penalty itself. The model has no constant tuned to
  D_scalar, yet it gives ~16–18 cycles per mispredict there against 25 in the L1 kernel, which matches
  the ~17 net from the top-down counters. The memory-bound loop overlaps more of each bubble with
  older loads still in flight.
- **Why mispredicts reduce memory-level parallelism.** During the bubble no younger finds issue, so
  their prefetches are not sent. That is the drop from 29 to 20 reads in flight measured earlier. The
  model reproduces it because the memory model only sees requests from uops that actually issue.
- **The SMT-on trace has the wrong mispredict rate.** It was captured at the start of the find pass
  (x ≈ 0.12), where 95% of keys are in slot 0, so its 0.07 mispredicts/find is too low. The
  emulation's synthetic table follows the whole-run slot distribution (82% in slot 0) and is the
  better input there.
- **Remaining gaps:**
  - Emulation is still 2–4 cycles low. The no-mispredict base is already lower than trace mode.
  - SMT on is underpredicted: the sibling thread shares the front end and recovery, which isn't modeled.
  - The D_best control is 3% *faster* with the bubble model. It has 0.015 mispredicts/find (real: 0.001)
    and stalls 1.2 cycles/find, but its throughput improves, so the bubble seems to relieve some contention
    elsewhere in uiCA. This needs a look.
  - The model doesn't include wrong-path memory traffic. Wrong-path loads can act as prefetches (useful)
    or occupy fill buffers (harmful).

## uiCA without a predictor (`-TPonly`, static)

    mispred 1.50   nobranch 1.50

The gap has two parts:
- At p=0 the measured value is 2.37 vs 1.50. The always-taken `jmp 3f` gives 2 taken branches per
  iteration, which costs extra on the front end.
- The +25.4 cycles per mispredict is missing entirely.

