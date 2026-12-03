#!/bin/bash
# usage: run_roi.sh <inst> <nthreads_on_node0> <tag>
# env: PAD, BW_MEM (per-thread footprint, default 1gb), BW_PFONLY, BW_HOTLINES, BW_CPUS (pin the n threads to these cpus via build/cpus_shim.so), CORE (event list), BW_BIN (default build/bw_roi; build/bw_roi_nop for nop pads),
#      LOGS (default data/xmax_logs, next to the committed runs; an existing tag is refused unless OVERWRITE=1),
#      FORCE=1 skips the machine-state check
# Two perf processes share one ROI (enable 1 s after start barrier, disable when the first worker leaves its loop):
#   core:   perf -C <worker cpus>, 3 fixed + 4 programmable events (no multiplexing)
#   uncore: perf -a, HBM CAS rd/wr on all 32 boxes + CHA clock
D=$(dirname $(readlink -f $0)); R=$(readlink -f $D/..); B=${BW_BIN:-$R/build/bw_roi}; L=${LOGS:-$R/data/xmax_logs}; mkdir -p $L; inst=$1; n=$2; tag=$3
M=$D/setup_hbm.sh
[ -n "${FORCE:-}" ] || $M check > /dev/null || { $M check; echo "machine not in measurement state: run $M (or FORCE=1)" >&2; exit 1; }
[ -e "$L/$tag.out" ] && [ -z "${OVERWRITE:-}" ] && { echo "$L/$tag.* exists (committed data?): pick another tag or OVERWRITE=1" >&2; exit 1; }
[ -x "$B" ] || $D/build_native.sh >&2 || exit 1
Q=$R/build/fifo/$tag; mkdir -p $(dirname $Q)                   # perf control fifos (temporary)
cpus=${BW_CPUS:-$(python3 -c "print(','.join(str(2*i) for i in range($n)))")}   # BW_CPUS=0,64: both SMT siblings of core 0
CORE=${CORE:-cycles,ref-cycles,instructions,offcore_requests_outstanding.data_rd,offcore_requests.data_rd,xq.full_cycles,l1d_pend_miss.fb_full}
HBM=$(for i in $(seq 0 31); do printf 'uncore_hbm_%d/event=0x05,umask=0xcf,name=hbm_rd/,uncore_hbm_%d/event=0x05,umask=0xf0,name=hbm_wr/,' $i $i; done)
UNC="${HBM}uncore_cha_0/event=0x01,name=clk_cha/"
PRE=; [ -n "${BW_CPUS:-}" ] && { [ -e $R/build/cpus_shim.so ] || $D/build_native.sh cpus_shim.so >&2 || exit 1; PRE="env BW_CPUS=$BW_CPUS LD_PRELOAD=$R/build/cpus_shim.so"; }
F=$L/$tag; rm -f $Q.{c1,a1,c2,a2}; mkfifo $Q.c1 $Q.a1 $Q.c2 $Q.a2
sudo -n perf stat -x, -D -1 --control fifo:$Q.c2,$Q.a2 -a --per-socket -e $UNC -o $F.unc.perf &
P2=$!; sleep 0.5
sudo -n env BW_PFONLY=${BW_PFONLY:-0} BW_HOTLINES=${BW_HOTLINES:-0} PERF_CTL=$Q.c1:$Q.c2 PERF_ACK=$Q.a1:$Q.a2 perf stat -x, -D -1 --control fifo:$Q.c1,$Q.a1 -C $cpus \
  -e $CORE -o $F.core.perf -- $PRE $B -m ${BW_MEM:-1gb} -pattern "n0a2t$n" -freq 2.7 -inst $inst -lookahead 64 -pad ${PAD:-0} -mode r > $F.out
sudo -n kill -INT $(pgrep -P $P2 perf || echo $P2) 2>/dev/null; wait $P2 2>/dev/null
rm -f $Q.{c1,a1,c2,a2}
grep -E 'ROI|Time Taken' $F.out
