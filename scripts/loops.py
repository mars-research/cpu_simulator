#!/usr/bin/env python3
"""Find the prefetch-only loops (PFO_LOOP_T0 / T1) in a built bw_roi / bw_roi_nop and print, per hint and pad, the
loop start address and its offset in a 64-byte line (= uiCA -alignmentOffset, the `alignmentOffset` column of the
ground truth).  usage: loops.py [binary=build/bw_roi] [--asm] [--check]
  --asm: also print each loop, as in bw_roi_loops.s
  --check: compare the offsets with the ground truth's (make_truth.py OFF, or OFFNOP for a *_nop binary); exit 1 on
           any difference (scripts/build_native.sh runs this)

Why: the layout depends on the compiler. The truth in data/xmax_ground_truth.json was measured with a binary built in
DRAMHiT's nix shell (bw_roi_loops.s: pad-0 t0 loop at 0x407e30, offset 48); a rebuild with another gcc (e.g.
Ubuntu's PIE-by-default gcc 13) places the loops elsewhere. New runs must use the offsets of the binary they ran.
A loop = a backward `jne` whose body has exactly one prefetcht0/t1 and a crc32; pad = adds of 1 (or nops) in it.
"""
import os, re, subprocess, sys

binary = next((a for a in sys.argv[1:] if not a.startswith('-')), os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'build', 'bw_roi'))
dis = subprocess.run(['objdump', '-d', '--no-show-raw-insn', binary], capture_output=True, text=True, check=True).stdout
ins = []
for l in dis.splitlines():
    m = re.match(r'\s+([0-9a-f]+):\s+(\S+)\s*(.*)', l)
    if m:
        ins.append((int(m.group(1), 16), m.group(2), m.group(3).split('<')[0].strip()))
addr = {a: i for i, (a, _, _) in enumerate(ins)}
found = []
for j, (a, op, arg) in enumerate(ins):
    if op != 'jne' or not re.fullmatch(r'[0-9a-f]+', arg):
        continue
    t = int(arg, 16)
    if t >= a or t not in addr:
        continue
    body = ins[addr[t]:j + 1]
    pf = [o for _, o, _ in body if o in ('prefetcht0', 'prefetcht1')]
    if len(pf) != 1 or not any(o == 'crc32' for _, o, _ in body):
        continue
    pad = sum(1 for _, o, r in body if (o == 'add' and r.startswith('$0x1,')) or o == 'nop')
    mem = sum(1 for _, o, r in body if '(' in r and not o.startswith(('prefetch', 'lea', 'nop')))
    found.append((pf[0][-2:], pad, t, body, mem))
# Several kernels share the prefetch idiom; the PFO loops are the ones with pad > 0 or, at pad 0, the 8-instruction
# loop (mov, crc32, and, shl, inc, prefetch, cmp, jne). Loops with other memory operands are flagged: gcc 13 spills
# the buffer pointer / loop bound at pads >= 96 (two extra loads per line), which the measured binary did not do.
for h, pad, t, body, mem in sorted(found, key=lambda x: (x[0], x[1], x[2])):
    note = f'  !! {mem} extra memory operand(s) per iteration' if mem else ''
    if pad == 0 and len(body) != 8:
        note += '  (not a PFO loop: another kernel with the same idiom)'
    print(f'pfo_{h} pad {pad:3d}: 0x{t:x}..0x{body[-1][0]:x}, start offset {t % 64}{note}')
    if '--asm' in sys.argv:
        for a, o, r in body:
            print(f'  {a:x}:\t{o:<7}{r}')

if '--check' in sys.argv:
    import os
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'make_truth.py')).read()
    name = 'OFFNOP' if binary.endswith('_nop') else 'OFF'
    i = src.index(name + ' = '); ns = {}; exec(src[i:src.index('}}', i) + 2], ns)
    got = {(h, pad): t % 64 for h, pad, t, body, mem in found if not mem and (pad or len(body) == 8)}
    bad = [(h, p, got.get((h, p)), o) for h in ns[name] for p, o in ns[name][h].items() if got.get((h, p)) != o]
    n = sum(len(v) for v in ns[name].values())
    print(f'{binary}: {n - len(bad)} / {n} loop offsets match make_truth.py {name}', file=sys.stderr)
    for h, p, g, o in bad:
        print(f'  pfo_{h} pad {p}: offset {g}, truth {o}', file=sys.stderr)
    sys.exit(1 if bad else 0)
