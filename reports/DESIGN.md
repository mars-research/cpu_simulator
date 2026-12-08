# Xeon Max L1 fill-buffer model: design rounds, what fits, what controls what (2026-11-25..12-01)

**Status (re-checked 2026-12-02 on the current tree).** Best design: `t1a` (§6.5), patch
`data/designs/fbid_t1.diff`, merged 2026-12-07 as preset `XMAX_t1a` (re-scored: CORE 0.68, PEBS 0.56, 47/69 laws).
**Default since 2026-12-07: `BPRQ`** (`memsys.BPRQ`, preset `XMAX_hbm`): t1a's FB bidding; a 24-entry PRQ for homeless
misses, freed when the request gets its XQ entry; an XQ of 48 shared by reads and L2 eviction messages (held 120 c each,
own victim queue), which leaves ~36 for reads; a homeless t1 is dropped when it reaches the L2 with PRQ and XQ full; no
L2 miss queue. Seeds 1 / 2: CORE 0.61 / 0.65, PEBS 0.75 / 0.56, 50 / 52 laws. Other presets: `XMAX_t1a`, `XMAX_t1p`
(t1a + PRQ 28 freed at L2 data, XQ 48 without evictions: CORE 0.88, fails xq_full and t1 drops), `XMAX_claim7`. The old default stays as preset `XMAX_claim7` (CORE 2.28,
6/39 scoreable laws). Re-scored today with `scripts/run_base.sh` + `test/score.py`: `t1a` CORE 0.68 / 0.69, PEBS
0.56 / 0.58, 47 / 49 laws (seeds 1 / 2), and the "current tree" row CORE 2.15: identical to the table. Rounds are
kept in order; where a later round changed a conclusion, the earlier section says so. Open problems: §6.5 "Still
wrong after t1a" (supersedes §4, annotated below), revised by §6.7: the t1 PEBS weight is not the uop's completion;
timed LBR (retire gaps) is the t1 target, and `t1a` matches it at t1 pads 32–48 but not at 0–16. Next measurements:
§6.6.

Prefetch-only loop (1 thread, HBM, HW prefetchers off), pads 0..120 (`add` and `nop`), prefetcht0 / prefetcht1,
SMT on (sibling polling, the default truth) and off. Scorer: 69 "trend laws" with tolerances from run-to-run noise
(`test/score.py`); CORE = mean over 14 law families (lower is better; ground truth vs itself 0.02),
PEBS = latency-distribution laws. Seed noise: CORE ±0.08, PEBS ±0.3. All scores below were re-run independently.
The PEBS laws need the per-request latency lists that the design patches add to `src/memsys.py`; on an unpatched
tree `test/score.py` skips them (30 of the 69 laws), so the first row's PEBS and law count need that instrumentation.

| model | CORE | PEBS | laws passed |
|---|---|---|---|
| tree's memsys with `prqMode=replay nPRQ=16 replayDelay=2` (default is `claim7`), `-smt` | 2.15 | 0.84 | 13/69 |
| design S: FB-ID binding | 1.60 | 0.77 | 29/69 |
| r3a hcap: homeless threshold | 1.26 | 0.74 | 35/69 |
| r3b K16: S + new-miss window + idle steal | 1.07 | 0.73 | 41/69 |
| final `fbid` (seeds 1 / 2) | 0.88 / 0.89 | 0.55 / 0.79 | 47 / 48 |
| `fbid` + push watermark (§6.3; seeds 1 / 2) | 0.70 / 0.78 | 0.53 / 0.56 | 46 / 49 |
| **`t1a`: + bounded L2 queue, t1 rules** (§6.5; seeds 1 / 2) | **0.68 / 0.69** | **0.56 / 0.58** | **47 / 49** |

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

## 2. Final model (`prqMode=fbid`, diff `data/designs/fbid_final.diff`, memsys.py only; apply with `git apply --directory=src` at the repo root)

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

For the §2 design. Rounds 5-6 changed the t0 mid-pad and t1 rows: current numbers in the §6.3 / §6.5 tables.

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

## 4. What is missing or wrong in the simulator (after round 4; status after round 6 in brackets)

1. **p and fb_full too high at pads 32–80** (pad 64: p .59 vs .37). The threshold window keeps favouring new
   misses (and so keeps homeless requests waiting) after the backlog is gone. K16 tracked this range better, so the threshold rule is too rigid; the real
   rule probably depends on occupancy more smoothly. [Mostly fixed by the push watermark, §6.3: pad 64 p .42 / .37.
   Still wrong at pads 72–88: p .36–.38 vs .26–.31.]
2. **FB grant order.** In every design, homeless grants are far from program order (13–28 % go to the oldest), so the
   ROB head waits 100–400 cycles and retirement and t0 arrival come in bursts. This makes the fb_full off-windows too
   long (8–50 vs ~4 cycles) and periods too few. Core-side fixes were ruled out: SMT allocation alternation breaks the
   core-only calibration (7.5 % → 80.6 %); retire alternation doesn't help. Strict oldest-first is ruled out by the
   PEBS shape. The real rule is "mostly in order but not FIFO", and it isn't found yet. [Open. §6.1: ordering alone
   cannot fix it, because per-FB disorder stands in for missing back-pressure; fb_full periods still too few.]
3. **t1 at pad 0:** too homeless (p .89 vs .71), XQ saturated; t1 drops (8 %) are not modelled in a way that fits.
   [Improved by `t1a`, §6.5: p .81, drops .90 vs .92 offcore requests per prefetch, in a steady state. Open: the t1
   PEBS shape and pad 24.]
4. **Pads ≥ 112:** 7–10 % too slow in every design. This is a core / front-end issue: rename-exec 0.25 cycles per add
   vs 0.21 measured, from the core-only check. [Open.]
5. **SMT off:** PEBS p99 too long (981 vs 744); swpf_hit too low (.37 vs .47); pad-16 p .76 vs .82. [Open; the SMT-off
   PEBS truth has only ~1.3–2k samples per point (§6.6 item 6), so its p99 is itself uncertain.]
6. **Unmeasured inputs the model depends on:** the memory-latency spread (the biggest single sensitivity); the
   meaning of `L1_HOMELESS_THRESHOLD`; whether homeless t1s count toward the same threshold. [Open: §6.6 items 2, 4, 5.]
7. **Core-only (L1-resident) error 7.5 %:** separate front-end issue, untouched. [Open; still 7.5 % on 2026-12-02.]

## 5. (Next measurements after round 4: superseded by §6.6 and removed.)

## 6. Round 5 (2026-11-30): queue policy and the push watermark

Simulation only (no new measurements). Diff `data/designs/fbid_press.diff` (against the tree's memsys.py; contains all of
`fbid_final.diff`). Best setting: the §2 parameters with **`fbidPress=4 fbidIdle=4`**.

### 6.1 Queue policy: per-FB queues vs one global queue

Options added: `fbidQueue=perfb|global`, `fbidFallback=random|least|oldest` (which busy FB a homeless request is tagged
with once every busy FB is tagged), and the summary stats `grant_oldest` / `grant_rank_mean` (share of homeless grants
that go to the oldest waiting homeless request; mean number of older waiting requests at a grant).

| variant (§2 parameters otherwise) | laws | CORE | PEBS | t0 p0 c/line (11.24) | fb_full periods p0 (.181) | grants to the oldest, on / off |
|---|---|---|---|---|---|---|
| per-FB, random fallback (§2) | 47 | 0.88 | 0.55 | 11.67 | .123 | 22 % / 12 % |
| per-FB, least-loaded fallback | 46 | 0.94 | 0.54 | | .085 | 17 % / 10 % |
| per-FB, oldest-FB fallback | 47 | 0.90 | 1.02 | | .158 | 31 % / 34 % |
| global, oldest first, `fbidSig=reserved` | 22 | 1.81 | 0.84 | 9.43 | 0 (fb_full 1.00) | 100 % |
| global, oldest first, `fbidSig=allTaken` | 24 | 1.70 | 0.84 | 9.43 | .145 | 100 % |

- The fallback rule barely moves CORE (within seed noise) but moves the PEBS tail and the periods.
- **The throughput fit depends on out-of-order grants.** Oldest-first grants make the model too fast (t0 p0 9.43,
  XQ full 100 %; t1 pads 0–16 ~6 cycles/line, faster than the XQ drains, so the queue in front of the XQ grows without
  bound and the run has no steady state). Granting the oldest request (data closest) shortens homeless FB holds (t0 p16:
  203 vs 229 cycles), which raises FB throughput. So §4.2's "grant order" problem cannot be fixed by ordering alone: the
  model has no back-pressure on homeless requests (no PRQ / L2-queue limit), and per-FB disorder currently stands in
  for it.
- **`fbidSig=reserved` only works with per-FB tags**: with a global queue every waiting request claims every free FB and
  fb_full is 1.00 (the old `replay` failure). fb_full turns off only when an FB frees with nobody tagged to it, for up to
  `fbidIdle` cycles; directs that take a tagged FB in its D window are invisible to fb_full (model periods .123 vs a
  direct share of .16; measured .181 vs .172, i.e. every direct follows an OFF window).
- `fbidBind=False` in `fbid_final.diff` is not a global queue: it tags every request with FB 0.

### 6.2 Why p and fb_full were too high at pads 32–88

- If every t0 were direct, the loop would need (W + 22) / c FBs: 16.7, 15.8, 14.7, 14.0, 12.4 at pads 48, 64, 80, 96, 120.
  Measured p falls smoothly (.48, .37, .26, .155, .03); §2 stays high (.64, .59, .46) then drops off a cliff (.06 at 96).
- In §2 at pad 64 a homeless t0 takes an FB 48 cycles after dispatch and holds it 314 cycles (direct: 362), so going
  homeless frees almost no FB capacity and the FBs stay saturated. Only ~8.7 FBs are homeless-held there, below K, so
  the D window never applies. No setting of K, D, `fbidIdle`, `fbidSig` or `memLatSd` fixes pads 48–80 without breaking
  the pad 0–16 floor.
- The hardware at pad 64 is 46 % slower than its own core (L1-resident loop extrapolated ~15.4 vs 22.55 cycles/line),
  yet fb_full is only .46: FBs sit free while homeless requests wait. That fits homeless t0s that do not take a free FB
  at once at light load.
- A push-only rule (a homeless t0 gets its FB only when its data is in L2) fits pads 48–80 (p64 .38 / .37) but puts a
  floor of ~.48 on p at pads 0–16 and deadlocks pad 0. PEBS at pad 16 (median 66 << W) also shows early grants at low
  pads. So two regimes are needed.

### 6.3 The rule (`fbidPress`)

While fewer than `fbidPress` homeless requests are waiting, a freed FB whose tagged head is a **t0** is handed over only
once that request's data is in L2; until then a new miss may take it (direct), and fb_full does not count it as
reserved. At or above the watermark the §2 rule applies (K = 10, D = 8). t1 keeps the §2 rule (push for t1 made t1 pads
16–40 up to 20 % too slow: its uop waits ~W at the ROB head). Hardware reading: at light load the L2 pushes the line into
a free FB (the Qualcomm "reserved FB, L2 pushes" option); under a deep backlog the waiting requests take freed FBs
early. The watermark is an assumption (no source), like K; 3–5 score about the same, 4 is best. `fbidIdle` 8 → 4 then
gives the measured ~4-cycle fb_full OFF window (4.2) and the best CORE.

| setting (§2 + …) | laws | CORE | PEBS | note |
|---|---|---|---|---|
| `fbidPress=4` (t0 and t1) | 44 | 0.88 | 0.61 | p, fb fixed for t0; t1 pads 16–40 too slow |
| `fbidPress=4`, t0 only | 45 / 48 | 0.82 / 0.83 | 0.61 / 0.65 | seeds 1 / 2 |
| **+ `fbidIdle=4`** | **46 / 49** | **0.70 / 0.78** | **0.53 / 0.56** | seeds 1 / 2 |
| + `fbidIdle=6` | 50 | 0.82 | 0.76 | |
| + `fbidIdle=12` | 41 | 0.94 | 0.71 | |
| `fbidIdle=4`, `fbidPress=3` / `5` | 49 / 49 | 0.72 / 0.70 | 0.55 / 0.54 | |
| `fbidIdle=4`, `fbidWindow=12` | 49 | 0.89 | 0.58 | |
| `fbidPress=4`, K = 8 / 12 | 40 / 45 | 0.83 / 0.87 | 0.51 / 0.71 | `fbidIdle=8` |

Family scores, §2 → §6 (seed 1): throughput 0.93 → 0.63, p 1.58 → 1.24, fb_full 1.61 → 1.08, fb periods 1.19 → 1.05,
SMT ratio 0.69 → 0.32, t1 drops 1.43 → 0.14; worse: xq_full 0.52 → 0.96, swpf_hit 0.53 → 0.64, U 0.51 → 0.69.

**Close now:** t0 SMT-on throughput within 4.5 % at every pad 0–96 (pad 0 exact); t0 p within ~0.05 at pads 0–64
(pad 64 .42 / .37); fb_full OFF window 4.2 / 4.

**Still wrong:**
1. **t1 pads 0–24 too homeless** (p .94 / .71 at pad 0, .78 / .61 at 16), XQ saturated at pads 16–24 (.98 / .63) — the
   shorter idle timeout sends idle FBs to waiting t1s sooner. Next: a separate idle timeout or watermark for t1.
2. t0 pads 72–88: p .36–.38 vs .26–.31, fb_full ~.51 vs .30.
3. Pad 96: p .06 vs .15 — the core is too slow per add (§4.4), so FBs never saturate there. Fixing the core will make the
   mid pads faster too, so the FB rule must be re-checked after that.
4. SMT-off fb_full periods (.068 vs .154) and the pad-0 PEBS p99 (~25 % too long), as before.

### 6.4 Queue length and the load-buffer reading of the steal (2026-12-01)

Question: is each per-FB queue a fixed-length hardware queue whose limit shapes PEBS? Tested in a scratch copy
(not kept as an option): the queue is just load-buffer entries carrying an FB-ID; tag = least-filled busy FB, granted
longest ago; no steal, no random fallback, no push; cap L per FB, a miss finding every queue full stalls at the load
port with one wake-up; fb_full = "a load is waiting and all 16 FBs are allocated".

| variant | t0 cycles error, pads 0 / 16 / 48 / 64 | t0 p, pad 64 (.37) | t0 fb_full p0 (.93) | t1 p16 cycles | t0 p0 PEBS p99 (505) |
|---|---|---|---|---|---|
| §6.3 best | 0 / −2 / −3 / −3 % | .42 | .96 | −5 % | 625 |
| no cap, no steal | +17 / +14 / +7 / +5 % | .34 | .57 | +57 % | 806 |
| L = 1 / 2 (3, 4 = no cap) | +31 / +14 % at p0; else as no cap | .34 | .58–.62 | +57 % | 806–813 |
| no cap + steal after 4 idle cycles | +6 / −2 / −5 / −6 % | .62 | .75 | −5 % | 685 |

- **The queue length never binds** except at pad 0 with L ≤ 2 (queues are 1–2 deep elsewhere), and it doesn't shorten
  the PEBS tail. Negative result.
- **The steal is needed:** without it an FB that frees with nobody tagged sits idle while other loads wait (7–17 % slow,
  t1 +57 %). In load-buffer terms it is cheap: when FB j frees, the wake-up matches waiting entries with ID j; if none
  matches within `fbidIdle` cycles, it matches any waiting entry and picks the oldest (a wildcard term on the same
  match-and-age-pick logic, plus a small timer per FB). No separate queues and no re-tagging.
- **The push rule, not the queue structure, fixes the mid pads** (steal without push: pad-64 p .62).
- **fb_full must count an FB held open in the new-miss window as taken** (.93–.96 at pad 0); the "waiting and 16
  allocated" definition gives .75–.78. Either those short windows don't exist on the chip or the counter ignores them.

### 6.5 Round 6: prefetcht1 (2026-12-01), design `t1a`

Diff `data/designs/fbid_t1.diff` (against the tree's memsys.py; contains all of `fbid_press.diff`). All new options default
off, so `fbid_press` runs unchanged. Best setting (`t1a`) = the §6.3 parameters with
**`t2OverflowHold=30 xqWaitMax=32 fbidT1Win=16 dropT2Direct=false dropFree=false`**.

**Root cause of the §6.3 t1 errors:** the model had an unbounded queue in front of the XQ. At t1 pads 0–16 the XQ is
saturated, t1 requests pile up there, and a direct t1 holds its FB the whole time (1,357 cycles at pad 0 vs W ≈ 334).
Directs clog the FBs, almost every t1 goes homeless (p .94 vs .71), and the run has no steady state; the t1-drop law
passed only because 8 % of requests were still queued at the end.

Little's law on the measured counters: the direct t1 rate is swpf / c = .268 / 8.77 = .031 per cycle at pad 0, so
filling 16 FBs needs a direct hold of ≈ 523 cycles = W + ~185 waiting for an XQ entry (XQ full .92). At pad 32
(.577 / 13.9) the hold is ≈ W, with no XQ wait. So a direct t1 does hold its FB until the L2 has its line, and the queue
in front of the XQ is bounded.

**The three t1a rules:**

| rule | option | hardware reading | backing |
|---|---|---|---|
| L2 miss queue of 32 entries in front of the 36-entry XQ; a homeless t1 arriving when it is full is dropped (no offcore request), but its uop still waits for an FB | `xqWaitMax=32 dropT2Direct=false dropFree=false` | bounded L2 request queue; t1 is a hint, so it may be dropped | size fitted to the 8 % drop rate; direct hold at pad 0 becomes 542 (Little: ~523) |
| homeless t1 holds its FB 30 cycles (was 60) | `t2OverflowHold=30` | FB used only to hand the request to L2 | fitted |
| a freed FB whose next tagged request is a t1 is held open 16 cycles for new misses, at any load | `fbidT1Win=16` | L1 favours new misses over waiting prefetch-to-L2 requests; same per-FB timer as D | fitted |

| model | laws | CORE | PEBS |
|---|---|---|---|
| §6.3 `fbid_press`, seeds 1 / 2 | 46 / 49 | 0.70 / 0.78 | 0.53 / 0.56 |
| **`t1a`, seeds 1 / 2** | **47 / 49** | **0.68 / 0.69** | **0.56 / 0.58** |

t1, model / measured (seed 1; `fbid_press` → `t1a`):

| pad | cycles per prefetch | p | fb_full | xq_full |
|---|---|---|---|---|
| 0 | 8.66 → 8.53 / 8.77 | .94 → .81 / .71 | .90 → .87 / .95 | 1.00 → .96 / .92 |
| 16 | 9.51 → 9.91 / 9.97 | .78 → .64 / .61 | .77 → .80 / .68 | .98 → .61 / .63 |
| 24 | 11.48 → **13.74** / 11.95 | .61 → .44 / .50 | .75 → .75 / .59 | .30 → .01 / .05 |
| 32 | 15.08 → 13.48 / 13.90 | .43 → .45 / .42 | .66 → .69 / .52 | 0 |
| 48 | 16.80 → 16.65 / 17.03 | .38 → .31 / .31 | .53 → .59 / .39 | 0 |
| 64 | 18.81 → 19.06 / 19.51 | .30 → .23 / .23 | .40 → .41 / .27 | 0 |

Families: xq_full 0.96 → 0.30, p 1.24 → 0.78, t1 drops now pass in a steady state (.90 offcore requests per prefetch
vs .92). Worse: t1 pad 24 is 15 % slow (fails L1b); t1 fb_full .12–.2 too high at pads 24–80 (L6 1.08 → 1.19, L7
0.87 → 1.19); the t1 pad-0 PEBS shape (below). t0 is unchanged.

**Ruled out on the way** (scratch options, kept in the diff, all default off):
- *H2, a homeless t1 never takes an FB* (`t1Homeless=l2q`: it completes when the L2 queue takes it): good at pad 0
  (−6 %, p .76) but 24–32 % too fast at pads 32–48 with the XQ full. So a homeless t1 does wait for an FB.
- *Drop any t1 when the L2 queue is full* (`dropT2Direct=true`): −72 % cycles at pad 0. *Free the uop of a dropped t1*
  (`dropFree=true`): 36–44 % dropped instead of 8 %, −40 %.
- *Direct t1 completes only once the L2 accepts it* (`t1DirectDone=accept`): barely moves anything.
- *Homeless t1 releases its FB when the L2 takes its request* (`t2OvfHoldTo=xq`): pad-0 PEBS worse (TV .36–.48).
- *Homeless t1 not tagged, takes any freed FB after `fbidT1Win`* (`t1Global=true`, `t1Pick=oldest|random|index`):
  oldest-first gives a narrow peak (TV .59) and 40 % drops at pad 0; `index` (lowest load-buffer slot) stays bimodal
  (TV ~.40); `random` with `fbidT1Win=4` (run `it2_r4`) gives the best t1 shapes but leaves FBs idle (below).

**t1 PEBS shape (the main open problem).** TV = total-variation distance, 25-cycle bins (lower is better). Pad 32 is
the run marked unreliable, but it is the only light-load t1 PEBS.

| design | CORE, seeds 1 / 2 | t1 p0 TV | t1 p32 TV | t1 p0 ≤ 8 cycles (.124) | note |
|---|---|---|---|---|---|
| `fbid_press` | 0.70 / 0.78 | .20 | .23 | .08–.11 | no steady state at pads 0–16, so not trustworthy |
| `t1a` | 0.68 / 0.69 | .35 | .17 | .18–.19 | bimodal: spike at 20–39, hump at 200–400 |
| `it2_r4` (t1a + `t1Global=true t1Pick=random fbidT1Win=4`) | 0.88 / 0.75 | .24 | .11 | .22 | t1 fb_full .55–.69 vs .95 at p0; t1 pad 16 14–25 % slow |

- The measured pad-0 homeless-t1 wait is almost exponential (p50 82 / p75 184 / p90 305 vs 83 / 166 / 276 for an
  exponential with mean 123): memoryless, as from a pick that ignores age. Waits tied to one FB's release (per-FB
  binding) give a bimodal shape; age-blind picking gives the right shape but FBs go idle. No tested design gets
  **FBs always full and an exponential wait** at once.
- **No variant reproduces the direct-t1 completion:** at pad 0 only 12.4 % of t1s complete in ≤ 8 cycles, but 26.8 %
  were direct (swpf_miss share), so about half the direct t1s take more than 8 cycles. At pad 32 it is the reverse
  (.672 ≤ 8 cycles vs .577 direct). The model completes every direct t1 at 5 cycles. So PEBS "completion" of a t1 is
  probably not "FB grant + 1"; it may track acceptance by some L1→L2 structure. Until that is known the pad-0 TV can't
  go much below ~.2 (the ≤ 8 bin alone contributes ~.07).

**Still wrong after t1a** (besides the t1 shape): t0 pads 72–88 p .36–.38 vs .26–.31; t1 pad 24 slow and t1 fb_full
high at pads 24–80; fb_full periods at pad 0 (.12 vs .18 SMT on, .07 vs .15 off; the off-window length is right, there
are too few); t0 pad-0 PEBS p99 25 % (on) / 34 % (off) too long; the core too slow per add at high pads (§4.4).
`t1a` still uses the random fallback tag of §6.1; the deterministic least-filled tag of §6.4 has not been scored with
the full law set.

### 6.6 What to measure next

In priority order. Each item names the model question it settles. Counters as in `scripts/` (`pebs.sh`,
`run_roi.sh`); record PEBS and the counters **in the same run** where possible.

1. ~~t1 PEBS at pads 0, 8, 16, 24 (and re-run 32)~~ **Done 2026-12-02 (§6.7), pads 0–48.** Was: with `l2_rqsts.swpf_miss`, `l2_rqsts.hwpf_miss`,
   `l2_rqsts.swpf_hit`, offcore requests, fb_full and xq_full alongside. Settles: what a t1 uop waits for when it
   completes (the ≤ 8-cycle vs direct-share mismatch at pad 0 and its reversal at pad 32), whether the homeless-t1 wait
   stays exponential as the XQ unsaturates, and the t1 pad-24 kink. This is the most useful single measurement now.
2. **Memory-latency distribution:** PEBS load latency on demand loads to HBM at low load (e.g. one pointer chase, or
   the t0 loop at a large pad where p ≈ 0). Settles the gamma spread (min 270, sd 50), still the largest unmeasured
   sensitivity, and the t0 PEBS p99 tail (is it latency spread or grant order?).
3. **L2 queue / t1 drop vs load:** t1 offcore requests per prefetch at pads 0, 4, 8, 12, 16 (and with the in-flight
   window reduced, e.g. SMT off vs on). Settles the L2 miss queue size (fitted 32) and whether drops start when the XQ
   fills or when a separate queue fills.
4. **The homeless threshold and watermark:** at a fixed pad, vary the number of prefetches in flight (nop count or
   SMT on / off) and record p, fb_full and fb_full periods. Settles whether the ~17 % direct floor is a fixed FB count
   (K) and where the light-load push regime (`fbidPress`) starts.
5. **Mixed t0 / t1 loop** (needs a new loop variant: alternate t0 and t1 lines) at pads 0 and 32 with the same counters. Settles whether homeless
   t1s count toward the same threshold as t0 and whether t1s share the per-FB wake-up with t0s.
6. ~~PEBS sample counts~~ **Resolved 2026-12-02.** The later batch (`pebs_smton_*`, `pebs_smtoff_*`, `pebs_nop_*`)
   was taken at the script's period 10007 (~1.7k samples per run); the first batch (`pebs_t0_*`, `pebs_t1_*`, ~150–
   230k) matches period 101. Re-measured t0 pad 0: 1,710 samples at 10007 and 163k at 101 (4 % slower), with the same
   distribution as both batches (p50 218 / 219 / 229, p99 505 / 513 / 517 for first batch / later batch / today).
   So the later batch is unbiased but thin: about 17 samples above p99, so treat its p99 (the SMT-off and nop PEBS
   laws) as uncertain by roughly ±5 %. `scripts/pebs.sh` now defaults to period 101; re-running the SMT-off and nop PEBS points at 101
   would firm up those laws.
7. **Timed LBR at more points** (§6.7; `scripts/lbr.sh`, minutes per point): t1 pads 8 and 24, t0 at pads 0, 24, 32
   and SMT-off t0 pads 16 / 48 done (§6.8–6.9); still t0 at pads 64, 96 and nop pad. Then add retire-gap laws to `test/score.py`. They need no PEBS semantics.
8. **What a t1 waits for before it retires:** LBR at t1 pads 0–16 with SMT off (full ROB, less FB pressure per line)
   and in the mixed t0 / t1 loop (item 5). Does the retire tail follow the FB holders' data return (cutoff ≈ W) or
   the L2 queue?

### 6.7 Round 7 (2026-12-02): t1 PEBS sweep, the core side, and timed LBR

Measured §6.6 item 1 (t1 PEBS at pads 0–48, counters alongside: `scripts/t1_pebs_runs.sh`, truth `pfo_t1_pebs`),
then followed what it showed. No design change is merged; `t1a` stays best. The main result is a new reference:
**timed LBR** (cycles between retired loop branches, `scripts/lbr.sh`, logs `lbr_*.gaps`; model: `retire_gaps` in
uiCA's `-memJson`, added this round). It is a better reference than PEBS for t1, whose PEBS weight turns out
not to be the latency that holds up retirement.

**Measured, prefetch-only t1, per prefetch** (pads 0, 16, 24, 32, 48 repeat the Nov 23 sweep within 2 %):

| pad | cycles | offcore | xq_full | fb_full | p (hwpf) | swpf | swpf_hit | PEBS ≤ 8 | p50 | p90 | p99 | mean |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 | 8.96 | .920 | .93 | .95 | .651 | .269 | .001 | .118 | 88 | 322 | 492 | 130 |
| 8 | 9.62 | .984 | .91 | .85 | .679 | .305 | 0 | .269 | 39 | 145 | 277 | 59 |
| 16 | 10.08 | .999 | .70 | .68 | .618 | .381 | 0 | .460 | 16 | 94 | 188 | 35 |
| 24 | 11.87 | 1.000 | .08 | .59 | .508 | .492 | 0 | .572 | 5 | 77 | 162 | 26 |
| 32 | 13.83 | 1.000 | 0 | .53 | .432 | .568 | 0 | .666 | 5 | 64 | 142 | 21 |
| 40 | 15.62 | 1.000 | 0 | .46 | .366 | .634 | 0 | .744 | 5 | 46 | 113 | 16 |
| 48 | 17.15 | 1.000 | 0 | .40 | .312 | .688 | 0 | .821 | 5 | 31 | 91 | 11 |

- **t1 drops end by pad 8–16, not with xq_full:** 8 % dropped at pad 0, 1.6 % at pad 8 with the XQ still full 91 %
  of cycles. swpf + hwpf = offcore at every pad: each surviving t1 makes exactly one L2 request.
- **A t1 never replays to L2** (swpf_hit = 0 at every pad; for t0 it is the late-replay share).
- **PEBS ≤ 8 is exactly "served at the first dispatch":** every such sample is 5 cycles; the next weight seen is 13.
  For t0 it equals the direct share (1 − p) at all five PEBS points (|Δ| ≤ .016). **For t1 it does not, either way:**
  .118 vs .269 swpf at pad 0, .269 vs .305 at pad 8, then above it: .460 vs .381 (16) … .821 vs .688 (48).
- A waiting t1 is dispatched once (load-port uops per t1 1.006–1.012, `t1disp_*`): no replay traffic.

**The light-load slowdown is not in the t1 PEBS latency.** The t1 loop over L1-resident lines (`t1hot_*`) runs at the
hot-t0 speed (2.26 / 5.19 / 8.71 / 12.07 cycles at pads 0 / 16 / 32 / 48). Over 1 GiB it is ~5 cycles per line
slower at pads 16–48 (10.10 / 13.87 / 17.23), with the backend idle 40–50 % of cycles (`t1stall_*`). Yet at pad 48
the PEBS mean is 11 cycles and 82 % are 5: even with no overlap, the PEBS tail beyond a ~55-cycle ROB window gives
1.0 cycle per line, not 5.2. Ruled out:
- **TLB:** 0.57 STLB hits per t1 (no walks) over 1 GiB, but 4 KiB pages over an LLC-resident 4 MiB (0.63 STLB hits)
  or 16 MiB (0.46 page walks) run at hot speed: 12.11 / 12.35 vs 12.07 (scratch binary `-DSMALL_PAGES`,
  `BW_SMALLPAGES=1`; the default build is byte-identical; logs `smallpg_*`, `t1tlb_*`, `t0tlb_*`).
- **Footprint series at pad 48** (`t1fp_*`, BW_HOTLINES): 16 and 64 MiB (every t1 misses L2 and hits the LLC; all
  direct) run at 12.08–12.09; the slowdown starts at 128 MiB (14.87), when lines come from HBM and FB pressure starts.

**Timed LBR shows the missing stalls.** At pad 48 over HBM the median iteration is 11 cycles (the LLC footprint's
median too), but 11 % of iterations stall, smoothly distributed with a cutoff at ~260 cycles (≈ W minus the window).
These carry the whole slowdown. The LLC footprint has almost none (mean 11.99). So some t1s block retirement until
about their memory data returns, which the t1 PEBS weight does not show. LBR undercounts under heavy stalls: its mean
vs the counters is −19 % at t1 pad 0, −6 % at pad 16, ≤ 2 % at pads ≥ 32 and for t0 (16.85 / 20.89 vs
17.09 / 21.2). Use it for shape at low pads.

**Model vs LBR** (`t1a`, retire gaps over 4,000 rounds; "≥ 20" = share of iterations with a gap ≥ 20 cycles, and the
cycles per iteration in them):

| point | LBR p50 / p90 / p99 / p99.9 | `t1a` p50 / p90 / p99 / p99.9 | LBR ≥ 20 | `t1a` ≥ 20 |
|---|---|---|---|---|
| t0 pad 16 | 6 / 52 / 136 / 208 | 3 / 54 / 187 / 279 | .209, 12.6 | .195, 14.2 |
| t0 pad 48 | 11 / 52 / 131 / 194 | 7 / 57 / 156 / 210 | .207, 12.2 | .219, 14.2 |
| t1 pad 0 | 1 / 5 / 128 / 227 | 1 / 34 / 75 / 117 | .076, 5.7 | .131, 7.1 |
| t1 pad 16 | 5 / 7 / 117 / 204 | 3 / 29 / 57 / 140 | .075, 5.0 | .225, 7.1 |
| t1 pad 32 | 8 / 19 / 129 / 217 | 6 / 25 / 200 / 244 | .099, 6.6 | .123, 8.4 |
| t1 pad 48 | 11 / 24 / 131 / 205 | 13 / 23 / 159 / 203 | .114, 7.2 | .116, 7.9 |

- At t1 pads 32–48, `t1a` matches LBR. Its homeless-t1 waits, 2–3× longer than PEBS (mean 28 vs 11 at pad 48), are
  what retirement shows. The variants that fit the t1 PEBS shape fit LBR worse and lose the cycles. A direct t1 that
  holds its FB 250 cycles instead of until its data reaches L2 (`t2DirectHold=250`) gives PEBS ≤ 8 .81 vs .82 and
  p99 103 vs 91 at pad 48, but runs at 15.4 vs 17.15 cycles with half the LBR stalls. The global random pick
  (`t1Global=true t1Pick=random fbidT1Win=4`) has PEBS p90 81 vs 31 and is still short of LBR at pad 16.
- **Open (new main problem): t1 at pads 0–16.** Measured retirement flows (p90 5–7) with rare stalls up to ~W;
  `t1a` has frequent short stalls (p90 29–34) and too short a tail. t0's shape is right, but its tail is
  15–35 % too long.
- **So for t1, PEBS is not the uop's completion.** PEBS ≤ 8 (served at once) and the label (swpf / hwpf) disagree
  in both directions, and retirement waits longer than the PEBS weight. A likely reading: PEBS stops at the
  hand-off of the request to L2, while the uop retires only once it has an FB. The t1 PEBS laws (L15 "on t1 p0")
  should then be read as "hand-off", not completion; the LBR shape is the better t1 target.
- Ruled out this round (patch `data/designs/t1_checklag.diff`, on top of `fbid_t1.diff`): **`t1CheckLag`**, i.e. a t1
  labelled direct / homeless from the FB state δ cycles before its dispatch (δ = 2–12). It moves PEBS ≤ 8 the right
  way at light load but does not shorten the waits, and at δ ≥ 8 it breaks pad 0 (10.9–12.4 vs 8.96 cycles).

### 6.8 ROB-window test (2026-12-02): does a not-done t1 block retirement?

Figures: `reports/t1_pebs.png`, `reports/t1_lbr.png`, `reports/t1_window.png` (`scripts/plot_t1.py`). Runs:
`scripts/t1_smtoff_runs.sh` (sibling cpu64 offline: ROB 512 instead of 256; PEBS, counters, L1-resident speed and LBR
at pads 0 / 16 / 32 / 48), plus SMT-on LBR at pads 8 and 24.

If the retire stalls are a t1 that is not done sitting at the ROB head, a larger window must shift the LBR gap tail
left by the window change, with the memory side unchanged: share(gap_off > g) ≈ share(gap_on > g + Δwin). Window
(cycles) ≈ ROB entries / uops per line (7 + pad) × L1-resident cycles per line.

- **Same pad, SMT on vs off, is not a clean test.** The full ROB speeds the core up (L1-resident 9.24 vs 12.07 cycles
  at pad 48) and loads memory harder (pad 32: xq_full .85 vs 0; PEBS mean 32 vs 21).
- **Pairs matched on the counters** (cycles, fb_full, xq_full, p within a few %): SMT on pad 8 ~ SMT off pad 32,
  and SMT on pad 24 ~ SMT off pad 48.

| pair | Δwin (estimate) | best-fit tail shift | stall cycles per iteration (gaps ≥ 20), on → off |
|---|---|---|---|
| on pad 8 / off pad 32 | 23 | **23** | 5.6 → 4.3 |
| on pad 24 / off pad 48 | 29 | 11 | 6.1 → 4.7 |

- In both pairs the tail keeps its shape and moves left: the right direction. Pair 1 shifts by exactly the predicted
  amount; pair 2 by about a third of it. The window estimate is crude: it assumes the ROB is the only limit, and
  SMT off at 55 uops per line may be limited by something else. **Supports head-of-ROB blocking; not conclusive.**
- **The PEBS weight is not matched within the pairs, and the LBR tails are.** With SMT off, the t1 PEBS mean halves
  (59 → 32, pair 1) while the LBR tail moves only by about the window change. This again separates the t1 PEBS weight
  from the latency that blocks retirement.
- From the SMT-on LBR, the blocking t1's completion is ≈ gap + window: the tail ends near 245 + 55 ≈ 300 cycles at
  pad 48, below W (332). That fits waiting for an FB whose holder's data is returning (residual hold ≤ W); a t1 that
  waited for its own data would pile up near W.
- Next: measure the L1-resident speed at SMT-on pads 8 / 24 (interpolated here), and repeat pair 2 with nop pads (same
  uops per line, different core speed) to firm up the window estimate.

### 6.9 FB-full episodes vs long retire gaps (2026-12-02)

Figure: `reports/lbr_control.png` (HBM vs a 64 MiB LLC-footprint control, t1 and t0 at pads 16 / 48, SMT on). Runs:
`scripts/fbper_runs.sh` (counters `fbp_*`: FB-full cycles and episodes = `l1d_pend_miss.fb_full(_periods)`, prefetches,
`l2_rqsts.swpf_miss`; plus timed LBR where missing, SMT on and off); LLC controls `lbr_{t1,t0}_p{16,48}_llc`.

- **The bulk runs at LLC speed; the HBM slowdown is all in long gaps.** HBM and LLC control have the same median and
  bulk shape at every point. Gaps ≥ 30 add 4.4 / 5.6 cycles per iteration (t1 pads 16 / 48) and 10.5 / 9.4 (t0),
  about the whole mean difference; the LLC control has 0.1 % such gaps at pad 48 and 1.4 % (t1) / 4.2 % (t0) at pad 16.
  t0 has the same tail slope and cutoff (~250 cycles) as t1, with about twice the long-gap share.
- **One long stall per FB-full episode, not per homeless prefetch.** Homeless share (1 − swpf) is 31–74 % at light
  load; long gaps are 6–21 %. Episodes per prefetch track the long-gap share (r = gaps ≥ 20 / episodes):

| SMT on | homeless | episodes / pf | mean episode (c) | gaps ≥ 20 | gaps ≥ 30 | r | homeless / episode |
|---|---|---|---|---|---|---|---|
| t1 p0 | .73 | .043 | 200 | .076 | .065 | 1.78 | 17 |
| t1 p8 | .70 | .069 | 119 | .076 | .065 | 1.11 | 10 |
| t1 p16 | .62 | .087 | 79 | .075 | .061 | .85 | 7.1 |
| t1 p24 | .51 | .111 | 63 | .088 | .071 | .80 | 4.6 |
| t1 p32 | .43 | .121 | 60 | .099 | .079 | .82 | 3.6 |
| t1 p48 | .31 | .124 | 55 | .114 | .088 | .92 | 2.5 |
| t0 p0 | .83 | .175 | 61 | .177 | .116 | 1.01 | 4.7 |
| t0 p16 | .74 | .210 | 74 | .209 | .165 | 1.00 | 3.5 |
| t0 p24 | .68 | .236 | 67 | .215 | .172 | .91 | 2.9 |
| t0 p32 | .61 | .248 | 63 | .210 | .168 | .85 | 2.5 |
| t0 p48 | .49 | .261 | 52 | .207 | .166 | .79 | 1.9 |

  At light load (mean episode ≤ ~80 cycles) r = 0.8–1.0 for both t0 and t1: the first homeless prefetch of an episode
  blocks the ROB head, the 2–7 behind it finish inside that stall. When episodes merge (t1 pads 0–8: FB full 85–95 %,
  episodes 120–200 cycles) one episode holds several stalls (r 1.1–1.8; SMT off t1 p0: 3.2).
- **SMT off (ROB 512).** Same pad is confounded again (more homeless, longer episodes). The matched pair on p24 / off
  p48 has nearly equal episodes (.111 / .117 per pf, 63 / 59 cycles) and fewer long gaps (≥ 20: .088 → .071, ≥ 30:
  .071 → .056; r .80 → .61): the larger window hides about a fifth of the episodes. Pair on p8 / off p32: episodes
  .069 / .083, gaps ≥ 20 .076 / .063. t0 with SMT off (p16, p48) is far heavier on the memory side (homeless .82 / .74,
  FB full .95 / .88) and has r .9–1.1.
- Limits: `fb_full_periods` cannot be filtered by episode length (cmask thresholds a per-cycle count, not a duration),
  so "episodes longer than the window" is not measurable directly; r depends on the gap threshold. PEBS with LBR attached
  (`-j any,u` on the load-latency event) works on this core, but the stack is taken when the sampled uop retires, so it
  ends before that uop's own stall (no relation between weight and the newest gap), and its gaps differ from plain LBR
  (median 20 vs 11; one trial, t1 pad 48) -- not a usable way to tie a t1's weight to its stall.
- Model consequence: the light-load cost is set by how often the FB fills (episodes per prefetch) and whether an
  episode outlasts the ROB window, not by the homeless count. Homeless prefetches within one episode should finish
  behind the first; `t1a` at pads 0–16 instead has many short stalls (§6.7). Candidate retire-gap laws for
  `test/score.py`: gaps ≥ 20 per iteration and r per point.

## Files

Paths from the repo root (layout: `usage.md`).
- Scorer: `test/score.py`; trend extraction from measured data: `scripts/analyze.py`; runs: `scripts/run_base.sh`.
  Usage: `bash scripts/run_base.sh $PWD X $F; .venv/bin/python test/score.py build/xmax/compare_X -v`,
  with `F="prqMode=fbid homelessMax=10 fbidWindow=8 fbidIdle=8 t2OverflowHold=60 fbidSig=reserved dropT2OnXQFull=false memLatDist=gamma memLat=338 memLatMin=270 memLatSd=50"`.
- Design patches (none merged into `src/memsys.py`; apply with `git apply --directory=src data/designs/<name>.diff`):
  - `fbid_final.diff`: final design of §2.
  - `fbid_press.diff` (round 5, §6; includes `fbid_final.diff`): run with the `F` above plus `fbidPress=4 fbidIdle=4`
    (replacing `fbidIdle=8`).
  - `fbid_t1.diff` (round 6, §6.5; includes `fbid_press.diff`): run `t1a` with `F` plus
    `fbidPress=4 fbidIdle=4 t2OverflowHold=30 xqWaitMax=32 fbidT1Win=16 dropT2Direct=false dropFree=false`
    (replacing `fbidIdle=8 t2OverflowHold=60`).
  - `t1_checklag.diff` (round 7, §6.7; includes `fbid_t1.diff`): the ruled-out `t1CheckLag` option (default 0).
  - `earlier/`: earlier designs and the agent briefs (README there; written for the old layout under
    `/opt/DRAMHiT/tools/uiCA`).
- Figures: `reports/` (`scripts/draw_model.py` makes `model_schematic.png`, `scripts/plot_pebs.py` makes
  `pebs_shape.png`, `scripts/an_sweep.py` makes `sweep_pad.png` + `data/sweep_pad.csv`).
- Measurement: `scripts/setup_hbm.sh`, `scripts/build_native.sh`, `scripts/run_roi.sh`, `scripts/pebs.sh`, `scripts/lbr.sh`
  (timed LBR), the run sets `scripts/sweep_pad.sh`, `sweep_pad_nop.sh`, `smt_nop_runs.sh`, `t1_pebs_runs.sh`,
  `t1_core_runs.sh`, `t1_smtoff_runs.sh`, `fbper_runs.sh`; plots `scripts/plot_t1.py` (`t1_*.png`, `lbr_control.png`); truth: `scripts/make_truth.py` ->
  `data/xmax_ground_truth.json`; model vs truth: `test/compare.py` (`--padins nop`, `--only smtoff`, `--nosmt`).
- uiCA changes for this study: `src/uiCA.py` `-smt` flag, a termination fix for long nop pads, and `retire_gaps`
  (per-round retire gaps, cf. timed LBR) in the `-memJson` output.
