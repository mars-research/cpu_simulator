"""Builds data/xmax_ground_truth.json from the raw perf logs in data/xmax_logs (Xeon Max 9462, 1 thread on 1 core,
HBM, prefetchers off; see reports/DATA.md). Per test: cycles per line and the counters per line / per
cycle used to check the model. Lines = offcore_requests.data_rd (misses) or instructions / (8 + pad) (hot)."""
import json, os
L = os.path.join(os.path.dirname(os.path.abspath(__file__)), '../data/xmax_logs')

def perf(tag):
    v = {}
    for l in open(f'{L}/{tag}.core.perf'):
        f = l.split(',')
        if l[0].isdigit() and len(f) > 2:
            v[f[2]] = float(f[0])
    return v

out = {'_doc': __doc__, 'core_only': {}, 'pfo_t0_misses': {}}
for pad in (0, 8, 16, 24, 32, 48):              # L1-resident prefetch-only t0 loop (BW_HOTLINES=256)
    v = perf(f'fe_t0_p{pad}_hot'); n = v['instructions'] / (8 + pad)
    out['core_only'][pad] = {'log': f'fe_t0_p{pad}_hot', 'alignmentOffset': {0: 48, 8: 48, 16: 16, 24: 8, 32: 32, 48: 24}[pad],
        'cycles_per_line': v['cycles'] / n, 'uops_per_line': v['uops_issued.any'] / n,
        'dsb_uops_per_line': v['idq.dsb_uops'] / n, 'mite_uops_per_line': v['idq.mite_uops'] / n, 'lsd_uops_per_line': v['lsd.uops'] / n}
# prefetch-only t0 over 1 GiB of HBM; occupancy run + hint-path run (same configuration, separate runs)
for pad, occ, hint in ((0, 'pfo_t0_1x1', 'pfohint_t0_1x1'), (16, 'pfo_t0_p16_1x1', 'pfohint_t0_p16_1x1')):
    a, b = perf(occ), perf(hint); n = a['offcore_requests.data_rd']
    out['pfo_t0_misses'][pad] = {'logs': [occ, hint], 'cycles_per_line': a['cycles'] / n,
        'U': a['offcore_requests_outstanding.data_rd'] / a['cycles'], 'W': a['offcore_requests_outstanding.data_rd'] / n,
        'fb_full_frac': a['l1d_pend_miss.fb_full'] / a['cycles'], 'xq_full_frac': a['xq.full_cycles'] / a['cycles'],
        'p_hwpf': b['l2_rqsts.hwpf_miss'] / b['sw_prefetch_access.t0'], 'swpf': b['l2_rqsts.swpf_miss'] / b['sw_prefetch_access.t0'],
        'l1_fills_per_prefetch': b['l1d.replacement'] / b['sw_prefetch_access.t0']}
r = [perf('pend_t0_p48_1x1'), perf('fbfull_t0_p48_1x1')]     # pad 48: two runs (pending / fb_full counter)
n = [x['offcore_requests.data_rd'] for x in r]
out['pfo_t0_misses'][48] = {'logs': ['pend_t0_p48_1x1', 'fbfull_t0_p48_1x1'],
    'cycles_per_line': sum(x['cycles'] / k for x, k in zip(r, n)) / 2,
    'U': sum(x['offcore_requests_outstanding.data_rd'] / x['cycles'] for x in r) / 2,
    'W': sum(x['offcore_requests_outstanding.data_rd'] / k for x, k in zip(r, n)) / 2,
    'fb_full_frac': r[1]['l1d_pend_miss.fb_full'] / r[1]['cycles'],
    'p_hwpf': sum(x['l2_rqsts.hwpf_miss'] / k for x, k in zip(r, n)) / 2,
    'l1d_pend_miss_pending_per_cycle': r[0]['l1d_pend_miss.pending'] / r[0]['cycles']}
# pad sweep (scripts/sweep_pad.sh, bw_roi rebuilt 2026-11-23 with pads 0..120): prefetch-only t0 and t1 over 1 GiB of
# HBM; per point an occupancy run (sw_pfo_*) and a hint-path run (sw_pfohint_*). Loop start offsets from objdump.
OFF = {'t0': {0: 32, 8: 37, 16: 5, 24: 5, 32: 33, 40: 29, 48: 57, 56: 53, 64: 17, 72: 13, 80: 41, 88: 37, 96: 1,
              104: 61, 112: 25, 120: 21},
       't1': {0: 56, 8: 61, 16: 29, 24: 29, 32: 57, 40: 53, 48: 17, 56: 13, 64: 41, 72: 37, 80: 1, 88: 61, 96: 25,
              104: 21, 112: 49, 120: 45}}
out['pfo_sweep'] = {}
for h in ('t0', 't1'):
    sw = 'sw_prefetch_access.t0' if h == 't0' else 'sw_prefetch_access.t1_t2'
    out['pfo_sweep'][h] = {}
    for pad in range(0, 121, 8):
        occ, hint = f'sw_pfo_{h}_p{pad}_1x1', f'sw_pfohint_{h}_p{pad}_1x1'
        a, b = perf(occ), perf(hint); n = a['offcore_requests.data_rd']
        out['pfo_sweep'][h][pad] = {'logs': [occ, hint], 'alignmentOffset': OFF[h][pad], 'cycles_per_line': a['cycles'] / n,
            'U': a['offcore_requests_outstanding.data_rd'] / a['cycles'], 'W': a['offcore_requests_outstanding.data_rd'] / n,
            'fb_full_frac': a['l1d_pend_miss.fb_full'] / a['cycles'], 'xq_full_frac': a['xq.full_cycles'] / a['cycles'],
            'p_hwpf': b['l2_rqsts.hwpf_miss'] / b[sw], 'swpf': b['l2_rqsts.swpf_miss'] / b[sw],
            'l1_fills_per_prefetch': b['l1d.replacement'] / b[sw]}
# replay evidence (2026-11-24, t0 prefetch-only 1x1): swref_* = L2 lookups (references = true misses + replays that
# find the line in L2 = swpf_hit); fbper_* = waiting-for-FB signal (event 0x48/0x2): cycles on, rising edges, cmask=2
out['pfo_t0_replay'] = {}
for pad in (0, 48, 120):
    a, b = perf(f'swref_t0_p{pad}_1x1'), perf(f'fbper_t0_p{pad}_1x1'); n, m = a['sw_prefetch_access.t0'], b['sw_prefetch_access.t0']
    out['pfo_t0_replay'][pad] = {'logs': [f'swref_t0_p{pad}_1x1', f'fbper_t0_p{pad}_1x1'],
        'swpf_hit': a['l2_rqsts.swpf_hit'] / n, 'references': a['l2_rqsts.references'] / n,
        'fb_full_frac': b['l1d_pend_miss.fb_full'] / b['cycles'], 'fb_full_periods': b['l1d_pend_miss.fb_full_periods'] / m,
        'fb_full_ge2_frac': b['fbfull_ge2'] / b['cycles']}
# NOP-pad sweep (2026-11-25, scripts/sweep_pad_nop.sh, bw_roi_nop): -pad N single-byte nops instead of N dependent
# adds (more ROB entries per line without the 4/cycle rename-exec limit of the adds); SMT on as above.
OFFNOP = {'t0': {0: 0, 8: 29, 16: 45, 24: 53, 32: 53, 40: 45, 48: 29, 56: 5, 64: 37, 72: 61, 80: 13, 88: 21, 96: 21,
                 104: 9, 112: 53, 120: 25},
          't1': {0: 60, 8: 25, 16: 41, 24: 49, 32: 49, 40: 41, 48: 25, 56: 1, 64: 33, 72: 57, 80: 9, 88: 17, 96: 17,
                 104: 5, 112: 49, 120: 21}}
out['pfo_sweep_nop'] = {}
for h in ('t0', 't1'):
    sw = 'sw_prefetch_access.t0' if h == 't0' else 'sw_prefetch_access.t1_t2'
    out['pfo_sweep_nop'][h] = {}
    for pad in range(0, 121, 8):
        occ, hint = f'nop_sw_pfo_{h}_p{pad}_1x1', f'nop_sw_pfohint_{h}_p{pad}_1x1'
        a, b = perf(occ), perf(hint); n = a['offcore_requests.data_rd']
        out['pfo_sweep_nop'][h][pad] = {'logs': [occ, hint], 'alignmentOffset': OFFNOP[h][pad], 'cycles_per_line': a['cycles'] / n,
            'U': a['offcore_requests_outstanding.data_rd'] / a['cycles'], 'W': a['offcore_requests_outstanding.data_rd'] / n,
            'fb_full_frac': a['l1d_pend_miss.fb_full'] / a['cycles'], 'xq_full_frac': a['xq.full_cycles'] / a['cycles'],
            'p_hwpf': b['l2_rqsts.hwpf_miss'] / b[sw], 'swpf': b['l2_rqsts.swpf_miss'] / b[sw],
            'l1_fills_per_prefetch': b['l1d.replacement'] / b[sw]}
# SMT off (2026-11-25): sibling hyperthread cpu64 offline, so the core runs one thread with the full ROB/LB/SB
# (topdown.slots_p = 6.0/cycle). All other truth above was measured with the sibling polling (never halted:
# cpu_clk_unhalted.one_thread_active = 0, slots_p = 3.2/cycle), i.e. SMT-partitioned structures -> uiCA -smt.
# PEBS: prefetch dispatch -> completion latency samples (pebs.sh).
def lat(tag):
    w = sorted(int(x) for x in open(f'{L}/{tag}.lat') if x.strip().isdigit()); n = len(w)
    return {'mean': sum(w) / n, 'p50': w[n // 2], 'p90': w[int(.9 * n)], 'p99': w[int(.99 * n)], 'le8': sum(x <= 8 for x in w) / n, 'samples': n}
out['pfo_smtoff'] = {'t0': {}}
for pad in (0, 16):
    a, b = perf(f'smtoff_occ_t0_p{pad}_1x1'), perf(f'smtoff_hint_t0_p{pad}_1x1'); n = a['offcore_requests.data_rd']
    out['pfo_smtoff']['t0'][pad] = {'logs': [f'smtoff_occ_t0_p{pad}_1x1', f'smtoff_hint_t0_p{pad}_1x1', f'pebs_smtoff_t0_p{pad}'],
        'alignmentOffset': OFF['t0'][pad], 'cycles_per_line': a['cycles'] / n,
        'U': a['offcore_requests_outstanding.data_rd'] / a['cycles'], 'W': a['offcore_requests_outstanding.data_rd'] / n,
        'fb_full_frac': a['l1d_pend_miss.fb_full'] / a['cycles'], 'xq_full_frac': a['xq.full_cycles'] / a['cycles'],
        'p_hwpf': b['l2_rqsts.hwpf_miss'] / b['sw_prefetch_access.t0'], 'swpf_hit': b['l2_rqsts.swpf_hit'] / b['sw_prefetch_access.t0'],
        'fb_full_periods': b['l1d_pend_miss.fb_full_periods'] / b['sw_prefetch_access.t0'], 'pebs': lat(f'pebs_smtoff_t0_p{pad}')}
out['pebs_smton'] = {'t0': {0: lat('pebs_t0_p0'), 16: lat('pebs_t0_p16')}}
# more PEBS: nop pad 16 (t0) and t1 (pad 32 was perturbed by another job: treat as weak)
out['pebs_extra'] = {'nop_t0_p16': lat('pebs_nop_t0_p16'), 't1_p0': lat('pebs_t1_p0'), 't1_p32_weak': lat('pebs_t1_p32')}
# t1 PEBS with counters alongside (2026-12-02, scripts/t1_pebs_runs.sh, period 101; DESIGN.md §6.7). Per prefetch
# (sw_prefetch_access.t1_t2). le8 = share served at the first dispatch (all such samples are exactly 5 cycles; the
# next possible weight is 13); offcore = offcore requests per t1 (1 - drop share); swpf + p_hwpf = offcore.
out['pfo_t1_pebs'] = {}
for pad in (0, 8, 16, 24, 32, 40, 48):
    a, b, r = perf(f't1occ_p{pad}'), perf(f't1hint_p{pad}'), perf(f't1ref_p{pad}')
    n, m, o = b['sw_prefetch_access.t1_t2'], r['sw_prefetch_access.t1_t2'], a['offcore_requests.data_rd']
    out['pfo_t1_pebs'][pad] = {'logs': [f't1occ_p{pad}', f't1hint_p{pad}', f't1ref_p{pad}', f't1pebs_p{pad}'],
        'alignmentOffset': OFF['t1'][pad], 'cycles_per_prefetch': b['cycles'] / n,
        'offcore_per_prefetch': r['offcore_requests.data_rd'] / m,
        'U': a['offcore_requests_outstanding.data_rd'] / a['cycles'], 'W': a['offcore_requests_outstanding.data_rd'] / o,
        'fb_full_frac': a['l1d_pend_miss.fb_full'] / a['cycles'], 'xq_full_frac': a['xq.full_cycles'] / a['cycles'],
        'p_hwpf': b['l2_rqsts.hwpf_miss'] / n, 'swpf': b['l2_rqsts.swpf_miss'] / n, 'swpf_hit': r['l2_rqsts.swpf_hit'] / m,
        'fb_full_periods': r['l1d_pend_miss.fb_full_periods'] / m, 'pebs': lat(f't1pebs_p{pad}')}

# Core-side facts at pad 0 (t0, add pad) and constants the model takes from documentation; see
# reports/DESIGN.md section 1. Per line = per offcore_requests.data_rd (one per t0 at these pads).
facts = {}
v = perf('issue_t0_p0_1x1'); s = v['topdown.slots_p']                 # SMT on (sibling polling), no multiplexing
facts['topdown_p0_smton'] = {'log': 'issue_t0_p0_1x1', 'slots_per_cycle': s / v['cycles'],
    'backend_bound': v['topdown.backend_bound_slots'] / s, 'bad_spec': v['topdown.bad_spec_slots'] / s,
    'retiring': v['uops_retired.slots'] / s, 'frontend_bound': v['idq_bubbles.core'] / s,
    '_note': 'four categories from one run; they sum to ~1 with retired (not issued) uops'}
c = perf('issC_t0_p0_1x1'); r = perf('rob_t0_p0_1x1')
facts['stall_fracs_p0_smton'] = {'logs': ['issC_t0_p0_1x1', 'rob_t0_p0_1x1'],
    'rs_empty': c['rs.empty'] / c['cycles'], 'no_retire_cycles': c['uops_retired.stalls'] / c['cycles'],
    'issue_stall': r['issue_stall'] / r['cycles'], 'sb_stall': r['resource_stalls.sb'] / r['cycles'],
    'fb_full': r['l1d_pend_miss.fb_full'] / r['cycles']}
for k, tag in (('smton', 'smton_x_p0'), ('smtoff', 'smtoff_x_t0_p0_1x1'), ('smtoff_p16', 'smtoff_x_t0_p16_1x1')):
    v = perf(tag); n = v['instructions'] / (8 + (16 if 'p16' in k else 0))
    facts[f'smt_{k}'] = {'log': tag, 'slots_per_cycle': v['topdown.slots_p'] / v['cycles'],
        'one_thread_active_frac': v['cpu_clk_unhalted.one_thread_active'] / v['cycles'],
        'uops_issued_per_line': v['uops_issued.any'] / n, 'uop_dropping_per_line': v['int_misc.uop_dropping'] / n,
        'cycles_per_line_this_run': v['cycles'] / n}
v = perf('issB_t0_p0_1x1'); facts['uops_retired_per_line_p0'] = v['uops_retired.slots'] / (v['instructions'] / 8)   # 8 instructions per line
facts['load_port_uops_per_t0'] = {}
for pad in (0, 16, 48):
    v = perf(f'disp_t0_p{pad}_1x1')
    facts['load_port_uops_per_t0'][pad] = {'log': f'disp_t0_p{pad}_1x1',
        'port_2_3_10_per_t0': v['uops_dispatched.port_2_3_10'] / v['sw_prefetch_access.t0'],
        'offcore_per_t0': v['offcore_requests.data_rd'] / v['sw_prefetch_access.t0']}
# t1: share of prefetcht1 that produce an offcore request (the rest are dropped); the sweep truth is per request
facts['t1_offcore_per_prefetch'] = {}
for pad in (0, 8, 16, 32):
    x, y = perf(f'sw_pfo_t1_p{pad}_1x1'), perf(f'sw_pfohint_t1_p{pad}_1x1')
    facts['t1_offcore_per_prefetch'][pad] = (x['offcore_requests.data_rd'] / x['cycles']) / (y['sw_prefetch_access.t1_t2'] / y['cycles'])
# in-flight window in lines = PEBS p99 / cycles per line (the ROB sets it)
cpl = lambda d: d['cycles_per_line']
facts['pebs_window_lines'] = {
    'smton_p0': out['pebs_smton']['t0'][0]['p99'] / cpl(out['pfo_sweep']['t0'][0]),
    'smton_p16': out['pebs_smton']['t0'][16]['p99'] / cpl(out['pfo_sweep']['t0'][16]),
    'smtoff_p0': out['pfo_smtoff']['t0'][0]['pebs']['p99'] / cpl(out['pfo_smtoff']['t0'][0]),
    'smtoff_p16': out['pfo_smtoff']['t0'][16]['pebs']['p99'] / cpl(out['pfo_smtoff']['t0'][16]),
    'nop_p16': out['pebs_extra']['nop_t0_p16']['p99'] / cpl(out['pfo_sweep_nop']['t0'][16])}
facts['_structures'] = {'_source': 'Golden Cove / Sapphire Rapids public figures (Intel opt. manual, Chips and Cheese); '
                        'halved per thread while the sibling is active (measured: one_thread_active = 0, window ratio)',
    'ROB': 512, 'load_buffer': 192, 'store_buffer': 114, 'IDQ': 144, 'L1_fill_buffers': 16, 'smt_on_divisor': 2}
out['facts'] = facts
json.dump(out, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '../data/xmax_ground_truth.json'), 'w'), indent=1)
print(json.dumps({k: {p: round(v['cycles_per_line'], 2) for p, v in d.items()} for k, d in out.items() if k not in ('_doc', 'pfo_sweep', 'pfo_t0_replay', 'pfo_smtoff', 'pebs_smton', 'pfo_sweep_nop', 'pebs_extra', 'pfo_t1_pebs', 'facts')}))
print(json.dumps({h: {p: round(v['cycles_per_line'], 1) for p, v in d.items()} for h, d in out['pfo_sweep'].items()}))
