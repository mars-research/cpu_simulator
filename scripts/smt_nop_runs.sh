#!/bin/bash
# SMT A/B (cpu64 = sibling of cpu0 offline) and NOP-pad runs; all t0 prefetch-only 1x1. Logs: $LOGS (default data/xmax_logs)
set -u; cd "$(dirname "$(readlink -f "$0")")"
HINT='cycles,instructions,sw_prefetch_access.t0,l2_rqsts.hwpf_miss,l2_rqsts.swpf_hit,l1d_pend_miss.fb_full_periods'
X='cycles,instructions,topdown.slots_p,int_misc.uop_dropping,uops_issued.any,cpu_clk_unhalted.one_thread_active'
r(){ BW_PFONLY=1 PAD=$2 CORE="$3" ./run_roi.sh t0 1 $1 >/dev/null; echo "done $1"; }
trap 'echo 1 | sudo -n tee /sys/devices/system/cpu/cpu64/online >/dev/null' EXIT
# 1. SMT on (baseline for new counters)
r smton_x_p0 0 "$X"
# 2. NOP pad 16, SMT on
for k in occ hint; do c=$([ $k = occ ] && echo "${CORE_OCC:-cycles,ref-cycles,instructions,offcore_requests_outstanding.data_rd,offcore_requests.data_rd,xq.full_cycles,l1d_pend_miss.fb_full}" || echo "$HINT")
  BW_BIN=${NOP_BIN:-$PWD/../build/bw_roi_nop} BW_PFONLY=1 PAD=16 CORE="$c" ./run_roi.sh t0 1 nop_${k}_t0_p16_1x1 >/dev/null; echo "done nop $k"; done
BW_BIN=${NOP_BIN:-$PWD/../build/bw_roi_nop} ./pebs.sh t0 16 pebs_nop_t0_p16 | tail -1
# 3. SMT off
echo 0 | sudo -n tee /sys/devices/system/cpu/cpu64/online >/dev/null; echo "cpu64 online=$(cat /sys/devices/system/cpu/cpu64/online)"
for p in 0 16; do
  r smtoff_occ_t0_p${p}_1x1 $p "cycles,ref-cycles,instructions,offcore_requests_outstanding.data_rd,offcore_requests.data_rd,xq.full_cycles,l1d_pend_miss.fb_full"
  r smtoff_hint_t0_p${p}_1x1 $p "$HINT"
  r smtoff_x_t0_p${p}_1x1 $p "$X"
  ./pebs.sh t0 $p pebs_smtoff_t0_p$p | tail -1
done
