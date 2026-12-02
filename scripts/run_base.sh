#!/bin/bash
# usage: run_base.sh <repo dir> <tagprefix> key=val ...   -> add sweep, nop sweep, smtoff (t0,t1)
# outputs: <repo>/build/xmax/compare_<tag>_{add,nop,off}.json (score with test/score.py <repo>/build/xmax/compare_<tag>)
U=$1; T=$2; shift 2
cd $U; mkdir -p build/xmax
P="taskset -c 16-63 .venv/bin/python test/compare.py"
$P --only sweep --tag ${T}_add --set "$@" > build/xmax/log_${T}_add.txt 2>&1 &
$P --only sweep --padins nop --pads 0 8 16 24 32 40 48 56 64 72 80 88 96 --tag ${T}_nop --set "$@" > build/xmax/log_${T}_nop.txt 2>&1 &
$P --only smtoff --tag ${T}_off --set "$@" > build/xmax/log_${T}_off.txt 2>&1 &
wait
