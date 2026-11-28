# Earlier fill-buffer designs (see ../../MODEL_DESIGN.md for scores)

Diffs are against memsys.py / uiCA.py of the tree at the time; they may not apply cleanly to the current tree.

| file | design |
|---|---|
| `design_brief.md`, `design_brief2.md` | the briefs given to the design agents (round 1-2: pad 0; round 3-4: trends) |
| `designA_memsys.py` | A: wake-all (P6 MOB block code). Re-dispatch storms; rejected |
| `memsys_designB.diff` | B: PRQ held to FB grant (Qualcomm claims 7/17) |
| `designC.diff` | C: random pick + ROB 256 |
| `designS.diff` | S: FB-ID binding (basis of the final fbid) |
| `hcap.diff` | r3a: homeless threshold (hard cap) |
| `r3b_memsys.diff`, `r3b_uiCA.diff` | r3b K16: S + new-miss window + idle steal |
| `r4a_{h,k}_{uiCA,memsys}.diff` | r4a: core-side pacing (SMT allocation / retire alternation); ruled out |
