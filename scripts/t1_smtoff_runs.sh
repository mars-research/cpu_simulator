#!/bin/bash
# ROB-window test for t1 (reports/DESIGN.md §6.8): the same t1 loop with the sibling hyperthread cpu64 offline (full
# 512-entry ROB instead of 256). If a t1 that is not done blocks the ROB head, the retire gaps (timed LBR) shrink by
# the window change while the memory side stays about the same. Per pad (SMT off):
#   smtoff_t1pebs_p<N> (.lat)   smtoff_t1occ_p<N>, smtoff_t1hint_p<N> (counters as t1_pebs_runs.sh)
#   smtoff_lbr_t1_p<N> (.gaps)  smtoff_t1hot_p<N> (L1-resident: core-only time)
# usage: scripts/t1_smtoff_runs.sh [pads...]   (default 0 16 32 48). cpu64 is put back online on exit.
set -u; cd "$(dirname "$(readlink -f "$0")")"
OCC='cycles,ref-cycles,instructions,offcore_requests_outstanding.data_rd,offcore_requests.data_rd,xq.full_cycles,l1d_pend_miss.fb_full'
HINT='cycles,ref-cycles,instructions,sw_prefetch_access.t1_t2,l2_rqsts.hwpf_miss,l2_rqsts.swpf_miss,l1d.replacement'
HOT='cycles,ref-cycles,instructions,uops_issued.any,sw_prefetch_access.t1_t2,uops_dispatched.port_2_3_10,offcore_requests.data_rd'
trap 'echo 1 | sudo -n tee /sys/devices/system/cpu/cpu64/online > /dev/null' EXIT
echo 0 | sudo -n tee /sys/devices/system/cpu/cpu64/online > /dev/null
[ "$(cat /sys/devices/system/cpu/cpu64/online)" = 0 ] || { echo "could not offline cpu64" >&2; exit 1; }
for p in ${@:-0 16 32 48}; do
  ./pebs.sh t1 $p smtoff_t1pebs_p$p | tail -1
  BW_PFONLY=1 PAD=$p CORE=$OCC ./run_roi.sh t1 1 smtoff_t1occ_p$p > /dev/null || exit 1
  BW_PFONLY=1 PAD=$p CORE=$HINT ./run_roi.sh t1 1 smtoff_t1hint_p$p > /dev/null || exit 1
  BW_PFONLY=1 BW_HOTLINES=256 PAD=$p CORE=$HOT ./run_roi.sh t1 1 smtoff_t1hot_p$p > /dev/null || exit 1
  ./lbr.sh t1 $p smtoff_lbr_t1_p$p | tail -1
  echo "done pad $p"
done
