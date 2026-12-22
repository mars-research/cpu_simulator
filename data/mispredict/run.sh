#!/bin/bash
# Misprediction cost on this machine (cpu0, fixed 2.7 GHz): cycles/iter and
# mispredicts/iter vs p for mispred.s and the branch-free control nobranch.s.
# Penalty = slope of cycles/iter vs mispredicts/iter (fit.py).  -> results.csv
set -e; cd "$(dirname "$0")"
N=${N:-16384}; REPS=${REPS:-4000}; CPU=${CPU:-0}
for k in mispred nobranch; do
  gcc -O2 -o $k bench.c -x assembler-with-cpp wrap.S -DKERNEL="\"$k.s\""
done
echo "kernel,p,iters,cycles,instructions,branches,mispredicts,taken,cyc_per_iter,misp_per_iter,ipc" > results.csv
for p in 0 0.01 0.02 0.05 0.1 0.2 0.3 0.4 0.5; do for k in mispred nobranch; do
  taskset -c $CPU ./$k $p $N $REPS 1 | awk -F, -v k=$k -v p=$p \
    '{printf "%s,%s,%s,%.4f,%.5f,%.3f\n", k, p, $0, $2/$1, $5/$1, $3/$2}' >> results.csv
done; done
column -s, -t results.csv
python3 fit.py results.csv
