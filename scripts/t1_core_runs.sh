#!/bin/bash
# Core side of the prefetch-only t1 loop (reports/DESIGN.md §6.7), 1x1, SMT on: what slows the light-load loop when
# PEBS says most t1 complete in 5 cycles. Per pad:
#   t1disp_p<N>   load-port uops (dispatches + replays) and uops issued per t1
#   t1stall_p<N>  stall cycles: total, no retirement, bound on loads, scoreboard
#   t1hot_p<N>    the same loop over 256 L1-resident lines (BW_HOTLINES=256): core-only time of the t1 loop
# usage: scripts/t1_core_runs.sh [pads...]   (default 0 16 32 48). Logs: $LOGS (default data/xmax_logs)
set -u; cd "$(dirname "$(readlink -f "$0")")"
DISP='cycles,ref-cycles,instructions,uops_dispatched.port_2_3_10,sw_prefetch_access.t1_t2,uops_issued.any,offcore_requests.data_rd'
STALL='cycles,ref-cycles,instructions,cycle_activity.stalls_total,uops_retired.stalls,exe_activity.bound_on_loads,resource_stalls.scoreboard'
HOT='cycles,ref-cycles,instructions,uops_issued.any,sw_prefetch_access.t1_t2,uops_dispatched.port_2_3_10,offcore_requests.data_rd'
for p in ${@:-0 16 32 48}; do
  BW_PFONLY=1 PAD=$p CORE=$DISP ./run_roi.sh t1 1 t1disp_p$p > /dev/null || exit 1
  BW_PFONLY=1 PAD=$p CORE=$STALL ./run_roi.sh t1 1 t1stall_p$p > /dev/null || exit 1
  BW_PFONLY=1 BW_HOTLINES=256 PAD=$p CORE=$HOT ./run_roi.sh t1 1 t1hot_p$p > /dev/null || exit 1
  echo "done pad $p"
done
