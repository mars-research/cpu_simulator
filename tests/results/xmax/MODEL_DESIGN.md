# Xeon Max L1 fill-buffer model: design rounds, what fits, what controls what (2026-11-25)

Prefetch-only loop (1 thread, HBM, HW prefetchers off), pads 0..120 (`add` and `nop`), prefetcht0 / prefetcht1,
SMT on (sibling polling, the default truth) and off. Scorer: 69 "trend laws" with tolerances from run-to-run noise
(`designs/score.py`); CORE = mean over 14 law families (lower is better; ground truth vs itself 0.02),
PEBS = latency-distribution laws. Seed noise: CORE ±0.08, PEBS ±0.3. All scores below were re-run independently.

| model | CORE | PEBS | laws passed |
|---|---|---|---|
| current tree (`prqMode=replay nPRQ=16 replayDelay=2`, with `-smt`) | 2.15 | 0.84 | 13/69 |
| design S: FB-ID binding | 1.60 | 0.77 | 29/69 |
| r3a hcap: homeless threshold | 1.26 | 0.74 | 35/69 |
| r3b K16: S + new-miss window + idle steal | 1.07 | 0.73 | 41/69 |
| **final `fbid`** (seeds 1 / 2) | **0.88 / 0.89** | 0.55 / 0.79 | **47 / 48** |

## 1. Measured facts the model is built on

| fact | evidence |
|---|---|
| The sibling hyperthread never halts (all cpuidle states disabled), so ROB / LB / SB / IDQ are split in half | `one_thread_active` = 0; slots 3.2 per cycle vs 6.0 with cpu64 offline |
| The in-flight window is set by ROB entries | PEBS p99 / (cycles per line) = 44 lines SMT on vs 75 off (pad 0), 16.7 vs 29.4 (pad 16); a nop pad gives the same window as an add pad |
| Add and nop pads behave the same | equal up to pad ~56; nop diverges from pad 64 (legacy decode); same uops per line, so pressure is per ROB entry |
| Every t0 line is filled into L1 exactly once; each t0 is dispatched about once | l1d.replacement per prefetch 1.00; ~1.01 load-port uops per t0 |
| p (homeless share) is one function of fb_full for t0 add, t0 nop, t1 (pads ≥ 32) and SMT off | ~1.1–1.2·fb at low fb; saturates at **0.83 for fb ≥ 0.93** |
| The ~17 % direct floor is backlog-independent | direct rate (1−p)/c ≈ 0.014–0.017 per cycle at pads 0–16, SMT on and off |
| At saturation, each direct follows one ~4-cycle free-FB window | fb_full_periods ≈ 1−p; off-window 4.0 (on) / 3.3 (off) cycles |
| A replay hits L2 exactly when its FB grant came after the data arrived | swpf_hit = share of PEBS latency > ~W |
| Directs complete in exactly 5 cycles; homeless t0 latency rises with age up to ~W | PEBS, all t0 points |
| A t1 does not hold an FB until its data arrives | it would need 26–30 FBs; implied homeless t1 FB hold ~60 vs ~142 for t0 |
| Some t1 prefetches are dropped at pads 0/8 | 8 % / 1.6 % produce no offcore request; truth is per offcore request, so t1 pad 0 is 8.77 cycles per prefetch |

## 2. Final model (`prqMode=fbid`, diff `designs/fbid_final.diff`, memsys.py only; apply with `git apply` in tools/uiCA)

Parameters: `homelessMax=10 fbidWindow=8 fbidIdle=8 t2OverflowHold=60 fbidSig=reserved dropT2OnXQFull=false`,
gamma memory latency (`memLat=338 memLatMin=270 memLatSd=50`), uiCA `-smt` for SMT-on cases.

**Rules, and the measured trends each one controls** (from ablation: score change when the rule is removed)

| rule | hardware reading | controls (ablation Δ) | backing |
|---|---|---|---|
| ROB/LB/SB/IDQ halved with SMT on | static partitioning while the sibling is active | in-flight window, mid-pad throughput, PEBS tail; sweep error 19 % → 11.7 % with the old memory model | measured (SMT A/B, nop pad) + Chips and Cheese |
| Direct: a miss that finds a free FB takes it | normal L1 miss allocation | the 5-cycle PEBS directs | measured |
| Homeless: no free FB → sent to L2 at once (hwpf) and tagged with the oldest busy FB not yet tagged; takes that FB when it frees, with no re-dispatch; looks up L2 again | an FB-ID tag carried by the homeless request (Qualcomm US9934149-like) | rising-hazard PEBS shape and window, periods, xq_full, t1 behaviour (+0.54) | PEBS shape, 1.01 port uops, swpf_hit = late grants; tag choice is an assumption |
| Threshold K = 10: when ≥ K FBs are held by homeless fills, a freed FB is held open for new misses (next row); below K it goes to its tagged homeless request at once. Not a hard cap: after the window the homeless request still gets the FB | Gracemont exposes `L1_HOMELESS_THRESHOLD` (exact semantics unknown) | backlog-independent p floor ~0.83 (SMT on and off), p(fb) curve, SMT ratio (+0.23) | K fitted; flat for K 8–12 |
| At or above the threshold, a freed FB is offered to new misses for D = 8 cycles first, then to its tagged request | arbitration at the FB allocation port | p over pads, swpf_hit, xq_full (+0.23) | assumption; flat for D 6–10 |
| An FB with no tagged request goes to the oldest homeless request after D idle cycles | replaces the steal / deadlock fixes | throughput and U (no idle FBs), periods, nop = add (+0.61) | assumption |
| t1: homeless t1 holds its FB 60 cycles; t1 is not dropped when the XQ is full | t1 fills L2 only | t0/t1 ratio, t1 throughput, xq_full (+0.16 / +0.35) | 60 derived from the FB budget; drop rule from data |
| fb_full counts an FB reserved in its window as taken | PMU signal definition | p(fb) curve and periods only (+0.14) | modelling choice |
| Memory latency gamma (sd 50, min 270, mean 338) | HBM latency spread | p, fb_full, PEBS (+0.42 fixed; +0.29 sd 20) | **not measured**; load-bearing |

## 3. How close (final design, seed 1; model / measured)

| case | cycles/line | U | p | fb_full |
|---|---|---|---|---|
| t0 pad 0 | 11.67 / 11.24 | 28.9 / 30.1 | .84 / .83 | .92 / .93 |
| t0 pad 16 | 16.77 / 17.09 | 20.2 / 21.2 | .73 / .74 | .89 / .88 |
| t0 pad 48 | 20.29 / 21.20 | 16.7 / 15.7 | **.64 / .48** | **.81 / .62** |
| t0 pad 64 | 21.40 / 22.55 | 15.9 / 14.8 | **.59 / .37** | **.74 / .46** |
| t0 pad 96 | 25.06 / 25.11 | 13.6 / 13.1 | .06 / .15 | .15 / .16 |
| t0 pad 120 | **31.0 / 28.3** | 11.0 / 11.7 | 0 / .03 | 0 / .02 |
| t1 pad 0 (per prefetch) | 9.14 / 8.77 | 36.0 / 35.1 | **.89 / .71** | .81 / .95 |
| t1 pad 16 | 10.22 / 9.97 | 33.2 / 33.2 | .67 / .61 | .71 / .68 |
| t1 pad 48 | 16.98 / 17.03 | 20.0 / 19.1 | .36 / .31 | .51 / .39 |
| SMT off t0 pad 0 | 9.72 / 9.86 | 34.0 / 33.6 | .87 / .83 | .95 / .95 |
| SMT off t0 pad 16 | 13.44 / 13.28 | 24.8 / 24.5 | .76 / .82 | .89 / .94 |

Pad-0 extras, SMT on: swpf_hit .264 / .257; xq_full .14 / .16; PEBS p50 198 / 218, p99 640 / 505, ≤ 8 cycles
.178 / .167; fb_full periods .12 / .18 with 8- vs 4-cycle off-windows. Nop pads 0–56: mean cycles error 3.1 % (t0),
4.9 % (t1).

**Close:** throughput and U for t0 and t1 at all pads ≤ 96; the pad-0 p floor in both SMT modes; fb_full at pad 0 and
16; swpf_hit at pad 0; the SMT on/off shift; add = nop; the PEBS shape at pads 0 and 16.

## 4. What is missing or wrong in the simulator

1. **p and fb_full too high at pads 32–80** (pad 64: p .59 vs .37). The threshold window keeps favouring new
   misses (and so keeps homeless requests waiting) after the backlog is gone. K16 tracked this range better, so the threshold rule is too rigid; the real
   rule probably depends on occupancy more smoothly.
2. **FB grant order.** In every design, homeless grants are far from program order (13–28 % go to the oldest), so the
   ROB head waits 100–400 cycles and retirement and t0 arrival come in bursts. This makes the fb_full off-windows too
   long (8–50 vs ~4 cycles) and periods too few. Core-side fixes were ruled out: SMT allocation alternation breaks the
   core-only calibration (7.5 % → 80.6 %); retire alternation doesn't help. Strict oldest-first is ruled out by the
   PEBS shape. The real rule is "mostly in order but not FIFO", and it isn't found yet.
3. **t1 at pad 0:** too homeless (p .89 vs .71), XQ saturated; t1 drops (8 %) are not modelled in a way that fits.
4. **Pads ≥ 112:** 7–10 % too slow in every design. This is a core / front-end issue: rename-exec 0.25 cycles per add
   vs 0.21 measured, from the core-only check.
5. **SMT off:** PEBS p99 too long (981 vs 744); swpf_hit too low (.37 vs .47); pad-16 p .76 vs .82.
6. **Unmeasured inputs the model depends on:** the memory-latency spread (the biggest single sensitivity); the
   meaning of `L1_HOMELESS_THRESHOLD`; whether homeless t1s count toward the same threshold.
7. **Core-only (L1-resident) error 7.5 %:** separate front-end issue, untouched.

## 5. Suggested next measurements

- **Memory-latency distribution**, e.g. PEBS on demand loads at low load. This is the most load-bearing unmeasured input.
- **The threshold's semantics:** vary the number of t0s in flight at fixed pad, by limiting the in-flight window with SMT on and off or with a nop count, to see if the direct floor is a fixed FB count.
- **t1 PEBS at pads 0–16 (re-run; the pad-32 run was perturbed) and t1 swpf_hit,** to pin down the t1 path.

## Files

- Scorer and analysis: `designs/{score.py,analyze.py,run_base.sh}`.
  Usage: `bash designs/run_base.sh <uiCA dir> X $F; python3 designs/score.py <uiCA dir>/tests/xmax/build/compare_X -v`,
  with `F="prqMode=fbid homelessMax=10 fbidWindow=8 fbidIdle=8 t2OverflowHold=60 fbidSig=reserved dropT2OnXQFull=false memLatDist=gamma memLat=338 memLatMin=270 memLatSd=50"`.
- Final design: `designs/fbid_final.diff` (not merged into memsys.py; the tree still runs `prqMode=replay`).
- Earlier designs, agent briefs: `designs/earlier/` (README there). Plot / diagram scripts: `tools/` (`draw_model.py` makes `model_schematic.png`).
- Changes in the real tree:
  - `uiCA.py`: `-smt` flag, and a termination fix for long nop pads.
  - `compare.py`: `--padins nop`, `--only smtoff`, `--nosmt`.
  - `gen.sh`: `PADINS`.
  - `make_truth.py`: `pfo_sweep_nop`, `pfo_smtoff`, `pebs_smton`.
  - `lfb_rules`: `run_roi.sh` / `pebs.sh` `BW_BIN`, `bw_roi_nop`, `sweep_pad_nop.sh`.
