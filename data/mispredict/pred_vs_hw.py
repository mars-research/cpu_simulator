# Mispredicts/iter of the uiCA predictors on mispred.s's branch stream (jnz on the byte, then the loop jne),
# for the same byte files as the emulation states, vs the hardware (results.csv: the slice replayed 4000x).
# Reported for the 1st pass (what a uiCA emulation sees) and for pass 20 (after repeated replays, like the hardware).
import csv, sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../../src'))
import branchpred
here = os.path.dirname(os.path.abspath(__file__))
hw = {r['p']: float(r['misp_per_iter']) for r in csv.DictReader(open(f'{here}/results.csv')) if r['kernel'] == 'mispred'}
PASSES = 20
print(f"{'p':>5} {'hw':>7} | " + ' | '.join(f'{k:>7} 1st {k:>7} #{PASSES}' for k in ('bimodal', 'gshare', 'tage')))
for p in ('0.01', '0.05', '0.1', '0.2', '0.3', '0.5'):
    bits = open(f'{here}/bytes_p{p}.bin', 'rb').read()
    n, cols = len(bits), []
    for k in ('bimodal', 'gshare', 'tage'):
        P, per = branchpred.Predictor(k), []
        for _ in range(PASSES):
            m0 = P.miss
            for i, b in enumerate(bits):
                P.step(0x400008, bool(b))               # jnz 2f
                P.step(0x400018, i != n - 1)            # jne 1b (loop back-edge)
            per.append((P.miss - m0) / n)
        cols.append(f'{per[0]:11.4f} {per[-1]:11.4f}')
    print(f'{p:>5} {hw.get(p, float("nan")):7.4f} | ' + ' | '.join(cols))
