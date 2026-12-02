#!/bin/bash
# t1 PEBS with counters alongside (reports/DESIGN.md §6.6 item 1), prefetch-only t1 loop, 1x1, SMT on.
# Per pad, four back-to-back runs (PEBS slows the loop ~4 %, so the counters are taken without it):
#   t1pebs_p<N>   PEBS latency samples, period 101 (pebs.sh)
#   t1occ_p<N>    main counters: cycles, offcore occupancy / requests, xq_full, fb_full
#   t1hint_p<N>   t1 count, l2_rqsts.hwpf_miss / swpf_miss, l1d.replacement
#   t1ref_p<N>    t1 count, l2_rqsts.swpf_hit, fb_full_periods, offcore requests
# usage: scripts/t1_pebs_runs.sh [pads...]   (default 0 8 16 24 32 40 48; bw_roi takes multiples of 8 only)
# Logs: $LOGS (default data/xmax_logs); an existing tag is refused unless OVERWRITE=1 (run_roi.sh / pebs.sh).
set -u; cd "$(dirname "$(readlink -f "$0")")"
OCC='cycles,ref-cycles,instructions,offcore_requests_outstanding.data_rd,offcore_requests.data_rd,xq.full_cycles,l1d_pend_miss.fb_full'
HINT='cycles,ref-cycles,instructions,sw_prefetch_access.t1_t2,l2_rqsts.hwpf_miss,l2_rqsts.swpf_miss,l1d.replacement'
REF='cycles,ref-cycles,instructions,sw_prefetch_access.t1_t2,l2_rqsts.swpf_hit,l1d_pend_miss.fb_full_periods,offcore_requests.data_rd'
for p in ${@:-0 8 16 24 32 40 48}; do
  ./pebs.sh t1 $p t1pebs_p$p | tail -1
  for k in occ hint ref; do
    c=$(case $k in occ) echo $OCC;; hint) echo $HINT;; ref) echo $REF;; esac)
    BW_PFONLY=1 PAD=$p CORE=$c ./run_roi.sh t1 1 t1${k}_p$p > /dev/null || exit 1
  done
  echo "done pad $p"
done
