# Brief: a hardware-plausible L1 fill-buffer / homeless-prefetch model for Xeon Max (pad 0, prefetcht0)

## Goal
Find a hardware-plausible mechanism for the cycle-level memory model `memsys.py` (driven by the uiCA core model) that,
at **pad 0 with prefetcht0**, matches all of these ground-truth numbers at once (Xeon Max 9462 = Sapphire Rapids/
Golden Cove core + HBM, 1 thread on 1 core, HW prefetchers off, prefetch-only loop over 1 GiB):

| target (t0, pad 0)                         | measured | how measured |
|--------------------------------------------|----------|--------------|
| cycles per line                            | 11.24    | cycles / offcore_requests.data_rd |
| U (offcore reads outstanding per cycle)    | 30.1     | offcore_requests_outstanding.data_rd / cycles |
| W (offcore time per read)                  | 339      | outstanding / offcore_requests.data_rd |
| p (homeless share)                         | 0.83     | l2_rqsts.hwpf_miss / sw_prefetch_access.t0 (rest: swpf_miss 0.17) |
| fb_full (fraction of cycles)               | 0.936    | l1d_pend_miss.fb_full / cycles (see signal notes) |
| fb_full rising edges per prefetch          | 0.181    | l1d_pend_miss.fb_full_periods (cmask=1, edge=1) -> on ~60 cycles, off ~4 cycles, one period per ~64 cycles |
| xq_full (fraction of cycles)               | 0.16     | xq.full_cycles / cycles (XQ = 36 entries in the model) |
| swpf_hit per prefetch                      | 0.257    | l2_rqsts.swpf_hit: an SW-prefetch L2 lookup that hits (counted "when FB is not full") |
| l2_rqsts.references per prefetch           | 1.259    | = 1 + swpf_hit (exactly one extra L2 lookup per swpf_hit) |
| L1 fills per prefetch                      | 1.00     | l1d.replacement / prefetch: every t0 line ends in L1 exactly once |
| PEBS t0 latency (dispatch -> completion)   | median 218 cycles | earlier PEBS measurement at pad 0 |

Secondary sanity checks (do not have to match perfectly, but report them and do not break them badly):
t1 pad 0: cycles/line 9.53, U 35.05, p 0.65, fb_full 0.95, xq_full 0.92 (t1 fills L2 only; L1 fills 0).
t0 pad 48: cycles/line 21.2, U 15.7, p 0.48, fb_full 0.62 (fb_full_periods 0.276/prefetch, on ~51, off ~28).
t0 pad 120: cycles/line 28.3, U 11.7, p 0.03, fb_full 0.025.
Core-only (L1-resident, no misses) pad 0: 2.18 cycles/line (model 2.0); the core can issue t0s much faster than
the ~11 cycles/line the FBs allow, so at pad 0 the core is always ahead of the memory side.

Other measured facts (constraints):
- Top-down at pad 0 (no multiplexing): back-end bound 68 % of slots, front-end 12 %, retiring 20 %, bad speculation ~0;
  machine clears / mispredicts negligible; RS empty 61.5 % of cycles; cycles with no retirement 90.7 %.
  -> allocation is mostly blocked by a full back end (most likely the 512-entry ROB; LB is 192, ~7-9 uops per t0).
- l1d_pend_miss.fb_full is a yes/no signal: the cmask=2 version counts 0.
- Perf-list text: l1d_pend_miss.fb_full = "Counts number of cycles a demand request has waited due to L1D Fill Buffer
  (FB) unavailability" (includes SW prefetch). l2_rqsts.references: "True-miss excludes misses that were merged with
  ongoing L2 misses". l2_rqsts.swpf_hit counted "when FB is not full".
- Each t0 is dispatched to a load port ~once (1.01-1.02 load-port uops per prefetcht0 measured earlier).
- W is flat (~330-339) across pads, i.e. memory latency itself does not grow at pad 0.
- Retirement is in program order; a prefetch can retire only when complete.

Little's-law reasoning done so far (by the user and me; treat as hints, not facts):
with all 16 FBs always taken, mean FB hold H = 16 x 11.24 = 179; with direct hold ~ W + 22 = 361, the homeless
hold is ~142, so a homeless t0 waits k ~ 219 cycles for its FB (PEBS 218 agrees). Then the mean number of homeless
requests is lambda * p * k ~ 0.074 * 219 ~ 15-16. But fb_full is OFF for ~4 cycles every ~64 cycles, which is hard
to reconcile with ~15 homeless entries if the signal meant "at least one homeless entry exists". That conflict is
the core puzzle. Possible resolutions include (not exhaustive): the signal tracks a state that ends before the FB
grant (e.g. an entry is "woken" and stops being blocked while it re-dispatches), a cap on homeless entries with a
different admission rule, bursty FB releases, or a different fill path.

Hardware references (analogues, not Intel's documented design):
- Qualcomm patent US9934149: a miss that finds no free FB goes to L2 at once from a prefetch-request queue (PRQ,
  addresses only); PRQ entry freed after forwarding (claims 6/16) or held until an FB takes the replayed demand
  (claims 7/17); or a freed FB is reserved and L2 pushes the line into it (no replay).
- Intel P6 MOB patent US5724536: a load blocked because the FBs are full gets block code DCU_BLK (no wake-up ID);
  "a single signal indicates that the buffers are no longer full such that a load having a DCU block will be
  awakened" and its block code reset to NONE; "the oldest ready load is scheduled", one per cycle, muxed with
  dispatch-bus loads (priority unstated); a re-dispatched load "may block again".

## Code and how to run
- Model: `memsys.py` (class MemSystem; read its module docstring and the 'replay' code: `_miss`, `_overflow`, `tick`,
  `_replay`, `_picked`, `endCycle` samples, `summary`). Core: `uiCA.py` (calls memSys.tick / access / endCycle).
- Current best variant: `--set prqMode=replay nPRQ=16 replayDelay=2` gives at pad 0 t0: 8.9 cycles/line, U 36.0
  (XQ-bound, xq_full 1.00), p 0.97, fb_full 1.00 with 0 periods, ~70 homeless entries, swpf_hit 0. p moves with
  replayDelay (rp) but fb_full never drops below 1.00 because the homeless set never empties.
- Comparison: `cd <your copy>/tests/xmax && ../../.venv/bin/python compare.py --only sweep --hints t0 --pads 0 --tag <unique> --set key=value ...`
  (~3 s per run). It prints model vs measured and a "replay evidence" table (fb_full, periods per prefetch, mean
  on-stretch, swpf_hit vs model late replays). Results also in build/compare_<tag>.json (per case: 'TP' = cycles per
  line, 'avg' = summary dict). Any new config key you add to PRESETS can be set with --set.
- Model fb_full signal: summary key `fb_sig_frac` (cycles with sample field x[8] > 0) and `fb_sig_periods_per_cycle`
  (0->1 edges); x[8] = homeless entries (blocked + in-flight overflowed replays). Change or add signal definitions
  as your design requires (state clearly what hardware state the signal tracks).
- `pft0_late` in summary is meant to approximate swpf_hit (replays that find the line already in L2); check whether it
  is computed correctly before relying on it.

## Rules
- Work ONLY in your own copy: `D=<your dir>; mkdir -p $D && rsync -a --exclude .venv --exclude tests/results /opt/DRAMHiT/tools/uiCA/ $D/uiCA/ && ln -s /opt/DRAMHiT/tools/uiCA/.venv $D/uiCA/.venv`.
  Never edit files under /opt/DRAMHiT. Do not run perf or any hardware measurement (simulation only).
- Mechanisms must be hardware-plausible: say what structure / state / signal each rule corresponds to and whether it is
  backed by a measurement, a patent, or is your assumption. No arbitrary caps or fudge factors without a reason.
  Fitted parameters are fine if few and physically meaningful (state them).
- Iterate: propose -> implement -> run -> compare -> rethink. Keep a short log of each design tried and its numbers.
- Do not over-fit pad 0 at the cost of making the mechanism absurd; check the secondary cases at the end.

## Deliverable (final message, concise)
1. The best design: mechanism in plain words (hardware structures, states, arbitration, what the fb_full signal tracks).
2. Its numbers vs the targets above (table: pad 0 t0 all targets; t1 pad 0, t0 pad 48 and 120 sanity).
3. The diff: path of your modified memsys.py (and any compare.py change) plus the exact --set command.
4. Log of designs tried (one line each: idea -> key numbers -> why rejected).
5. Remaining mismatches and which assumptions are least supported.
