"""PEBS ground truth: latency distribution (dispatch -> completion) of prefetches on Xeon Max.
Usage (repo root): .venv/bin/python tests/results/xmax/tools/plot_pebs.py  ->  tests/results/xmax/pebs_shape.png"""
import json, os
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

R = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
GT = json.load(open(os.path.join(R, '..', '..', 'xmax', 'ground_truth.json')))
CASES = [  # (log, title, W source)
    ('pebs_t0_p0', 't0, pad 0, SMT on', GT['pfo_sweep']['t0']['0']),
    ('pebs_t0_p16', 't0, pad 16, SMT on', GT['pfo_sweep']['t0']['16']),
    ('pebs_smtoff_t0_p0', 't0, pad 0, SMT off', GT['pfo_smtoff']['t0']['0']),
    ('pebs_t1_p0', 't1, pad 0, SMT on', GT['pfo_sweep']['t1']['0']),
]
BLUE, INK, INK2, GRID = '#257de0', '#191919', '#666666', '#e8e7e2'
B = 10  # bin width, cycles

plt.rcParams.update({'font.size': 10, 'axes.edgecolor': '#c3c2b7', 'axes.labelcolor': INK2,
                     'xtick.color': INK2, 'ytick.color': INK2})
fig, axs = plt.subplots(2, 2, figsize=(13, 7.5), sharex=True)
for ax, (f, title, gt) in zip(axs.flat, CASES):
    a = np.loadtxt(os.path.join(R, 'logs', f + '.lat'))
    n = len(a)
    direct = (a <= 8).mean()
    rest = a[a > 8]
    h, e = np.histogram(rest, bins=np.arange(0, 900 + B, B))
    ax.bar(e[:-1] + B / 2, 100 * h / n, width=B - 1.5, color=BLUE)
    W = gt.get('W')
    p50, p99 = np.percentile(a, 50), np.percentile(a, 99)
    if W:
        ax.axvline(W, color=INK2, ls='--', lw=1.2)
        ax.text(W + 6, ax.get_ylim()[1] * 0.6, f'W = {W:.0f}\n(offcore latency)', color=INK2, fontsize=9, va='top')
    ax.set_title(f'{title}   (n = {n:,})', loc='left', fontsize=11, color=INK)
    ax.text(0.99, 0.97, f'directs (exactly 5 cycles, not drawn): {100 * direct:.1f} %\n'
                        f'p50 {p50:.0f}   p99 {p99:.0f}   max {a.max():.0f}',
            transform=ax.transAxes, ha='right', va='top', fontsize=9, color=INK)
    ax.grid(axis='y', color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    ax.spines[['top', 'right']].set_visible(False)
for ax in axs[1]:
    ax.set_xlabel('PEBS latency, dispatch -> completion (cycles)')
for ax in axs[:, 0]:
    ax.set_ylabel(f'% of all prefetches per {B}-cycle bin')
fig.suptitle('Xeon Max prefetch PEBS latency (ground truth) (directs at 5 cycles not drawn)',
             x=0.01, ha='left', fontsize=12, color=INK)
fig.tight_layout()
out = os.path.join(R, 'pebs_shape.png')
fig.savefig(out, dpi=130)
print(out)
