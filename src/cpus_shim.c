// LD_PRELOAD shim for bw_roi: BW_CPUS="0,64" keeps only these cpus in libnuma's per-node cpu lists, so bw_roi pins
// its threads to them (bw_roi binds numa_node_to_cpus@libnuma_1.2; dlsym would return the 1.1 compat version) (e.g. both SMT siblings of core 0) without changing bw_roi's code or loop layout.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <numa.h>
#include <stdlib.h>
#include <string.h>
int numa_node_to_cpus(int node, struct bitmask *mask) {
    int (*real)(int, struct bitmask *) = (int (*)(int, struct bitmask *))dlvsym(RTLD_NEXT, "numa_node_to_cpus", "libnuma_1.2");
    int r = real(node, mask);
    const char *bc = getenv("BW_CPUS");
    if (r || !bc || !*bc) return r;
    struct bitmask *keep = numa_allocate_cpumask();
    char *s = strdup(bc), *sv, *t;
    for (t = strtok_r(s, ",", &sv); t; t = strtok_r(NULL, ",", &sv)) numa_bitmask_setbit(keep, atoi(t));
    for (unsigned c = 0; c < mask->size; c++)
        if (numa_bitmask_isbitset(mask, c) && !numa_bitmask_isbitset(keep, c)) numa_bitmask_clearbit(mask, c);
    free(s); numa_bitmask_free(keep);
    return 0;
}
