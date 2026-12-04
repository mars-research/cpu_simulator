#!/bin/bash
# Pad sweep 0..80 step 8, t0 and t1, prefetch-only, core 0 (SESSION_2026-12-02 §7):
#   SMT on, 2 threads on cpu0 + cpu64 (512 MB each = 1 GB total)  -> sw8_<inst>_smt2_p<N>, sw8fb_<inst>_smt2_p<N>
#   SMT off (cpu64 offline), 1 thread, 1 GB                        -> sw8_<inst>_off_p<N>,  sw8fb_<inst>_off_p<N>
# sw8_ = occupancy set (run_roi.sh default: U, latency, XQ, FB full); sw8fb_ = FB-episode / prefetch-count set.
# Existing tags are skipped. cpu64 is put back online on exit.  usage: scripts/pad8_sweep_runs.sh
set -u; cd "$(dirname "$(readlink -f "$0")")"; L=../data/xmax_logs
ev(){ echo "cycles,ref-cycles,instructions,$1,l1d_pend_miss.fb_full,l1d_pend_miss.fb_full_periods,l2_rqsts.swpf_miss"; }
SW_t0=sw_prefetch_access.t0; SW_t1=sw_prefetch_access.t1_t2
PADS="0 8 16 24 32 40 48 56 64 72 80"
one(){ mode=$1; n=$2; shift 2
  for i in t0 t1; do sw=SW_$i; for p in $PADS; do
    t=sw8_${i}_${mode}_p$p; [ -e $L/$t.out ] || env "$@" BW_PFONLY=1 PAD=$p ./run_roi.sh $i $n $t > /dev/null || exit 1
    t=sw8fb_${i}_${mode}_p$p; [ -e $L/$t.out ] || env "$@" BW_PFONLY=1 PAD=$p CORE=$(ev ${!sw}) ./run_roi.sh $i $n $t > /dev/null || exit 1
    echo "done $mode $i pad $p"; done; done; }
one smt2 2 BW_CPUS=0,64 BW_MEM=512mb
trap 'echo 1 | sudo -n tee /sys/devices/system/cpu/cpu64/online > /dev/null' EXIT
echo 0 | sudo -n tee /sys/devices/system/cpu/cpu64/online > /dev/null
[ "$(cat /sys/devices/system/cpu/cpu64/online)" = 0 ] || { echo "could not offline cpu64" >&2; exit 1; }
one off 1 BW_MEM=1gb
