#!/bin/bash
# usage: cha_tor.sh <inst> <cpus> "<uncore events>"...  -- steady-state (not ROI) core occupancy + socket uncore events:
# per event group a fresh prefetch-only bw_roi (pad 0, MEM per thread, default 1gb) on <cpus> (e.g. 0 or 0,64), 2 s window
# after 3 s. Used for SESSION_2026-12-02 §6.1 (data/xmax_logs/cha_tor_p0.txt).
cd $(dirname $(readlink -f $0))/..; inst=$1; cpus=$2; shift 2; n=$(echo $cpus | tr , '\n' | wc -l)
for evs in "$@"; do
 BW_CPUS=$cpus BW_PFONLY=1 LD_PRELOAD=build/cpus_shim.so build/bw_roi -m ${MEM:-1gb} -pattern n0a2t$n -freq 2.7 -inst $inst -lookahead 64 -pad 0 -mode r > /dev/null &
 sleep 3
 sudo -n perf stat -x, -a --per-socket -e $evs,uncore_cha_0/event=0x01,name=clk/ -- \
   perf stat -x, -C $cpus -e cycles,offcore_requests_outstanding.data_rd,offcore_requests.data_rd -o /dev/stderr sleep 2 2>&1 | grep -E '^(S0|[0-9])' | awk -F, '{print ($1=="S0") ? $5" "$3 : $3" "$1}'
 wait
done
