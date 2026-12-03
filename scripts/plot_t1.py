"""t1 PEBS and timed-LBR figures (reports/DESIGN.md §6.7-6.8).
Usage (repo root): .venv/bin/python scripts/plot_t1.py [--model build/xmax/compare_<tag>.json]
  -> reports/t1_pebs.png    PEBS latency tails per pad; first-dispatch share vs labelled-direct share
     reports/t1_lbr.png     LBR retire-gap tails per pad; cycles per t1 (hot / miss / PEBS bound); LBR vs PEBS (vs model)
     reports/t1_window.png  SMT on vs off (ROB 256 vs 512 entries): LBR and PEBS tails (if smtoff_* logs exist)
     reports/lbr_control.png HBM vs LLC-footprint LBR gaps, t1 and t0 at pads 16 / 48 (bulk and tail)
--model: a test/compare.py output with t1 sweep points (retire_gaps, pft1_lat_list), e.g. design t1a."""
import argparse, json, os
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

R = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
L = os.path.join(R, 'data', 'xmax_logs')
GT = json.load(open(os.path.join(R, 'data', 'xmax_ground_truth.json')))
ap = argparse.ArgumentParser(); ap.add_argument('--model'); a = ap.parse_args()
M = json.load(open(a.model)) if a.model else {}

PADS = [0, 8, 16, 24, 32, 40, 48]
RAMP = ['#84b9f3', '#519ced', '#257de0', '#2370cd', '#1b64be', '#1757ac', '#0e3d7e']   # ordinal blue, light -> dark
S1, S2, S3 = '#257de0', '#f47230', '#00b894'      # categorical slots 1-3
INK, INK2, GRID, NEUT = '#191919', '#666666', '#e8e7e2', '#9c9c9c'
plt.rcParams.update({'font.size': 9.5, 'axes.edgecolor': '#c3c2b7', 'axes.labelcolor': INK2, 'axes.titlecolor': INK,
                     'xtick.color': INK2, 'ytick.color': INK2, 'legend.frameon': False, 'lines.linewidth': 2,
                     'axes.spines.top': False, 'axes.spines.right': False})

def load(name, ext):
    p = os.path.join(L, f'{name}.{ext}')
    return np.loadtxt(p) if os.path.exists(p) else None

def ccdf(ax, x, xmax, **kw):
    """share of values > g, for g = 0..xmax (log y)"""
    g = np.arange(0, xmax + 1)
    s = 1 - np.searchsorted(np.sort(x), g, side='right') / len(x)
    ax.step(g, np.where(s > 0, s, np.nan), where='post', **kw)

def perf(tag):
    v = {}
    p = os.path.join(L, f'{tag}.core.perf')
    if not os.path.exists(p):
        return None
    for l in open(p):
        f = l.split(',')
        if l[0].isdigit() and len(f) > 2:
            v[f[2]] = float(f[0])
    return v

def style(ax, xlabel, ylabel, logy=True):
    if logy:
        ax.set_yscale('log'); ax.set_ylim(1e-4, 1.2)
    ax.grid(True, color=GRID, lw=0.8); ax.set_axisbelow(True)
    ax.set_xlabel(xlabel); ax.set_ylabel(ylabel)

def model(pad, key):
    d = M.get(f'sweep_t1_{pad}')
    if not d:
        return None
    return np.array(d['retire_gaps'] if key == 'gaps' else d['avg']['pft1_lat_list'])

T = GT['pfo_t1_pebs']

# ---- figure 1: PEBS --------------------------------------------------------------------------------------------
fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13, 4.8), gridspec_kw={'width_ratios': [1.35, 1]})
for p, c in zip(PADS, RAMP):
    ccdf(ax1, load(f't1pebs_p{p}', 'lat'), 700, color=c, label=f'pad {p}')
style(ax1, 'PEBS weight (dispatch -> "completion"), cycles', 'share of t1 with weight > x')
ax1.set_title('t1 PEBS latency tail, SMT on (period 101, 140-240k samples per pad)', loc='left')
ax1.legend(title='dependent adds per line', title_fontsize=8.5, labelcolor=INK)
pp = np.array(PADS)
ax2.plot(pp, [T[str(p)]['pebs']['le8'] for p in PADS], color=S1, marker='o', ms=8, label='served at first dispatch (PEBS weight = 5)')
ax2.plot(pp, [T[str(p)]['swpf'] for p in PADS], color=S2, marker='o', ms=8, label='labelled direct (l2_rqsts.swpf_miss)')
t0 = [(0, 'pebs_t0_p0', GT['pfo_sweep']['t0']['0']), (16, 'pebs_t0_p16', GT['pfo_sweep']['t0']['16'])]
for i, (p, f, g) in enumerate(t0):
    w = load(f, 'lat')
    ax2.plot(p, (w <= 8).mean(), 'o', ms=11, mfc='none', mec=S1, mew=2, label='t0: first dispatch' if i == 0 else None)
    ax2.plot(p, 1 - g['p_hwpf'], 's', ms=6, color=S2, label='t0: labelled direct' if i == 0 else None)
ax2.annotate('t0: the two coincide', (16, 0.27), (20, 0.13), color=INK2, fontsize=8.5,
             arrowprops=dict(arrowstyle='-', color=NEUT, lw=1))
style(ax2, 'dependent adds per line (pad)', 'share of prefetches', logy=False)
ax2.set_ylim(0, 0.9); ax2.set_xticks(PADS)
ax2.set_title('t1: the two disagree, in both directions', loc='left')
ax2.legend(loc='upper left', fontsize=8.5, labelcolor=INK)
fig.tight_layout(); fig.savefig(os.path.join(R, 'reports', 't1_pebs.png'), dpi=130); plt.close(fig)

# ---- figure 2: LBR ---------------------------------------------------------------------------------------------
fig = plt.figure(figsize=(14, 8.6))
gs = fig.add_gridspec(2, 4, height_ratios=[1.05, 1])
ax = fig.add_subplot(gs[0, :2])
for p, c in zip(PADS, RAMP):
    g = load(f'lbr_t1_p{p}', 'gaps')
    if g is not None:
        ccdf(ax, g, 350, color=c, label=f'pad {p}')
g = load('lbr_t1_p48_llc', 'gaps')
ccdf(ax, g, 350, color=NEUT, ls='--', lw=1.5, label='pad 48, 64 MiB (LLC hits)')
style(ax, 'cycles between retired loop branches (one per iteration)', 'share of iterations with gap > x')
ax.set_title('t1 timed LBR: retire gaps, SMT on (1 GiB on HBM)', loc='left'); ax.legend(fontsize=8.5, labelcolor=INK)
ax = fig.add_subplot(gs[0, 2:])
hp = [0, 16, 32, 48]
hot = [perf(f't1hot_p{p}') for p in hp]; mis = [perf(f't1disp_p{p}') for p in hp]
hc = [h['cycles'] / h['sw_prefetch_access.t1_t2'] for h in hot]
mc = [m['cycles'] / m['sw_prefetch_access.t1_t2'] for m in mis]
bound = []
for p, h in zip(hp, hc):          # PEBS upper bound: hot + E[max(0, weight - ROB window)], window = 256 / uops * hot
    w = load(f't1pebs_p{p}', 'lat'); win = 256 / (9 + p) * h
    bound.append(h + np.maximum(0, w - win).mean())
ax.plot(hp, mc, color=S1, marker='o', ms=8, label='measured, 1 GiB (HBM)')
ax.plot(hp[1:], bound[1:], color=S3, marker='o', ms=8, label='L1-resident + PEBS tail beyond the ROB window\n(upper bound: no overlap; meaningless at pad 0)')
ax.plot(hp, hc, color=NEUT, marker='o', ms=8, label='measured, 256 L1-resident lines')
style(ax, 'dependent adds per line (pad)', 'cycles per t1', logy=False); ax.set_xticks(hp); ax.set_ylim(0, None)
ax.set_title('Cycles per t1: at pad 48 even the PEBS upper bound is 4 cycles short', loc='left'); ax.legend(fontsize=8.5, labelcolor=INK)
for i, p in enumerate([0, 16, 32, 48]):
    ax = fig.add_subplot(gs[1, i])
    ccdf(ax, load(f'lbr_t1_p{p}', 'gaps'), 400, color=S1, label='LBR retire gap (measured)')
    mg = model(p, 'gaps')
    if mg is not None:
        ccdf(ax, mg, 400, color=S2, label='retire gap, model t1a')
    ccdf(ax, load(f't1pebs_p{p}', 'lat'), 400, color=NEUT, lw=1.5, label='PEBS weight (measured)')
    style(ax, 'cycles', 'share > x' if i == 0 else '')
    ax.set_title(f'pad {p}' + (' (LBR undercounts here)' if p <= 16 else ''), loc='left', fontsize=9.5)
    if i == 0:
        ax.legend(fontsize=8, loc='lower left', labelcolor=INK)
fig.tight_layout(); fig.savefig(os.path.join(R, 'reports', 't1_lbr.png'), dpi=130); plt.close(fig)

# ---- figure 3: ROB-window test with matched memory side ----------------------------------------------------------
# SMT off (ROB 512) speeds the core up and loads memory harder, so same-pad on/off pairs differ on both sides. Pairs
# with matched cycles, fb_full, xq_full and p: SMT on pad 8 ~ SMT off pad 32, SMT on pad 24 ~ SMT off pad 48.
# Window (cycles) = ROB entries / uops per line (7 + pad) * L1-resident cycles per line (SMT on pads 8 / 24: interpolated).
def hotc(tag):
    v = perf(tag); return v['cycles'] / v['sw_prefetch_access.t1_t2']
PAIRS = [(8, 32), (24, 48)]
if all(load(f'smtoff_lbr_t1_p{off}', 'gaps') is not None and load(f'lbr_t1_p{on}', 'gaps') is not None for on, off in PAIRS):
    hon = {8: (hotc('t1hot_p0') + hotc('t1hot_p16')) / 2, 24: (hotc('t1hot_p16') + hotc('t1hot_p32')) / 2}
    fig, axs = plt.subplots(2, 2, figsize=(13, 8.6))
    for i, (on, off) in enumerate(PAIRS):
        won, woff = 256 / (7 + on) * hon[on], 512 / (7 + off) * hotc(f'smtoff_t1hot_p{off}')
        d = woff - won
        ho, hf = perf(f't1hint_p{on}'), perf(f'smtoff_t1hint_p{off}')
        oo, of = perf(f't1occ_p{on}'), perf(f'smtoff_t1occ_p{off}')
        desc = lambda h, o: (f"{h['cycles'] / h['sw_prefetch_access.t1_t2']:.2f} c/t1, fb_full {o['l1d_pend_miss.fb_full'] / o['cycles']:.2f}, "
                             f"xq_full {o['xq.full_cycles'] / o['cycles']:.2f}")
        gon, goff = load(f'lbr_t1_p{on}', 'gaps'), load(f'smtoff_lbr_t1_p{off}', 'gaps')
        ax = axs[0, i]
        ccdf(ax, gon, 330, color=S1, label=f'SMT on, pad {on} (window ~{won:.0f} c)\n  {desc(ho, oo)}')
        ccdf(ax, goff, 330, color=S2, label=f'SMT off, pad {off} (window ~{woff:.0f} c)\n  {desc(hf, of)}')
        g = np.arange(0, 331); sh = 1 - np.searchsorted(np.sort(gon), g + d, side='right') / len(gon)
        ax.plot(g, np.where(sh > 0, sh, np.nan), color=S1, ls='--', lw=1.5,
                label=f'if a not-done t1 blocks the ROB head:\n  SMT on shifted left by {d:.0f} c')
        style(ax, 'retire gap (timed LBR), cycles', 'share of iterations with gap > x' if i == 0 else '')
        ax.set_title(f'Pair {i + 1}: matched counters (cycles, fb_full, xq_full); ROB window +{d:.0f} cycles', loc='left', fontsize=9.5)
        ax.legend(fontsize=8, loc='upper right', labelcolor=INK)
        ax = axs[1, i]
        won_, woff_ = load(f't1pebs_p{on}', 'lat'), load(f'smtoff_t1pebs_p{off}', 'lat')
        ccdf(ax, won_, 500, color=S1, label=f'SMT on, pad {on}: mean {won_.mean():.0f}, served at once {(won_ <= 8).mean():.2f}')
        ccdf(ax, woff_, 500, color=S2, label=f'SMT off, pad {off}: mean {woff_.mean():.0f}, served at once {(woff_ <= 8).mean():.2f}')
        style(ax, 'PEBS weight, cycles', 'share of t1 with weight > x' if i == 0 else '')
        ax.set_title(f'Pair {i + 1}: PEBS weight is not matched (shorter with SMT off)', loc='left', fontsize=9.5)
        ax.legend(fontsize=8, loc='lower left', labelcolor=INK)
    fig.tight_layout(); fig.savefig(os.path.join(R, 'reports', 't1_window.png'), dpi=130); plt.close(fig)
    wp = True
else:
    wp = False
print('wrote reports/t1_pebs.png, reports/t1_lbr.png' + (', reports/t1_window.png' if wp else ''))

# ---- figure 4: HBM vs LLC-footprint control, t1 and t0 (SMT on) ---------------------------------------------------
# Same loop and pad, footprint 1 GiB (HBM) vs 64 MiB (BW_HOTLINES=1048576: LLC hits, no memory wait). Left of each pair:
# the bulk (share of all iterations per 1-cycle bin, gaps > 60 off the axis); right: the tail (log CCDF). Long gap = retirement stopped >= 30 cycles.
CP = [(i, p) for i in ('t1', 't0') for p in (16, 48)]
if all(load(f'lbr_{i}_p{p}', 'gaps') is not None and load(f'lbr_{i}_p{p}_llc', 'gaps') is not None for i, p in CP):
    fig, axs = plt.subplots(2, 4, figsize=(17, 7.6))
    def stat(g, base):
        m = g >= 30
        return f'mean {g.mean():.1f}, median {np.median(g):.0f}\n  gaps >= 30: {m.mean():.1%} of iter., +{(g[m] - base).sum() / len(g):.1f} c/iter'
    for r, inst in enumerate(('t1', 't0')):
        for c, p in enumerate((16, 48)):
            h, l = load(f'lbr_{inst}_p{p}', 'gaps'), load(f'lbr_{inst}_p{p}_llc', 'gaps')
            base = np.median(l)
            ax = axs[r, 2 * c]
            b = np.arange(0, 61)
            ax.hist(l, bins=b, weights=np.full(len(l), 1 / len(l)), color=NEUT, alpha=.55, label='64 MiB (LLC hits)')
            ax.hist(h, bins=b, weights=np.full(len(h), 1 / len(h)), histtype='step', color=S1, lw=2, label='1 GiB (HBM)')
            style(ax, 'cycles between retired loop branches', 'share of iterations', logy=False)
            ax.set_title(f'{inst} pad {p}: bulk', loc='left'); ax.legend(fontsize=8.5)
            ax = axs[r, 2 * c + 1]
            ccdf(ax, l, 300, color=NEUT, ls='--', label=f'64 MiB (LLC): {stat(l, base)}')
            ccdf(ax, h, 300, color=S1, label=f'1 GiB (HBM): {stat(h, base)}')
            ax.axvline(30, color=INK2, lw=0.8, ls=':')
            style(ax, 'gap g (cycles)', 'share of iterations with gap > g')
            ax.set_title(f'{inst} pad {p}: tail', loc='left'); ax.legend(fontsize=8, loc='lower left')
    fig.suptitle('Timed LBR, SMT on, 1 core: the HBM slowdown is in a minority of long retire stalls; the bulk runs at LLC speed',
                 x=0.01, ha='left', color=INK)
    fig.tight_layout(); fig.savefig(os.path.join(R, 'reports', 'lbr_control.png'), dpi=130); plt.close(fig)
