#!/bin/bash
# usage: pebs.sh <inst> <pad> <tag> [ldlat] [period]  -- PEBS load-latency samples (dispatch -> completion) of the
# prefetch-only loop (BW_PFONLY=1), 1 core x 1 thread, same ROI as run_roi.sh. Writes $LOGS/<tag>.lat (one weight per line)
# env: BW_BIN, LOGS, OVERWRITE, FORCE as in run_roi.sh
D=$(dirname $(readlink -f $0)); R=$(readlink -f $D/..); B=${BW_BIN:-$R/build/bw_roi}; L=${LOGS:-$R/data/xmax_logs}; mkdir -p $L; inst=$1; pad=$2; tag=$3; th=${4:-3}; per=${5:-10007}
M=$D/setup_hbm.sh
[ -n "${FORCE:-}" ] || $M check > /dev/null || { $M check; echo "machine not in measurement state: run $M (or FORCE=1)" >&2; exit 1; }
[ -e "$L/$tag.lat" ] && [ -z "${OVERWRITE:-}" ] && { echo "$L/$tag.* exists (committed data?): pick another tag or OVERWRITE=1" >&2; exit 1; }
[ -x "$B" ] || $D/build_native.sh >&2 || exit 1
Q=$R/build/fifo/$tag; mkdir -p $(dirname $Q)                   # perf control fifos (temporary)
F=$L/$tag; rm -f $Q.c $Q.a; mkfifo $Q.c $Q.a
sudo -n perf record -q -D -1 --control fifo:$Q.c,$Q.a -W -d -c $per -o $Q.data \
  -e "{cpu/mem-loads-aux/,cpu/mem-loads,ldlat=$th/upp}" -- \
  env BW_PFONLY=1 PERF_CTL=$Q.c PERF_ACK=$Q.a $B -m 1gb -pattern n0a2t1 -freq 2.7 -inst $inst -lookahead 64 -pad $pad -mode r > $F.out
rm -f $Q.c $Q.a
sudo -n perf script -i $Q.data -F event,ip,weight 2>/dev/null | awk '/mem-loads,ldlat/ && $NF !~ /^ffff/ {print $(NF-1)}' > $F.lat
sudo -n rm -f $Q.data
grep ROI $F.out; echo "samples: $(wc -l < $F.lat)"
