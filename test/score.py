#!/usr/bin/env python3
"""score.py: score a uiCA/memsys model run against measured trend laws (Xeon Max 9462, prefetch-only loop).

usage:
  python3 test/score.py <prefix> [--gt data/xmax_ground_truth.json] [--logs LOGDIR] [-v]
  python3 score.py --add A.json [--nop N.json] [--off O.json] [-v]

  <prefix>: path prefix of compare.py outputs; the script loads <prefix>_add.json, <prefix>_nop.json,
            <prefix>_off.json (each optional; laws whose inputs are missing are reported as SKIP).
  Produce them with scripts/run_base.sh, or by hand (repo root, always under taskset -c 16-63):
    .venv/bin/python test/compare.py --only sweep                 --tag X_add --set ...    (t0+t1, add pad, SMT on)
    .venv/bin/python test/compare.py --only sweep --padins nop --pads 0 8 16 24 32 40 48 56 64 72 80 88 96 --tag X_nop --set ...
    .venv/bin/python test/compare.py --only smtoff                --tag X_off --set ...    (t0 pads 0/16, SMT off)
  then: python3 test/score.py <repo>/build/xmax/compare_X

Each law gives a value v, a target t and a tolerance tol; z = |v - t| / tol, PASS if z <= 1.
Summary: passes / scored laws, and mean min(z, 3) (lower is better). Tolerances are set at or above the
measured run-to-run noise (c/line 1-5 %, U 5-10 %, fb 0.03, p 0.04 between repeated runs of the same point).
Measured-data conventions used here (see the report for why):
  * model TP is cycles per loop iteration (= per prefetch instruction). The measured cycles_per_line is cycles per
    OFFCORE request; for t1 at pads 0/8/16 only 92.0 / 98.4 / 99.6 % of the t1 prefetches go offcore (the rest are
    dropped), so the t1 truth is converted to cycles per prefetch with offcore/prefetch from the raw logs.
  * t1 p is compared as the homeless share among offcore requests: hwpf_miss / (hwpf_miss + swpf_miss).
  * nop pads >= 64 are front-end affected (non-monotonic at 72/80 and 112/120) and only enter the add=nop law up to 56.
PEBS laws need '<pf>_lat_list' in the model output (dispatch -> FB grant (t0) / completion, PEBS convention: a direct
prefetch reports 5 cycles), as written by design S's memsys.py.
"""
import json, os, sys, argparse, collections, re
_H = os.path.dirname(os.path.abspath(__file__))

HERE = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser(usage=__doc__)
ap.add_argument('prefix', nargs='?')
ap.add_argument('--add'); ap.add_argument('--nop'); ap.add_argument('--off')
ap.add_argument('--gt', default=os.path.join(_H, '../data/xmax_ground_truth.json'))
ap.add_argument('--logs', default=os.path.join(_H, '../data/xmax_logs'))
ap.add_argument('-v', action='store_true', help='print per-point tables')
a = ap.parse_args()
if not (a.prefix or a.add or a.nop or a.off):
    print(__doc__); sys.exit(1)
def load(p):
    return json.load(open(p)) if p and os.path.exists(p) else None
M = {k: load(getattr(a, k) or (a.prefix and f'{a.prefix}_{k}.json')) for k in ('add', 'nop', 'off')}
g = json.load(open(a.gt))
SW, SWN = g['pfo_sweep'], g['pfo_sweep_nop']
PADS = [p for p in range(0, 97, 8)]

def perf(t):
    v = {}
    for l in open(f'{a.logs}/{t}.core.perf'):
        f = l.split(',')
        if l[0].isdigit() and len(f) > 2: v[f[2]] = float(f[0])
    return v
def offcore_per_pf(h, p, pre=''):
    """offcore requests per prefetch instruction (rates per cycle of the occupancy and the hint run)."""
    try:
        sw = 'sw_prefetch_access.t0' if h == 't0' else 'sw_prefetch_access.t1_t2'
        x, y = perf(f'{pre}sw_pfo_{h}_p{p}_1x1'), perf(f'{pre}sw_pfohint_{h}_p{p}_1x1')
        return (x['offcore_requests.data_rd'] / x['cycles']) / (y[sw] / y['cycles'])
    except Exception:
        v = (SWN if pre else SW)[h][str(p)]; return v['p_hwpf'] + v['swpf']     # same ratio from the hint run alone
def truth(h, p, nop=False):
    v = dict((SWN if nop else SW)[h][str(p)])
    d = offcore_per_pf(h, p, 'nop_' if nop else '') if h == 't1' else 1.0
    v['c'] = v['cycles_per_line'] * d if d < 0.99 else v['cycles_per_line']
    v['p'] = v['p_hwpf'] / (v['p_hwpf'] + v['swpf']); v['offpf'] = d
    return v
OFF = {int(p): dict(v, c=v['cycles_per_line'], p=v['p_hwpf']) for p, v in g['pfo_smtoff']['t0'].items()}
REP = {int(p): v for p, v in g['pfo_t0_replay'].items()}

def mod(kind, h, p):
    m = M[kind]
    if m is None: return None
    k = f'smtoff_{p}' if kind == 'off' else f'sweep_{h}_{p}'
    if k not in m: return None
    x = m[k]; s = x['avg']; q = 'pf' + h; tp = x['TP']
    return {'c': tp, 'U': s['U'], 'W': s.get('W', 0), 'p': s.get(q + '_p', 0), 'fb': s['fb_sig_frac'],
            'xq': s['xq_full_frac'], 'per': s.get('fb_sig_periods_per_cycle', 0) * tp, 'swhit': s.get(q + '_late', 0),
            'lat': s.get(q + '_lat_list'), 'offpf': s['U'] * tp / s['W'] if s.get('W') else None}

# measured p(fb) curve (t0 add sweep), piecewise linear, through the origin below the lowest point
REF = sorted((v['fb_full_frac'], v['p_hwpf']) for v in SW['t0'].values())
def pcurve(x):
    if x <= REF[0][0]: return REF[0][1] * x / REF[0][0]
    for (x0, y0), (x1, y1) in zip(REF, REF[1:]):
        if x0 <= x <= x1: return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return REF[-1][1]

R = []   # (id, name, value, target, tol)
def law(i, name, v, t, tol):
    R.append((i, name, v, t, tol))
def mean(x): return sum(x) / len(x) if x else None

# ---------- per-point collections
pts = []   # (label, model, truth)
for h in ('t0', 't1'):
    for p in PADS:
        m = mod('add', h, p)
        if m: pts.append((f'{h} add p{p}', m, truth(h, p)))
offpts = [(f't0 off p{p}', mod('off', 't0', p), OFF[p]) for p in (0, 16) if mod('off', 't0', p)]
allp = pts + offpts

# L1 throughput
if allp:
    e = [abs(m['c'] / t['c'] - 1) for _, m, t in allp]
    law('L1a', 'cycles/prefetch, mean |rel err| (t0+t1 add pads 0..96, SMT-off 0/16)', mean(e), 0, 0.05)
    law('L1b', 'cycles/prefetch, max |rel err| (same points)', max(e), 0, 0.12)
# L2 t0/t1 ratio shape
rat = [(p, mod('add', 't0', p), mod('add', 't1', p)) for p in PADS]
rat = [(p, x['c'] / y['c'], truth('t0', p)['c'] / truth('t1', p)['c']) for p, x, y in rat if x and y]
if rat:
    law('L2a', 'c(t0)/c(t1) per pad, mean abs err (measured 1.28 p0, peak 1.72 at p16, 1.05 p96)', mean([abs(x - y) for _, x, y in rat]), 0, 0.08)
    pk = max(rat, key=lambda r: r[1])[0]
    law('L2b', 'pad of the peak of c(t0)/c(t1) (measured 16; 8..24 ok)', pk, 16, 8)
# L3 U
if allp:
    law('L3a', 'U, mean |rel err| (t0+t1 add 0..96, SMT-off)', mean([abs(m['U'] / t['U'] - 1) for _, m, t in allp]), 0, 0.08)
    law('L3b', 'max U over all points (XQ cap; measured max 35.1)', max(m['U'] for _, m, t in allp), 35.0, 1.5)
    t1u = [m['U'] for l, m, t in pts if l in ('t1 add p0', 't1 add p8', 't1 add p16')]
    if t1u: law('L3c', 't1 pads 0..16 XQ-bound: mean U (measured 34.4)', mean(t1u), 34.4, 2.0)
# L4 W flat
if allp:
    law('L4', 'offcore latency W, mean |rel err| (measured 323-342, flat over pads)', mean([abs(m['W'] / t['W'] - 1) for _, m, t in allp if m['W']]), 0, 0.05)
# L5/L6 p and fb vs pad
if allp:
    law('L5', 'p (homeless share), mean abs err', mean([abs(m['p'] - t['p']) for _, m, t in allp]), 0, 0.05)
    law('L6', 'fb_full fraction, mean abs err', mean([abs(m['fb'] - t['fb_full_frac']) for _, m, t in allp]), 0, 0.07)
# L7 universal p(fb) relation inside the model (t0 all pads, t1 pads >= 32 (not XQ-bound), SMT off)
cur = [(m['fb'], m['p']) for l, m, t in allp if not (l.startswith('t1') and int(l.split('p')[-1]) < 32)]
if cur:
    law('L7', 'model points lie on the measured p(fb_full) curve: mean |p - curve(fb)|', mean([abs(y - pcurve(x)) for x, y in cur]), 0, 0.05)
# L8 saturation floor of the direct share
on0, off0, off16, on16 = mod('add', 't0', 0), mod('off', 't0', 0), mod('off', 't0', 16), mod('add', 't0', 16)
if on0: law('L8a', 'p at t0 pad 0 SMT on (0.828)', on0['p'], 0.828, 0.03)
if off0: law('L8b', 'p at t0 pad 0 SMT off (0.831; backlog x1.8 but p unchanged)', off0['p'], 0.831, 0.03)
if off16: law('L8c', 'p at t0 pad 16 SMT off (0.820)', off16['p'], 0.820, 0.04)
if off16 and on16: law('L8d', 'p(SMT off) - p(SMT on) at pad 16 (+0.085)', off16['p'] - on16['p'], 0.085, 0.05)
# L9 fb_full periods
for i, nm, m, tv, tf, c in (('L9a', 'on p0', on0, REP[0]['fb_full_periods'], REP[0]['fb_full_frac'], 11.24),
                            ('L9b', 'off p0', off0, OFF[0]['fb_full_periods'], OFF[0]['fb_full_frac'], 9.86),
                            ('L9c', 'off p16', off16, OFF[16]['fb_full_periods'], OFF[16]['fb_full_frac'], 13.28)):
    if m:
        law(i, f'fb_full periods/prefetch {nm} ({tv:.3f}; ~1-p at saturation)', m['per'], tv, 0.05)
        op = (1 - m['fb']) * m['c'] / m['per'] if m['per'] > 0 else 999
        law(i + "'", f'mean fb_full OFF-window {nm} (measured {(1 - tf) * c / tv:.1f} cycles)', op, 4.0, 3.0)
for i, p in (('L9d', 48), ('L9e', 120)):
    m = mod('add', 't0', p)
    if m: law(i, f'fb_full periods/prefetch on p{p} ({REP[p]["fb_full_periods"]:.3f})', m['per'], REP[p]['fb_full_periods'], 0.09 if p == 48 else 0.025)
# L10 swpf_hit (late replays that hit L2)
for i, nm, m, tv, tol in (('L10a', 'on p0', on0, .257, .07), ('L10b', 'on p48', mod('add', 't0', 48), .013, .02),
                          ('L10c', 'off p0', off0, .467, .10), ('L10d', 'off p16', off16, .137, .06)):
    if m: law(i, f'swpf_hit per prefetch {nm} ({tv})', m['swhit'], tv, tol)
# L11 xq_full
for i, nm, m, tv, tol in (('L11a', 't1 p0', mod('add', 't1', 0), .923, .10), ('L11b', 't1 p8', mod('add', 't1', 8), .902, .12),
                          ('L11c', 't1 p16', mod('add', 't1', 16), .629, .20), ('L11d', 't1 p24', mod('add', 't1', 24), .047, .10),
                          ('L11e', 't0 p0', on0, .158, .15), ('L11f', 'off p0', off0, .740, .20)):
    if m: law(i, f'xq_full {nm} ({tv})', m['xq'], tv, tol)
q = [m['xq'] for l, m, t in pts if (l.startswith('t0') and l != 't0 add p0') or (l.startswith('t1') and int(l.split('p')[-1]) >= 32)]
if q: law('L11g', 'xq_full max over non-XQ-bound points (measured 0.000)', max(q), 0, 0.05)
# L12 add = nop
if M['add'] and M['nop']:
    d = []
    for h in ('t0', 't1'):
        for p in range(0, 57, 8):
            x, y = mod('add', h, p), mod('nop', h, p)
            if x and y: d.append(abs(y['c'] / x['c'] - 1))
    if d: law('L12', 'nop pad = add pad: mean |c_nop/c_add - 1|, pads 0..56 (measured <= 0.007)', mean(d), 0, 0.02)
    d = [abs(mod('nop', h, p)['c'] / truth(h, p, True)['c'] - 1) for h in ('t0', 't1') for p in PADS if mod('nop', h, p)]
    if d: law('L12b', 'nop sweep cycles/prefetch mean |rel err| pads 0..96', mean(d), 0, 0.06)
# L13 SMT on -> off
for i, p, tv in (('L13a', 0, 9.86 / 11.24), ('L13b', 16, 13.28 / 17.09)):
    x, y = mod('add', 't0', p), mod('off', 't0', p)
    if x and y: law(i, f'c(SMT off)/c(SMT on) t0 p{p} ({tv:.3f})', y['c'] / x['c'], tv, 0.05)
# L14 t1 dropped prefetches
m = mod('add', 't1', 0)
if m and m['offpf']: law('L14', 't1 p0 offcore requests per t1 prefetch (0.920: 8 % dropped) [soft]', m['offpf'], 0.920, 0.04)

# L15 PEBS
def lat(t): return sorted(int(x) for x in open(f'{a.logs}/{t}.lat') if x.strip().isdigit())
def st(w):
    n = len(w); return {'mean': sum(w) / n, 'p50': w[n // 2], 'p99': w[int(.99 * n)], 'le8': sum(x <= 8 for x in w) / n}
def tv(x, y):
    hx, hy = collections.Counter(min(v // 25, 27) for v in x), collections.Counter(min(v // 25, 27) for v in y)
    return sum(abs(hx[b] / len(x) - hy[b] / len(y)) for b in range(28)) / 2
PE = [('on t0 p0', 'add', 't0', 0, 'pebs_t0_p0'), ('on t0 p16', 'add', 't0', 16, 'pebs_t0_p16'),
      ('off t0 p0', 'off', 't0', 0, 'pebs_smtoff_t0_p0'), ('off t0 p16', 'off', 't0', 16, 'pebs_smtoff_t0_p16'),
      ('on t1 p0', 'add', 't1', 0, 'pebs_t1_p0'), ('nop t0 p16', 'nop', 't0', 16, 'pebs_nop_t0_p16')]
pebs_rows = []
for nm, kind, h, p, f in PE:
    m = mod(kind, h, p)
    if not m or not m['lat']: continue
    try: w = lat(f)
    except Exception: continue
    x, y = st(sorted(m['lat'])), st(w)
    law(f'L15 {nm}', f'PEBS {nm}: TV distance, 25-cycle bins', tv(sorted(m['lat']), w), 0, 0.15)
    law(f'L15 {nm} le8', f'PEBS {nm}: share <= 8 cycles ({y["le8"]:.3f})', x['le8'], y['le8'], 0.04)
    law(f'L15 {nm} p50', f'PEBS {nm}: p50 rel err ({y["p50"]})', x['p50'] / y['p50'] - 1, 0, 0.25)
    law(f'L15 {nm} p99', f'PEBS {nm}: p99 rel err ({y["p99"]})', x['p99'] / y['p99'] - 1, 0, 0.15)
    if h == 't0': law(f'L16 {nm}', f'model internal: PEBS le8 = 1 - p ({nm})', x['le8'], 1 - m['p'], 0.03)
    pebs_rows.append((nm, x, y))
on0l, off0l = mod('add', 't0', 0), mod('off', 't0', 0)
if on0l and off0l and on0l['lat'] and off0l['lat']:
    r = (st(sorted(off0l['lat']))['p99'] / off0l['c']) / (st(sorted(on0l['lat']))['p99'] / on0l['c'])
    law('L17', 'PEBS window p99/c, SMT off / SMT on at p0 (75.5/44.9 = 1.68; ROB 512 vs 256)', r, 1.68, 0.25)

# ---------- report
if a.v:
    print('per point: label | c model/meas | U | p | fb | xq')
    for l, m, t in allp:
        print(f"  {l:12s} | {m['c']:5.2f} {t['c']:5.2f} | {m['U']:4.1f} {t['U']:4.1f} | {m['p']:.2f} {t['p']:.2f} | {m['fb']:.2f} {t['fb_full_frac']:.2f} | {m['xq']:.2f} {t['xq_full_frac']:.2f}")
    for nm, x, y in pebs_rows:
        print(f"  PEBS {nm:10s} model mean {x['mean']:4.0f} p50 {x['p50']:3d} p99 {x['p99']:3d} le8 {x['le8']:.3f} | meas {y['mean']:4.0f} {y['p50']:3d} {y['p99']:3d} {y['le8']:.3f}")
print(f"{'law':14s} {'value':>8s} {'target':>8s} {'tol':>6s} {'z':>5s}  ok   description")
zs, npass, fam = [], 0, collections.defaultdict(list)
for i, nm, v, t, tol in R:
    z = abs(v - t) / tol; zs.append(min(z, 3)); ok = z <= 1; npass += ok
    fam[re.match(r'L\d+', i).group()].append(min(z, 3))
    print(f"{i:14s} {v:8.3f} {t:8.3f} {tol:6.3f} {z:5.2f}  {'PASS' if ok else 'fail'} {nm}")
FN = {'L1': 'throughput', 'L2': 't0/t1 ratio', 'L3': 'U', 'L4': 'W', 'L5': 'p', 'L6': 'fb_full', 'L7': 'p(fb) curve',
      'L8': 'p floor/SMT', 'L9': 'fb periods', 'L10': 'swpf_hit', 'L11': 'xq_full', 'L12': 'nop pad', 'L13': 'SMT ratio',
      'L14': 't1 drops', 'L15': 'PEBS shape', 'L16': 'PEBS le8=1-p', 'L17': 'PEBS window'}
print('\nper family: mean min(z,3)  (z <= 1 is within tolerance)')
print('  ' + '  '.join(f"{k}:{FN[k]} {mean(v):.2f}" for k, v in fam.items()))
core = [mean(v) for k, v in fam.items() if k not in ('L15', 'L16', 'L17')]
pe = [mean(v) for k, v in fam.items() if k in ('L15', 'L16', 'L17')]
missing = [k for k, v in M.items() if v is None]
print(f"\nSCORE: {npass}/{len(R)} laws pass | CORE (L1-L14, family mean) = {mean(core):.2f} | PEBS (L15-L17) = "
      + (f"{mean(pe):.2f}" if pe else 'n/a (no <pf>_lat_list in model output)')
      + (f"   (missing inputs: {', '.join(missing)})" if missing else ''))
