#!/bin/bash
# Pad-0 grid for SESSION_2026-12-02 §6 (one table: t0 / t1 x 1 thread SMT on / 1 thread SMT off / 2 threads on the two
# siblings of core 0, 1 GB and 512 MB each). Adds the FB-episode / prefetch-count counter set (as fbper_runs.sh) where
# it was missing: smt2fbp_*, smt2hfbp_* and smtoff_fbp_t0_p0. The occupancy set (U, latency, XQ) is smt2_*, smt2h_*,
# t1occ_p0, smtoff_t1occ_p0, sw_pfo_t0_p0_1x1, smtoff_occ_t0_p0_1x1. cpu64 is put back online on exit.
# usage: scripts/pad0_grid_runs.sh
set -u; cd "$(dirname "$(readlink -f "$0")")"
ev(){ echo "cycles,ref-cycles,instructions,$1,l1d_pend_miss.fb_full,l1d_pend_miss.fb_full_periods,l2_rqsts.swpf_miss"; }
SW_t0=sw_prefetch_access.t0; SW_t1=sw_prefetch_access.t1_t2
for i in t0 t1; do sw=SW_$i
  BW_CPUS=0,64 BW_PFONLY=1 PAD=0 CORE=$(ev ${!sw}) ./run_roi.sh $i 2 smt2fbp_${i}_p0 > /dev/null || exit 1
  BW_MEM=512mb BW_CPUS=0,64 BW_PFONLY=1 PAD=0 CORE=$(ev ${!sw}) ./run_roi.sh $i 2 smt2hfbp_${i}_p0 > /dev/null || exit 1
  echo "done $i 2 threads"
done
trap 'echo 1 | sudo -n tee /sys/devices/system/cpu/cpu64/online > /dev/null' EXIT
echo 0 | sudo -n tee /sys/devices/system/cpu/cpu64/online > /dev/null
[ "$(cat /sys/devices/system/cpu/cpu64/online)" = 0 ] || { echo "could not offline cpu64" >&2; exit 1; }
[ -e ../data/xmax_logs/smtoff_fbp_t0_p0.out ] || BW_PFONLY=1 PAD=0 CORE=$(ev $SW_t0) ./run_roi.sh t0 1 smtoff_fbp_t0_p0 > /dev/null || exit 1
echo "done smtoff t0"
