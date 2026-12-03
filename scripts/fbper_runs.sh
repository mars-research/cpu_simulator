#!/bin/bash
# FB-full episodes vs long retire gaps (reports/DESIGN.md §6.9): does one fill-buffer-full episode cause about one long
# retire stall? Per inst / pad: counters fbp_<inst>_p<N> (FB-full cycles and episodes, prefetches, swpf to L2) next to the
# timed LBR lbr_<inst>_p<N> (run only if missing). The same with the sibling cpu64 offline (ROB 512): smtoff_fbp_*,
# smtoff_lbr_* -- a larger window should hide more episodes. cpu64 is put back online on exit.
# usage: scripts/fbper_runs.sh
set -u; cd "$(dirname "$(readlink -f "$0")")"
ev(){ echo "cycles,ref-cycles,instructions,$1,l1d_pend_miss.fb_full,l1d_pend_miss.fb_full_periods,l2_rqsts.swpf_miss"; }
SW_t0=sw_prefetch_access.t0; SW_t1=sw_prefetch_access.t1_t2
run(){ pre=$1; inst=$2; shift 2; sw=SW_$inst
  for p in "$@"; do
    BW_PFONLY=1 PAD=$p CORE=$(ev ${!sw}) ./run_roi.sh $inst 1 ${pre}fbp_${inst}_p$p > /dev/null || exit 1
    [ -e ../data/xmax_logs/${pre}lbr_${inst}_p$p.gaps ] || ./lbr.sh $inst $p ${pre}lbr_${inst}_p$p | tail -1
    echo "done ${pre}$inst pad $p"
  done; }
run "" t1 0 8 16 24 32 48
run "" t0 0 16 24 32 48
trap 'echo 1 | sudo -n tee /sys/devices/system/cpu/cpu64/online > /dev/null' EXIT
echo 0 | sudo -n tee /sys/devices/system/cpu/cpu64/online > /dev/null
[ "$(cat /sys/devices/system/cpu/cpu64/online)" = 0 ] || { echo "could not offline cpu64" >&2; exit 1; }
run smtoff_ t1 0 16 32 48
run smtoff_ t0 16 48
