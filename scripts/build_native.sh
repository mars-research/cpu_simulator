#!/usr/bin/env bash
# Builds the native programs into build/, in the pinned toolchain (shell.nix at the repo root):
#   build/bw_roi      src/bw_roi.c: prefetch / load bandwidth program with perf ROI control (pad = dependent adds)
#   build/bw_roi_nop  the same with -DPAD_NOP (pad = single-byte nops)
#   build/steptrace   src/steptrace.c: native single-step tracer for uiCA -state traces (tracestate.py)
#   build/cpus_shim.so src/cpus_shim.c: LD_PRELOAD for bw_roi, BW_CPUS=0,64 pins its threads to those cpus (run_roi.sh)
# then checks that bw_roi's prefetch-only loops sit at the alignment offsets the ground truth was measured with
# (scripts/loops.py --check against scripts/make_truth.py OFF / OFFNOP). Another compiler changes the loop code and
# layout (see shell.nix), so a mismatch deletes the binaries unless ALLOW_LAYOUT=1.
# usage: scripts/build_native.sh [bw_roi] [bw_roi_nop] [steptrace]     [cpus_shim.so]     (default: all four)
set -euo pipefail
D=$(dirname "$(readlink -f "$0")"); R=$(readlink -f "$D/.."); B=$R/build
if [ -z "${IN_NIX_SHELL:-}" ]; then
  command -v nix-shell > /dev/null || { echo "error: nix-shell not found (environment.md)" >&2; exit 1; }
  exec nix-shell "$R/shell.nix" --run "$D/build_native.sh $*"
fi
mkdir -p "$B"
CFLAGS="-O3 -march=native -DRANDOM"          # as for every run in data/xmax_logs
for t in ${@:-bw_roi bw_roi_nop steptrace cpus_shim.so}; do
  case $t in
    bw_roi)     gcc $CFLAGS "$R/src/bw_roi.c" -lpthread -lnuma -o "$B/bw_roi" ;;
    bw_roi_nop) gcc $CFLAGS -DPAD_NOP "$R/src/bw_roi.c" -lpthread -lnuma -o "$B/bw_roi_nop" ;;
    steptrace)  gcc -O2 "$R/src/steptrace.c" -o "$B/steptrace" ;;
    cpus_shim.so) gcc -O2 -shared -fPIC "$R/src/cpus_shim.c" -lnuma -ldl -o "$B/cpus_shim.so" ;;
    *) echo "unknown target $t" >&2; exit 2 ;;
  esac
  echo "built build/$t"
done
rc=0
for b in bw_roi bw_roi_nop; do [ -x "$B/$b" ] && { python3 "$D/loops.py" "$B/$b" --check > /dev/null || rc=1; }; done
if [ $rc != 0 ]; then
  echo "WARNING: loop layout differs from the ground truth; runs with this binary are not comparable to it" >&2
  [ -n "${ALLOW_LAYOUT:-}" ] || { rm -f "$B/bw_roi" "$B/bw_roi_nop"; exit 1; }
fi
