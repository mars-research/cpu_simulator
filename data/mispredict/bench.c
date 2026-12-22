// Runs one kernel (.s loop body, included via wrap.S) over a byte array whose
// entries are 1 with probability p, counting only the kernel calls.
// Usage: bench <p> <n> <reps> <seed>   prints one CSV row (no header):
//   iters,cycles,instructions,branches,mispredicts,taken
// SLICES (default 1) n-byte slices are reused round-robin; with n = 16 KiB
// the data stays in L1 and a random 16K-long pattern is too long to learn
// (check: mispredicts/iter stays ~min(p,1-p)).
#ifndef SLICES
#define SLICES 1
#endif
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <linux/perf_event.h>
extern void kernel(const uint8_t *a, uint64_t n, uint64_t out[2]);
static int open_ev(int type, uint64_t cfg, int group) {
  struct perf_event_attr e; memset(&e, 0, sizeof e);
  e.size = sizeof e; e.type = type; e.config = cfg;
  e.disabled = group < 0; e.exclude_kernel = 1; e.exclude_hv = 1;
  e.read_format = PERF_FORMAT_GROUP;
  int fd = syscall(SYS_perf_event_open, &e, 0, -1, group, 0);
  if (fd < 0) { perror("perf_event_open"); exit(1); }
  return fd;
}
int main(int argc, char **argv) {
  double p = atof(argv[1]); uint64_t n = strtoull(argv[2], 0, 0);
  uint64_t reps = strtoull(argv[3], 0, 0); srand(atoi(argv[4]));
  uint64_t S = reps < SLICES ? reps : SLICES;   // distinct slices, reused round-robin
  uint8_t *a = aligned_alloc(64, n * S);
  for (uint64_t i = 0; i < n * S; i++) a[i] = (rand() / (RAND_MAX + 1.0)) < p;
  int g = open_ev(PERF_TYPE_HARDWARE, PERF_COUNT_HW_CPU_CYCLES, -1);
  open_ev(PERF_TYPE_HARDWARE, PERF_COUNT_HW_INSTRUCTIONS, g);
  open_ev(PERF_TYPE_HARDWARE, PERF_COUNT_HW_BRANCH_INSTRUCTIONS, g);
  open_ev(PERF_TYPE_RAW, 0x00c5, g);            // br_misp_retired.all_branches
  uint64_t out[2], t = 0, v[5];
  kernel(a, n, out);                             // warm code
  ioctl(g, PERF_EVENT_IOC_RESET, PERF_IOC_FLAG_GROUP);
  ioctl(g, PERF_EVENT_IOC_ENABLE, PERF_IOC_FLAG_GROUP);
  for (uint64_t r = 0; r < reps; r++) { kernel(a + (r % S) * n, n, out); t += out[0]; }
  ioctl(g, PERF_EVENT_IOC_DISABLE, PERF_IOC_FLAG_GROUP);
  if (read(g, v, sizeof v) != sizeof v) return 1;
  printf("%lu,%lu,%lu,%lu,%lu,%lu\n", n * reps, v[1], v[2], v[3], v[4], t);
  return 0;
}
