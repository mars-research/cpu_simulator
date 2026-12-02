"""Trend extraction from measured data only (data/xmax_ground_truth.json + data/xmax_logs). usage: python3 scripts/analyze.py"""
import json, re, os
_H = os.path.dirname(os.path.abspath(__file__))
GT = os.path.join(_H, '../data/xmax_ground_truth.json'); L = os.path.join(_H, '../data/xmax_logs')
g = json.load(open(GT))
def perf(t):
    v = {}
    for l in open(f'{L}/{t}.core.perf'):
        f = l.split(',')
        if l[0].isdigit() and len(f) > 2: v[f[2]] = float(f[0])
    return v
P = list(range(0, 121, 8))
def drop(h, p, pre=''):   # offcore requests per prefetch instruction (rates per cycle from the two runs)
    sw = 'sw_prefetch_access.t0' if h == 't0' else 'sw_prefetch_access.t1_t2'
    a, b = perf(f'{pre}sw_pfo_{h}_p{p}_1x1'), perf(f'{pre}sw_pfohint_{h}_p{p}_1x1')
    return (a['offcore_requests.data_rd'] / a['cycles']) / (b[sw] / b['cycles'])
core = {int(p): v['cycles_per_line'] for p, v in g['core_only'].items()}
slope = (core[48] - core[16]) / 32
corex = lambda p: core[p] if p in core else core[48] + slope * (p - 48)
print('pad | t0: c U W p fb xq | t1: c/iter (c/offcore) U W p_off fb xq offcore/pf | core-only(extrap) | t0-core t1-core')
for p in P:
    a, b = g['pfo_sweep']['t0'][str(p)], g['pfo_sweep']['t1'][str(p)]; d = drop('t1', p)
    print(f"{p:3d} | {a['cycles_per_line']:5.2f} {a['U']:4.1f} {a['W']:3.0f} {a['p_hwpf']:.3f} {a['fb_full_frac']:.3f} {a['xq_full_frac']:.2f} | "
          f"{b['cycles_per_line']*d:5.2f} ({b['cycles_per_line']:5.2f}) {b['U']:4.1f} {b['W']:3.0f} {b['p_hwpf']/(b['p_hwpf']+b['swpf']):.3f} {b['fb_full_frac']:.3f} {b['xq_full_frac']:.2f} {d:.3f} | "
          f"{corex(p):5.2f} | {a['cycles_per_line']-corex(p):5.2f} {b['cycles_per_line']*d-corex(p):5.2f}")
# p(fb) curve: t0 add as reference, piecewise-linear in fb; residuals of every other point
ref = sorted((v['fb_full_frac'], v['p_hwpf']) for v in g['pfo_sweep']['t0'].values())
def pf(x):
    for (x0, y0), (x1, y1) in zip(ref, ref[1:]):
        if x0 <= x <= x1: return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return ref[-1][1] if x > ref[-1][0] else ref[0][1] * x / ref[0][0]
print('\np vs fb_full, residual against the t0-add curve (t1 p renormalised to offcore requests):')
for nm, sw, h in (('t1 add', 'pfo_sweep', 't1'), ('t1 nop', 'pfo_sweep_nop', 't1'), ('t0 nop', 'pfo_sweep_nop', 't0')):
    r = []
    for p in P:
        v = g[sw][h][str(p)]; pp = v['p_hwpf'] / (v['p_hwpf'] + v['swpf'])
        r.append(f"{p}:{pp - pf(v['fb_full_frac']):+.3f}")
    print(' ', nm, ' '.join(r))
for p, v in g['pfo_smtoff']['t0'].items():
    print(f"  smtoff t0 p{p}: fb {v['fb_full_frac']:.3f} p {v['p_hwpf']:.3f} curve {pf(v['fb_full_frac']):.3f}")
print('\nadd vs nop (rel. diff c, abs diff p, fb), pads 0..96:')
for h in ('t0', 't1'):
    print(' ', h, ' '.join(f"{p}:{g['pfo_sweep_nop'][h][str(p)]['cycles_per_line']/g['pfo_sweep'][h][str(p)]['cycles_per_line']-1:+.3f}/{g['pfo_sweep_nop'][h][str(p)]['p_hwpf']-g['pfo_sweep'][h][str(p)]['p_hwpf']:+.3f}/{g['pfo_sweep_nop'][h][str(p)]['fb_full_frac']-g['pfo_sweep'][h][str(p)]['fb_full_frac']:+.3f}" for p in P))
print('\nfb_full periods (t0): pad | fb | periods/pf | 1-p | on-period | off-period (cycles)')
pts = [('on', p, g['pfo_t0_replay'][str(p)], g['pfo_sweep']['t0'][str(p)]) for p in (0, 48, 120)] + \
      [('off', p, v, v) for p, v in ((int(k), v) for k, v in g['pfo_smtoff']['t0'].items())]
for m, p, r, s in pts:
    c = s['cycles_per_line']; f = r['fb_full_frac']; n = r['fb_full_periods']
    print(f"  {m} {p:3d} | {f:.3f} | {n:.3f} | {1-s['p_hwpf']:.3f} | {f*c/n:6.1f} | {(1-f)*c/n:6.1f}")
print('\nPEBS: tag | c/iter (truth) | PEBS-run c/access | mean p50 p99 le8 | 1-p | window p99/c | backlog mean/c | homeless mean wait | swpf_hit -> T(frac>T)')
def lat(t): return sorted(int(x) for x in open(f'{L}/{t}.lat') if x.strip().isdigit())
def cpa(t): return float(re.findall(r'([\d.]+) cycles/access', open(f'{L}/{t}.out').read())[0])
for t, c, p, sh in (('pebs_t0_p0', 11.24, .828, .257), ('pebs_t0_p16', 17.09, .735, None), ('pebs_nop_t0_p16', 16.98, .733, None),
                    ('pebs_smtoff_t0_p0', 9.86, .831, .467), ('pebs_smtoff_t0_p16', 13.28, .820, .137),
                    ('pebs_t1_p0', 8.77, .709, None), ('pebs_t1_p32', 13.88, .424, None)):
    w = lat(t); n = len(w); m = sum(w) / n; le8 = sum(x <= 8 for x in w) / n
    T = w[int((1 - sh) * n)] if sh else '-'
    print(f"  {t:19s} | {c:5.2f} | {cpa(t):5.2f} | {m:4.0f} {w[n//2]:3d} {w[int(.99*n)]:3d} {le8:.3f} | {1-p:.3f} | {w[int(.99*n)]/c:4.1f} | {m/c:4.1f} | {(m-5*le8)/(1-le8):4.0f} | {sh} -> {T}")
print('\nFB-time budget per offcore line at saturation (16 FBs x c), and implied homeless FB hold if a direct holds H_d=360:')
for nm, c, pd in (('t0 on p0', 11.24, .172), ('t0 off p0', 9.86, .169), ('t0 off p16', 13.28, .18), ('t1 on p0', 9.53, .291), ('t1 on p8', 9.56, .309)):
    print(f"  {nm}: 16c = {16*c:5.0f}  H_o = {(16*c - pd*360)/(1-pd):5.0f}")
