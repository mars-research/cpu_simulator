# Brief v2: hardware-plausible L1 fill-buffer model for Xeon Max — follow general trends, do not overfit

## Goal
Improve the cycle-level memory model (`memsys.py`, driven by the uiCA core) so that ONE mechanism with ONE fixed,
physically meaningful parameter set follows the measured trends of a prefetch-only loop on a Xeon Max 9462
(Sapphire Rapids = Golden Cove core, HBM, 1 thread, HW prefetchers off):
- across pad = 0..120 extra instructions per line (two pad kinds: dependent `add r11,1`, and single-byte `nop`),
- for prefetcht0 (fills L1) AND prefetcht1 (fills L2 only),
- with the sibling hyperthread active (SMT on, the default ground truth; uiCA `-smt` halves ROB/LB/SB/IDQ) AND off.
Trends and mechanisms matter more than hitting any single point. Report errors over the whole sweep, not just pad 0.

## Ground truth (all in /opt/DRAMHiT/tools/uiCA/tests/xmax/ground_truth.json; raw logs in ../results/xmax/logs)
- `pfo_sweep[t0|t1][pad]` (add pad) and `pfo_sweep_nop[t0|t1][pad]` (nop pad): cycles_per_line, U (offcore reads
  outstanding / cycle), W (offcore latency), p_hwpf (share of prefetches sent as L2 HW prefetch = "homeless"), swpf
  (share that took an FB directly), fb_full_frac (l1d_pend_miss.fb_full / cycles), xq_full_frac, l1_fills_per_prefetch.
  Add and nop sweeps are nearly identical up to pad ~64 (same uops per line); at pads >= 104 the nop loop is slower
  (likely legacy-decode bound: 120 one-byte nops do not fit the DSB), so treat nop pads >= 104 as a front-end effect.
- `pfo_t0_replay[0|48|120]` (t0, add pad): swpf_hit (0.257/0.013/0.000 per prefetch: an SW-prefetch L2 lookup that
  hits), references (= 1 + swpf_hit), fb_full_frac, fb_full_periods (rising edges per prefetch: .181/.276/.035).
- `pfo_smtoff.t0[0|16]` (SMT off): pad 0: 9.86 c/l, U 33.6, W 332, p .831, fb .949, periods .154, xq .74, swpf_hit .467,
  PEBS mean 326 p50 359 p99 744; pad 16: 13.28 c/l, U 24.5, p .82, fb .941, periods .176, xq 0, swpf_hit .137, PEBS
  p50 137 p99 390. SMT on for comparison: pad 0 11.24 c/l, U 30.1, p .83, fb .936, periods .181, xq .16, swpf_hit .257.
- PEBS t0 latency samples (dispatch -> completion; clock starts at the first dispatch; "complete" for a prefetch is
  taken to be its FB grant): logs/pebs_t0_p0.lat, pebs_t0_p16.lat (SMT on), pebs_smtoff_t0_p0.lat, pebs_smtoff_t0_p16.lat,
  pebs_nop_t0_p16.lat, pebs_t1_p0.lat, pebs_t1_p32.lat. Summaries in ground_truth.json `pfo_smtoff...pebs`, `pebs_smton`.
  SMT-on pad 0: 16.7 % <= 8 cycles (directs), then a density RISING with age up to ~W, p50 218, p99 505.
- `core_only` (L1-resident hot loop, pads 0..48): model core-only error ~7.5 % (separate front-end issue; leave it).
- Other measured facts: every t0 line is filled into L1 exactly once (l1d.replacement/prefetch = 1.00);
  swpf_miss + hwpf_miss = 1; ~1.01-1.02 load-port uops per t0 (so no large re-dispatch storms); W ~ 323-339 flat
  across pads; top-down at pad 0: back-end bound 68 %; with SMT on the sibling never halts (one_thread_active = 0);
  the PEBS window in lines (p99 / cycles per line) is ~44 (SMT on) vs ~75 (SMT off) at pad 0 and 16.7 vs 29.4 at pad 16,
  i.e. the ROB (256 | 512) sets the in-flight window; a nop pad gives the same window as an add pad (ROB, not registers).
- KEY: p is ~0.83 at pad 0 with SMT on AND off although the backlog nearly doubles, and fb_full_periods ~ 1 - p.
  Whatever decides direct vs homeless appears NOT to depend on the backlog size.

## Prior designs (code in /tmp/nix-shell.4HmaW7/claude-20023/-opt-DRAMHiT/6ee1d947-9089-4e86-ae04-f861c042caa1/scratchpad/design{A,B,C,S}; read their diffs)
- current tree: prqMode=replay (PRQ freed at L2 pickup, oldest-first replay into freed FBs, rp-cycle race with new t0s).
  Pad 0 XQ-bound (U 36), p ~.9-.97, fb_full 1.00 with no periods; mid pads too fast.
- A (wake-all P6 block code): reproduces fb_full shape/periods, but storms of 4-17 re-dispatches/t0 (contradicts 1.01),
  wrong latency shape, p too low. Rejected as the FB service rule.
- B (PRQ held to FB grant, claims 7/17 + data-ready-first + reserve): fb_full via "all 16 FBs allocated" fits pad 0,
  swpf_hit and latency shape do not; pad 48 fb_full too low.
- C (random pick + ROB 256): good throughput/U/p at pad 0, clustered latency, swpf_hit high.
- S (FB-ID binding: a homeless t0 is tagged with the oldest busy FB not yet bound and takes exactly that FB when it frees,
  re-looking-up L2; `prqMode=fbq fbqLink=oldestFree`, gamma memory latency sd 50 min 270 mean 338): rising-hazard PEBS
  shape (TV 0.09 at pad 0), pads 16/48 fit in both SMT modes; FAILS p at high backlog (.94 SMT on, 1.00 SMT off) and the
  fb_full off-windows (~45 cycles instead of ~4); t1 not handled (homeless t1 queued for an FB it does not need).
- Untested candidates for a backlog-independent direct share: a cap on FBs held by homeless requests (Gracemont has an
  MSR field L1_HOMELESS_THRESHOLD; with H_o ~142, H_d ~361, p .83 needs ~10-11 of 16; a naive cap of 10 deadlocked into
  idle FBs because the ROB head is a homeless t0 that cannot get an FB, so no new t0 arrives to use the reserved ones);
  a fixed arbitration share between new demand and homeless requests at a freed FB.

## How to run
Copy: `D=<your dir>; mkdir -p $D && rsync -a --exclude .venv --exclude tests/results /opt/DRAMHiT/tools/uiCA/ $D/uiCA/ && ln -s /opt/DRAMHiT/tools/uiCA/.venv $D/uiCA/.venv`
then `cd $D/uiCA/tests/xmax && taskset -c 16-63 ../../.venv/bin/python compare.py --only sweep [--padins nop] [--hints t0 t1] [--pads ...] --tag <unique> --set key=value ...`
(SMT-on truth is simulated with uiCA -smt automatically; `--only smtoff` runs the SMT-off cases with full structures;
`--only core` the hot loop). Results in build/compare_<tag>.json. Always use taskset -c 16-63 (cpu 0/64 are the
measurement core; keep them free). Never edit /opt/DRAMHiT; no perf / hardware runs.

## Rules
- Hardware plausibility first: every rule maps to a structure/state/signal; say whether it is backed by a measurement,
  a patent/doc, or is an assumption. Few, fixed, meaningful parameters; the SAME parameters for every case.
- Do not overfit: judge a design by the trend error over all pads (t0 and t1, add and nop pads up to 96, SMT on and off),
  plus the pad-0 detail (p, fb_full, periods, swpf_hit, PEBS shape). Report a single summary error table.
- Report honestly: list what does NOT fit. Claims will be independently re-run and checked; include exact commands.

## Deliverable (final message, concise)
1. Mechanism in plain words. 2. Trend table: for t0 and t1 (add pad), pads 0/16/32/48/64/96/120: cycles/line, U, p,
   fb_full model vs measured; nop-pad mean error; SMT-off pads 0/16; pad-0 extras (periods, swpf_hit, PEBS p50/p99/<=8,
   xq_full). 3. Exact commands and file paths (diff). 4. Designs tried (one line each). 5. What does not fit and why;
   weakest assumptions.
