"""Pad sweep 0..80 step 8 (scripts/pad8_sweep_runs.sh; SESSION_2026-12-02 §7): t0 / t1, SMT on with 2 threads on the two
siblings of core 0 (512 MB each) vs SMT off with 1 thread (1 GB).
Usage (repo root): .venv/bin/python scripts/plot_pad8.py [--md]
  -> reports/pad8_sweep.png      core cycles per prefetch, HBM read GB/s
     reports/pad8_internals.png  lines in flight, L2-miss latency, L2 misses / s and / prefetch, XQ full, FB full,
                                 FB-full episodes / prefetch, homeless share
--md: print the numbers as markdown tables.
Counters per thread are summed over both threads; core cycles = cycles / threads. Prefetches = instructions / (8 + pad)
in the occupancy set (sw8_*) and sw_prefetch_access in the FB set (sw8fb_*)."""
import os, re, sys, collections
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

R = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
L = os.path.join(R, 'data', 'xmax_logs')
PADS = list(range(0, 81, 8))
COL = {'t1': '#e3120b', 't0': '#2e6f8e'}            # the session page's t1 red / t0 slate
MODES = [('off', 1, '1 thread, SMT off', '-', 'o'), ('smt2', 2, '2 threads, SMT on', '--', 's')]
INK, INK2, GRID = '#191919', '#666666', '#e8e7e2'
plt.rcParams.update({'font.size': 9.5, 'axes.edgecolor': '#c3c2b7', 'axes.labelcolor': INK2, 'axes.titlecolor': INK,
                     'xtick.color': INK2, 'ytick.color': INK2, 'legend.frameon': False, 'lines.linewidth': 2,
                     'axes.spines.top': False, 'axes.spines.right': False})

def rd(fn):
    c = collections.Counter()
    for l in open(fn):
        p = l.strip().split(',')
        if l.startswith('#') or len(p) < 5: continue
        if p[0] in ('S0', 'S1'): c[(p[0], p[4])] += float(p[2])
        else: c[p[2]] += float(p[0])
    return c

def point(inst, mode, n, p):
    o, f = f'{L}/sw8_{inst}_{mode}_p{p}', f'{L}/sw8fb_{inst}_{mode}_p{p}'
    if not (os.path.exists(o + '.core.perf') and os.path.exists(f + '.core.perf')): return None
    roi = float(re.search(r'ROI seconds\s*:\s*([\d.]+)', open(o + '.out').read()).group(1))
    c, u, d = rd(o + '.core.perf'), rd(o + '.unc.perf'), rd(f + '.core.perf')
    ghz = 2.7 * c['cycles'] / c['ref-cycles']; cyc = c['cycles'] / n
    pf = c['instructions'] / (8 + p); req = c['offcore_requests.data_rd']; occ = c['offcore_requests_outstanding.data_rd']
    sw = d['sw_prefetch_access.t0'] + d['sw_prefetch_access.t1_t2']
    return dict(cpp=cyc / pf, hbm=32 * u[('S0', 'hbm_rd')] / roi / 1e9, l2s=req / roi / 1e6, rpp=req / pf,
                U=occ / cyc, lat=occ / req / ghz, xq=c['xq.full_cycles'] / c['cycles'], fb=c['l1d_pend_miss.fb_full'] / c['cycles'],
                epi=d['l1d_pend_miss.fb_full_periods'] / sw, home=1 - d['l2_rqsts.swpf_miss'] / sw, ghz=ghz,
                ipsw=d['instructions'] / sw / (8 + p), cpp2=d['cycles'] / n / sw)

D = {(i, m): {p: point(i, m, n, p) for p in PADS} for i in ('t0', 't1') for m, n, *_ in MODES}

def lines(ax, key, ylabel, title, legend=False):
    for i in ('t1', 't0'):
        for m, n, lab, ls, mk in MODES:
            pp = [p for p in PADS if D[(i, m)][p]]
            ax.plot(pp, [D[(i, m)][p][key] for p in pp], ls=ls, marker=mk, ms=5, color=COL[i],
                    mfc=COL[i] if m == 'off' else 'white', label=f'{i}, {lab}')
    ax.set_title(title, loc='left', fontsize=10); ax.set_ylabel(ylabel); ax.set_xlabel('pad (dependent adds per prefetch)')
    ax.set_xticks(PADS); ax.grid(True, color=GRID, lw=0.8); ax.set_axisbelow(True)
    if legend: ax.legend(labelcolor=INK, fontsize=8.5)

fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4.2), constrained_layout=True)
lines(a1, 'cpp', 'core cycles per prefetch', 'Core cycles per prefetch (both threads together)', legend=True)
lines(a2, 'hbm', 'GB/s', 'HBM read bandwidth, socket 0')
fig.savefig(os.path.join(R, 'reports', 'pad8_sweep.png'), dpi=150)

fig, ax = plt.subplots(2, 4, figsize=(15, 7.4), constrained_layout=True)
lines(ax[0, 0], 'U', 'lines', 'Lines in flight below L2 (core)')
lines(ax[0, 1], 'lat', 'ns', 'L2-miss latency (queueing included)')
lines(ax[0, 2], 'l2s', 'M / s', 'L2 misses per second')
lines(ax[0, 3], 'rpp', 'L2 misses / prefetch', 'L2 misses per prefetch (< 1: dropped)')
lines(ax[1, 0], 'xq', 'share of cycles', 'XQ full')
lines(ax[1, 1], 'fb', 'share of cycles', 'Fill buffers full')
lines(ax[1, 2], 'epi', 'per prefetch', 'FB-full episodes per prefetch')
lines(ax[1, 3], 'home', 'share', 'Homeless (1 − swpf_miss / prefetch)')
h, l = ax[0, 0].get_legend_handles_labels(); fig.legend(h, l, loc='outside upper center', ncol=4, labelcolor=INK)
fig.savefig(os.path.join(R, 'reports', 'pad8_internals.png'), dpi=150)

if '--md' in sys.argv:
    K = [('cpp', 'core c / pf', '{:.2f}'), ('hbm', 'HBM GB/s', '{:.1f}'), ('l2s', 'L2 miss M/s', '{:.0f}'), ('rpp', 'L2 miss / pf', '{:.3f}'),
         ('U', 'U', '{:.1f}'), ('lat', 'lat ns', '{:.0f}'), ('xq', 'XQ full', '{:.2f}'), ('fb', 'FB full', '{:.2f}'),
         ('epi', 'episodes / pf', '{:.3f}'), ('home', 'homeless', '{:.2f}')]
    for i in ('t0', 't1'):
        for m, n, lab, *_ in MODES:
            print(f'\n**{i}, {lab}**\n\n| pad | ' + ' | '.join(k[1] for k in K) + ' |\n|---' + '|---' * len(K) + '|')
            for p in PADS:
                v = D[(i, m)][p]
                if v: print(f'| {p} | ' + ' | '.join(k[2].format(v[k[0]]) for k in K) + ' |')
    chk = [abs(v['cpp2'] / v['cpp'] - 1) for d in D.values() for v in d.values() if v]
    ip = [v['ipsw'] for d in D.values() for v in d.values() if v]
    print(f'\nrepeat-run cycles per prefetch: max diff {100 * max(chk):.1f} %, median {100 * sorted(chk)[len(chk) // 2]:.1f} %')
    print(f'instructions per sw prefetch / (8 + pad): {min(ip):.3f}-{max(ip):.3f}')
    ghz = [v['ghz'] for d in D.values() for v in d.values() if v]
    print(f'core GHz {min(ghz):.3f}-{max(ghz):.3f}')
