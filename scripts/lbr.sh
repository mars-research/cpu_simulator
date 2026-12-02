#!/bin/bash
# usage: lbr.sh <inst> <pad> <tag> [hotlines]  -- timed LBR of the prefetch-only loop (BW_PFONLY=1), 1 core x 1 thread,
# same ROI as run_roi.sh. Writes $LOGS/<tag>.gaps: cycles between consecutive retired loop branches, one per line (the
# hottest backward branch only = the measured loop). Model counterpart: 'retire_gaps' in uiCA's -memJson output.
# hotlines: BW_HOTLINES (index only the first N lines; e.g. 1048576 = 64 MiB, LLC-resident). env: BW_BIN, LOGS,
# OVERWRITE, FORCE as in run_roi.sh. Sampling period 200003 cycles, 32 branches per sample: ~150-300k gaps per run.
D=$(dirname $(readlink -f $0)); R=$(readlink -f $D/..); B=${BW_BIN:-$R/build/bw_roi}; L=${LOGS:-$R/data/xmax_logs}; mkdir -p $L; inst=$1; pad=$2; tag=$3; hot=${4:-0}
M=$D/setup_hbm.sh
[ -n "${FORCE:-}" ] || $M check > /dev/null || { $M check; echo "machine not in measurement state: run $M (or FORCE=1)" >&2; exit 1; }
[ -e "$L/$tag.gaps" ] && [ -z "${OVERWRITE:-}" ] && { echo "$L/$tag.* exists (committed data?): pick another tag or OVERWRITE=1" >&2; exit 1; }
[ -x "$B" ] || $D/build_native.sh >&2 || exit 1
Q=$R/build/fifo/$tag; mkdir -p $(dirname $Q)                   # perf control fifos (temporary)
rm -f $Q.c $Q.a; mkfifo $Q.c $Q.a
sudo -n perf record -q -D -1 --control fifo:$Q.c,$Q.a -j any,u -c 200003 -e cycles:u -o $Q.data -- \
  env BW_PFONLY=1 BW_HOTLINES=$hot PERF_CTL=$Q.c PERF_ACK=$Q.a $B -m 1gb -pattern n0a2t1 -freq 2.7 -inst $inst -lookahead 64 -pad $pad -mode r > $L/$tag.out
rm -f $Q.c $Q.a
sudo -n perf script -i $Q.data -F brstack 2>/dev/null | tr ' ' '\n' | awk -F/ '/COND/ {print $1, $6}' > $Q.br
sudo -n rm -f $Q.data
top=$(awk '{print $1}' $Q.br | sort | uniq -c | sort -rn | awk 'NR==1 {print $2}')
awk -v t=$top '$1 == t {print $2}' $Q.br > $L/$tag.gaps; rm -f $Q.br
grep ROI $L/$tag.out; echo "loop branch $top: $(wc -l < $L/$tag.gaps) gaps, mean $(awk '{s+=$1} END {printf "%.2f", s/NR}' $L/$tag.gaps)"
