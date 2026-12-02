"""Simulates every case in data/xmax_ground_truth.json with uiCA and prints model vs measured.
usage (repo root): .venv/bin/python test/compare.py [--set key=value ...] [--lines N] [--only core|mem|sweep] [--hints t0 t1] [--pads ...]
  --set: memsys config overrides (memsys.PRESETS['XMAX_hbm'] keys), e.g. --set nPRQ=12 prqRelease=data
  sweep: the pad sweep (pads 0..120, t0 and t1; ground_truth.json 'pfo_sweep'); not run by default
Kernels/states are generated with scripts/gen.sh into build/xmax/; results go to build/xmax/compare[_TAG].json."""
import json, os, subprocess, sys, argparse
from concurrent.futures import ThreadPoolExecutor
U = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')); B = f'{U}/build/xmax'; os.makedirs(B, exist_ok=True)
ap = argparse.ArgumentParser(); ap.add_argument('--set', nargs='*', default=[]); ap.add_argument('--lines', type=int, default=3000)
ap.add_argument('--only', choices=['core', 'mem', 'sweep', 'smtoff'])
ap.add_argument('--padins', choices=['add', 'nop'], default='add', help='sweep: pad instruction (nop: ground truth pfo_sweep_nop, bw_roi_nop)')
ap.add_argument('--nosmt', action='store_true', help='simulate the SMT-on truth without uiCA -smt (old behaviour)'); ap.add_argument('--hints', nargs='*', default=['t0', 't1'])
ap.add_argument('--pads', nargs='*', type=int)
ap.add_argument('--tag', default='cmp', help='build-file prefix; use a distinct one for runs in parallel'); a = ap.parse_args()
gt = json.load(open(f'{U}/data/xmax_ground_truth.json')); SW = 'pfo_sweep_nop' if a.padins == 'nop' else 'pfo_sweep'
cfg = ', '.join(f'"{k}": {v if v.replace(".", "", 1).lstrip("-").isdigit() or v in ("true", "false") else json.dumps(v)}'
                for k, v in (s.split('=') for s in a.set))

def sim(kind, pad, off, h='t0'):
    tag = f'{a.tag}_{kind}'; env = dict(os.environ, TAG=tag, CFG=cfg)
    if kind == 'sweep' and a.padins == 'nop':
        env['PADINS'] = 'nop'
    if kind == 'core':
        env.update(PFO_MASK='0xff', PFO_SIZE='16384', PFO_WARM='true')
    subprocess.run([f'{U}/scripts/gen.sh', h, str(pad), str(a.lines)], env=env, check=True, capture_output=True)
    k = f'pfo_{h}_p{pad}_{tag}'
    subprocess.run([f'{U}/.venv/bin/python', f'{U}/src/uiCA.py', f'{B}/{k}.o', '-arch', 'EMR', '-alignmentOffset', str(off),
                    '-state', f'{B}/states/{k}.json', '-memJson', f'{B}/{k}.mem.json', '-TPonly']
                   + ([] if kind == 'smtoff' or a.nosmt else ['-smt']), check=True, capture_output=True, cwd=B)
    return json.load(open(f'{B}/{k}.mem.json'))

jobs = []
if a.only == 'smtoff':
    jobs += [('smtoff', int(p), v['alignmentOffset'], 't0') for p, v in gt['pfo_smtoff']['t0'].items()]
elif a.only == 'sweep':
    jobs += [('sweep', int(p), v['alignmentOffset'], h) for h in a.hints for p, v in gt[SW][h].items()
             if a.pads is None or int(p) in a.pads]
elif a.only not in ('mem', 'smtoff'):
    jobs += [('core', int(p), v['alignmentOffset']) for p, v in gt['core_only'].items()]
if a.only not in ('core', 'sweep', 'smtoff'):
    off = {p: v['alignmentOffset'] for p, v in gt['core_only'].items()}
    jobs += [('mem', int(p), off[p]) for p in gt['pfo_t0_misses']]
with ThreadPoolExecutor(os.cpu_count()) as ex:
    res = dict(zip(jobs, ex.map(lambda j: sim(*j), jobs)))
out, errs = {}, []
if a.only == 'sweep':
    for h in a.hints:
        print(f'pad sweep, prefetch{h}: pad | cycles/line | U | p (hwpf share) | fb_full (model: blocked signal, fb_wait) | xq_full | model: stall share, stall s, PRQ mean, k, H_o, late replays (cf. swpf_hit), failed replays per overflow')
        for (k, p, _, hh), m in sorted(res.items(), key=lambda x: x[0][1]):
            if hh != h:
                continue
            g = gt[SW][h][str(p)]; s = m['avg']; q = 'pf' + h
            for x, y in ((m['TP'], g['cycles_per_line']), (s['U'], g['U'])):
                errs.append(abs(x / y - 1))
            print(f"  {p:3d} | {g['cycles_per_line']:5.1f} vs {m['TP']:5.1f} | {g['U']:4.1f} vs {s['U']:4.1f} | {g['p_hwpf']:.2f} vs {s.get(q + '_p', 0):.2f} | "
                  f"{g['fb_full_frac']:.2f} vs {s['fb_sig_frac']:.2f}, {s['fb_wait_frac']:.2f} | {g['xq_full_frac']:.2f} vs {s['xq_full_frac']:.2f} | "
                  f"{s.get(q + '_stall_share', 0):.2f}, {s.get(q + '_s', 0):4.0f}, {s.get('prq_mean', 0):4.1f}, {s.get(q + '_k', 0):4.0f}, {s.get(q + '_H_o', 0):4.0f}, {s.get(q + '_late', 0):.2f}, {s.get(q + '_tries', 0):.1f}")
            out[f'sweep_{h}_{p}'] = m
        rep = gt.get('pfo_t0_replay', {}) if h == 't0' else {}
        if rep:
            print('  replay evidence: pad | fb_full (model: blocked signal) | fb_full_periods per prefetch | mean period (cycles) | swpf_hit (model: late replays)')
            for (k, p, _, hh), m in sorted(res.items(), key=lambda x: x[0][1]):
                if hh != h or str(p) not in rep:
                    continue
                g, s = rep[str(p)], m['avg']; per = s['fb_sig_periods_per_cycle'] * m['TP']
                mper = f"{s['fb_sig_frac'] * m['TP'] / per:5.1f}" if per > 0 else '    -'
                print(f"  {p:3d} | {g['fb_full_frac']:.2f} vs {s['fb_sig_frac']:.2f} | {g['fb_full_periods']:.3f} vs {per:.3f} | "
                      f"{g['fb_full_frac'] * gt[SW][h][str(p)]['cycles_per_line'] / g['fb_full_periods']:5.1f} vs {mper} | "
                      f"{g['swpf_hit']:.3f} vs {s.get('pft0_late', 0):.3f}")
if a.only == 'smtoff':
    print('SMT off (sibling offline, full ROB/LB/SB), t0: pad | cycles/line | U | W | p | fb_full (model: blocked signal) | periods/prefetch | xq_full | swpf_hit (model: late)')
    for (k, p, _, h), m in sorted(res.items(), key=lambda x: x[0][1]):
        g = gt['pfo_smtoff']['t0'][str(p)]; s = m['avg']
        for x, y in ((m['TP'], g['cycles_per_line']), (s['U'], g['U'])):
            errs.append(abs(x / y - 1))
        print(f"  {p:3d} | {g['cycles_per_line']:5.1f} vs {m['TP']:5.1f} | {g['U']:4.1f} vs {s['U']:4.1f} | {g['W']:4.0f} vs {s['W']:4.0f} | {g['p_hwpf']:.2f} vs {s.get('pft0_p', 0):.2f} | "
              f"{g['fb_full_frac']:.2f} vs {s['fb_sig_frac']:.2f} | {g['fb_full_periods']:.3f} vs {s['fb_sig_periods_per_cycle'] * m['TP']:.3f} | {g['xq_full_frac']:.2f} vs {s['xq_full_frac']:.2f} | {g['swpf_hit']:.3f} vs {s.get('pft0_late', 0):.3f}")
        out[f'smtoff_{p}'] = m
if a.only not in ('mem', 'sweep', 'smtoff'):
    print('core only (L1-resident), cycles/line: pad  measured  model  error')
    for (k, p, _), m in res.items():
        if k == 'core':
            g = gt['core_only'][str(p)]['cycles_per_line']; e = m['TP'] / g - 1; errs.append(abs(e))
            print(f'  {p:3d}  {g:6.2f}  {m["TP"]:6.2f}  {e:+.0%}'); out[f'core_{p}'] = m['TP']
if a.only not in ('core', 'sweep', 'smtoff'):
    print('prefetch-only t0 with misses: pad | cycles/line | U | W | p | fb_full (model: fb_wait) | xq_full | model stall share and time, H_d H_o, k')
    for (k, p, _), m in res.items():
        if k == 'mem':
            g = gt['pfo_t0_misses'][str(p)]; s = m['avg']
            for x, y in ((m['TP'], g['cycles_per_line']), (s['U'], g['U'])):
                errs.append(abs(x / y - 1))
            xq = f"{g['xq_full_frac']:.2f}" if 'xq_full_frac' in g else '-'
            print(f"  {p:3d} | {g['cycles_per_line']:5.1f} vs {m['TP']:5.1f} | {g['U']:4.1f} vs {s['U']:4.1f} | {g['W']:4.0f} vs {s['W']:4.0f} | "
                  f"{g['p_hwpf']:.2f} vs {s.get('pft0_p', 0):.2f} | {g['fb_full_frac']:.2f} vs {s['fb_wait_frac']:.2f} | {xq} vs {s['xq_full_frac']:.2f} | "
                  f"stall {s.get('pft0_stall_share', 0):.2f} s {s.get('pft0_s', 0):.0f}, H_d {s.get('pft0_H_d', 0):.0f} H_o {s.get('pft0_H_o', 0):.0f}, k {s.get('pft0_k', 0):.0f}")
            out[f'mem_{p}'] = m
print(f'mean abs error (cycles/line, and U for the miss cases): {sum(errs) / len(errs):.1%}')
json.dump(out, open(f'{B}/compare' + ('' if a.tag == 'cmp' else '_' + a.tag) + '.json', 'w'), indent=1)
