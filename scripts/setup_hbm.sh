#!/usr/bin/env bash
# Puts the Xeon Max 9462 into the state every run in data/xmax_logs was measured in, and checks it.
# Replaces DRAMHiT's scripts/setup_hbm.sh (enable_msr_safe + constant_freq 2.7GHZ + enable_hugepages + prefetchers
# off). Differences: the stock msr driver + sudo instead of msr-safe, and 2 MiB pages reserved only where bw_roi
# needs them (HBM node 2); no 1 GiB pages, no hugetlbfs mount, THP untouched (bw_roi maps MAP_HUGETLB itself).
#
#   ./setup_hbm.sh          apply (needs sudo; msr-tools for rdmsr/wrmsr) and then check
#   ./setup_hbm.sh check    only check; exit 1 if anything differs (run_roi.sh / pebs.sh call this)
#   ./setup_hbm.sh undo     prefetchers on, turbo on, C-states on, frequency range back to the hardware limits
#
# What is set (all reset by a reboot):
#   core frequency  min = max = FREQ_KHZ (2.7 GHz: perf shows cycles / ref-cycles = 1.00 at 2.69-2.70 GHz)
#   turbo           off (intel_pstate/no_turbo = 1)
#   C-states        every cpuidle state disabled on every cpu. This is why the idle sibling hyperthread never halts
#                   and the ROB / load / store buffers stay split in half (DESIGN.md §1): it is part of the
#                   ground truth, not just noise control. Single-thread-per-core truth: offline the sibling.
#   prefetchers     MSR 0x1a4 = 0x2f on every cpu (prefetch_control_hbm.sh: 0xf leaves one running on this part)
#   hugepages       HUGE_PAGES (4096) 2 MiB pages on each node in HUGE_NODES (2) = 8 GiB, enough for 8 x 1 GiB
# Checked but not set: uncore frequency (firmware pins it at 2.5 GHz on this machine).
set -uo pipefail
D=$(dirname "$(readlink -f "$0")")
FREQ_KHZ=${FREQ_KHZ:-2700000}
HUGE_NODES=${HUGE_NODES:-2}
HUGE_PAGES=${HUGE_PAGES:-4096}
UNCORE_KHZ=${UNCORE_KHZ:-2500000}
PF_MASK=0x2f
CPU=/sys/devices/system/cpu

w() { echo "$1" | sudo -n tee "$2" > /dev/null; }   # write a sysfs file as root

apply() {
  sudo -n true || { echo "error: needs passwordless sudo" >&2; exit 1; }
  command -v wrmsr > /dev/null || { echo "error: install msr-tools (rdmsr / wrmsr)" >&2; exit 1; }
  sudo -n modprobe msr
  echo "turbo off; core frequency ${FREQ_KHZ} kHz; C-states off"
  w 1 $CPU/intel_pstate/no_turbo
  for c in $CPU/cpu[0-9]*/cpufreq; do       # raise max before min, so min <= max holds in between
    w "$FREQ_KHZ" $c/scaling_max_freq; w "$FREQ_KHZ" $c/scaling_min_freq; w "$FREQ_KHZ" $c/scaling_max_freq
  done
  for s in $CPU/cpu[0-9]*/cpuidle/state*/disable; do w 1 "$s"; done
  sudo -n env PATH="$PATH" "$D/prefetch_control_hbm.sh" off
  echo 1 | sudo -n tee /proc/sys/vm/compact_memory > /dev/null
  for n in $HUGE_NODES; do
    w "$HUGE_PAGES" /sys/devices/system/node/node$n/hugepages/hugepages-2048kB/nr_hugepages
  done
}

undo() {
  sudo -n modprobe msr
  sudo -n env PATH="$PATH" "$D/prefetch_control_hbm.sh" on
  w 0 $CPU/intel_pstate/no_turbo
  for c in $CPU/cpu[0-9]*/cpufreq; do
    w "$(cat $c/cpuinfo_min_freq)" $c/scaling_min_freq; w "$(cat $c/cpuinfo_max_freq)" $c/scaling_max_freq
  done
  for s in $CPU/cpu[0-9]*/cpuidle/state*/disable; do w 0 "$s"; done
  for n in $HUGE_NODES; do w 0 /sys/devices/system/node/node$n/hugepages/hugepages-2048kB/nr_hugepages; done
}

check() {
  local bad=0
  ok()  { printf '  ok    %s\n' "$1"; }
  no()  { printf '  WRONG %s\n' "$1"; bad=1; }
  echo "Xeon Max measurement state:"
  [ "$(cat $CPU/intel_pstate/no_turbo 2>/dev/null)" = 1 ] && ok "turbo off" || no "turbo on (want off)"
  local fr; fr=$(cat $CPU/cpu[0-9]*/cpufreq/scaling_{min,max}_freq 2>/dev/null | sort -u | tr '\n' ' ')   # an offline CPU reads EBUSY
  [ "$fr" = "$FREQ_KHZ " ] && ok "core frequency pinned at $FREQ_KHZ kHz" || no "core frequency min/max: $fr(want $FREQ_KHZ)"
  local on; on=$(grep -l 0 $CPU/cpu[0-9]*/cpuidle/state*/disable 2>/dev/null | wc -l)
  [ "$on" = 0 ] && ok "all C-states disabled" || no "$on cpuidle states still enabled"
  local pf; pf=$(sudo -n rdmsr -a 0x1a4 2>/dev/null | sort -u | tr '\n' ' ')
  [ "$pf" = "2f " ] && ok "prefetchers off (MSR 0x1a4 = 0x2f)" || no "MSR 0x1a4 = '${pf:-unreadable: sudo modprobe msr}' (want 2f)"
  for n in $HUGE_NODES; do
    local h=/sys/devices/system/node/node$n/hugepages/hugepages-2048kB f
    f=$(cat $h/free_hugepages)
    [ "$f" -ge 512 ] && ok "node $n: $f free 2 MiB pages ($(cat $h/nr_hugepages) reserved)" \
                     || no "node $n: $f free 2 MiB pages (bw_roi needs 512 per 1 GiB thread)"
  done
  local u; u=$(cat $CPU/intel_uncore_frequency/package_00_die_00/{min,max}_freq_khz 2>/dev/null | sort -u | tr '\n' ' ')
  [ "$u" = "$UNCORE_KHZ " ] && ok "uncore pinned at $UNCORE_KHZ kHz" || no "uncore min/max: ${u:-unknown}(want $UNCORE_KHZ)"
  local sib; sib=$(cut -d, -f2 $CPU/cpu0/topology/thread_siblings_list)
  [ "$(cat $CPU/cpu$sib/online 2>/dev/null || echo 1)" = 1 ] && ok "SMT on: sibling cpu$sib online (default truth)" \
                                                            || echo "  note  cpu$sib offline: SMT-off runs"
  return $bad
}

case "${1:-apply}" in
  apply) apply; check ;;
  check) check ;;
  undo)  undo ;;
  *) echo "usage: $0 [apply|check|undo]" >&2; exit 2 ;;
esac
