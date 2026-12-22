import csv, sys
rows = list(csv.DictReader(open(sys.argv[1])))
for k in ('mispred', 'nobranch'):
    r = [x for x in rows if x['kernel'] == k]
    X = [float(x['misp_per_iter']) for x in r]; Y = [float(x['cyc_per_iter']) for x in r]
    n = len(X); mx, my = sum(X)/n, sum(Y)/n
    sxx = sum((a-mx)**2 for a in X)
    if sxx < 1e-12: print(f"{k}: cycles/iter {my:.3f} flat (no mispredicts)"); continue
    b = sum((a-mx)*(c-my) for a, c in zip(X, Y)) / sxx
    print(f"{k}: cycles/iter = {my-b*mx:.3f} + {b:.2f} * mispredicts/iter")
