"""Schematic of the uiCA core + memsys.py model (prqMode='replay'), hardware-block style."""
import os, sys
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Polygon, Rectangle

CORE, MEM, Q, DEC, CNT = '#dbe8f6', '#fbe9d6', '#ffffff', '#eeeeee', '#2e7d32'
fig = plt.figure(figsize=(24, 14)); ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 120); ax.set_ylim(0, 70); ax.axis('off')

def region(x, y, w, h, c, label):
    ax.add_patch(Rectangle((x, y), w, h, fc=c, ec='#555', lw=1.5, zorder=0))
    ax.text(x + 0.8, y + h - 1.2, label, fontsize=13, weight='bold', va='top', color='#333')

def box(x, y, w, h, title, body='', fc=Q, ec='#222', lw=1.6, mono=True):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle='round,pad=0.15,rounding_size=0.6', fc=fc, ec=ec, lw=lw, zorder=2))
    ax.text(x + w / 2, y + h - 0.7, title, ha='center', va='top', fontsize=11, weight='bold', zorder=3)
    if body:
        ax.text(x + 0.7, y + h - 2.6, body, ha='left', va='top', fontsize=8.6, family='monospace' if mono else None, zorder=3, linespacing=1.35)

def queue(x, y, w, h, title, body, n=8):
    box(x, y, w, h, title, body)
    for i in range(1, n):                                  # slot ticks along the bottom: "this is a buffer"
        xx = x + w * i / n
        ax.plot([xx, xx], [y, y + 0.9], color='#888', lw=0.8, zorder=3)

def diamond(cx, cy, w, h, text):
    ax.add_patch(Polygon([(cx - w / 2, cy), (cx, cy + h / 2), (cx + w / 2, cy), (cx, cy - h / 2)], fc=DEC, ec='#222', lw=1.5, zorder=2))
    ax.text(cx, cy, text, ha='center', va='center', fontsize=10, weight='bold', zorder=3)

def wire(pts, label='', lpos=None, color='#111', ls='-', lw=1.6, lcolor=None, fs=8.5, ha='left'):
    xs, ys = zip(*pts)
    ax.plot(xs[:-1] + (xs[-1],), ys, color=color, ls=ls, lw=lw, zorder=1.5)
    ax.annotate('', xy=pts[-1], xytext=pts[-2], arrowprops=dict(arrowstyle='-|>', color=color, lw=lw, mutation_scale=16), zorder=4)
    if label:
        lx, ly = lpos or ((xs[0] + xs[1]) / 2, (ys[0] + ys[1]) / 2)
        ax.text(lx, ly, label, fontsize=fs, color=lcolor or color, ha=ha, va='center', zorder=5,
                bbox=dict(fc='white', ec='none', alpha=0.85, pad=0.5))

def counter(x, y, text):
    ax.text(x, y, text, fontsize=8.5, color=CNT, style='italic', ha='left', va='center', zorder=5,
            bbox=dict(fc='#eef7ee', ec=CNT, lw=0.8, boxstyle='round,pad=0.3'))

ax.text(60, 69, 'uiCA core + memsys.py memory model  (Xeon Max 9462, preset XMAX_hbm, prqMode = replay; uiCA -smt for SMT on)',
        ha='center', va='top', fontsize=16, weight='bold')
ax.text(60, 66.6, 'every cycle (uiCA.py main loop):  memSys.tick(clock) [FB releases -> _replay, L2 arrivals, XQ departures, PRQ admits]'
        '  ->  core cycle [front end -> allocate -> dispatch -> access(); retire]  ->  memSys.endCycle(clock) [statistics sample]',
        ha='center', va='top', fontsize=10, family='monospace')

region(1, 1.5, 44, 63, CORE, 'CORE   uiCA.py  (arch EMR = Golden Cove; -smt: sibling active ->\n          ROB, LB, SB, IDQ statically halved)')
region(46, 1.5, 73, 63, MEM, 'MEMORY SUBSYSTEM   memsys.py : class MemSystem')

# ---------------- core ----------------
box(3, 50, 18, 10, 'Front end: DSB', '6 uops/cycle\ntaken branch ends the cycle\nLSD off (all uops from DSB)')
queue(24, 50, 18, 10, 'IDQ  72 | 144', 'in-order uop queue\nwaits here while\nallocate is stalled')
wire([(21, 55), (24, 55)])
box(3, 36.5, 39, 10.5, 'Rename / Allocate  (in order)',
    '6 uops/cycle; each uop needs a ROB entry, an RS entry,\nand (loads, prefetches) a load-buffer entry -> else stall\n'
    'add reg,imm executed here: 4/cycle (renameExecWidth)')
wire([(33, 50), (33, 47)])
queue(3, 4, 11, 29, 'ROB\n256 | 512', '\nSMT on|off\n\nretire in\norder,\n8 uops/cyc\n\na uop retires\nonly when\ncomplete:\nprefetch =\nReq.resolved\n(done time\nknown)', n=4)
box(17, 25, 14, 8.5, 'RS / scheduler (205)', 'dispatch when inputs\nready, oldest first;\nentry freed at dispatch')
box(33.5, 25, 9.5, 8.5, 'Load ports', 'ports 2,3,11\n1 uop/port\nper cycle')
queue(17, 4, 26, 17, 'Load buffer  96 | 192', '(SMT on | off; store buffer 57 | 114)\n\ndispatched loads / prefetches\nwait here until their Req is\nresolved (processPendingUops)\n\nin replay mode the homeless\n(blocked) entries are kept in\nMemSystem.blocked  -> see below')
wire([(8.5, 36.5), (8.5, 33.15)], 'alloc', (9, 35), fs=8)
wire([(24, 36.5), (24, 33.6)], 'alloc', (24.5, 35), fs=8)
wire([(15.5, 36.5), (15.5, 17), (17, 17)], 'alloc\n(loads)', (14.4, 23), fs=8)
wire([(31, 29), (33.5, 29)])

# ---------------- memory ----------------
box(48, 26, 17, 11.5, 'access(uop, t)', 'line in flight -> merge (FB)\nL1 hit  -> done t+1\nt1/t2: L1|L2 hit -> done\nelse -> _miss()')
wire([(43, 29), (48, 29)], 'access()', (45.3, 30.4), fs=9, ha='center')
diamond(72, 31.5, 10, 7, 'FB free?')
wire([(65, 31.5), (67, 31.5)])

box(78.5, 42, 20, 16, 'Fill buffers  x16   (self.fb)',
    '_direct: FB granted at t\n\nt0 / ld: held until data in L1\n  l1Data = max(l2Data, grant)\n          + l2ToL1 (11)\nt1/t2:  held until data in L2\n\nprefetch done = grant + 1')
for i in range(1, 16):
    xx = 78.5 + 20 * i / 16
    ax.plot([xx, xx], [42, 43], color='#888', lw=0.8, zorder=3)
wire([(72, 35), (72, 50), (78.5, 50)], 'yes', (72.5, 40), fs=9)
counter(57, 45.5, 'direct -> l2_rqsts.swpf_miss')

diamond(72, 20.5, 10, 7, 'PRQ free?')
wire([(72, 28), (72, 24)], 'no', (72.5, 26), fs=9)
box(79, 16.5, 16, 9, 'PRQ  x16  (address only)', '_overflow: sent to L2 as a\nHW prefetch, no FB yet\nfreed when the L2 takes it\n(_picked: L2 hit / XQ entry)')
wire([(77, 20.5), (79, 20.5)], 'yes', (77, 22), fs=9)
counter(78.5, 27.5, 'overflow -> l2_rqsts.hwpf_miss  (p = share)')

box(49, 15.5, 14.5, 8.5, 'stalled  (deque)', 'FB+PRQ full: not sent\n-> PRQ when one frees\n-> or FB via _replay\n   (after all blocked)')
wire([(67, 20.5), (63.5, 20.5)], 'no', (64.5, 22), fs=9)

box(48, 4, 17, 8.5, 'blocked = homeless', 'MemSystem.blocked\nheap in program order\n(core load-buffer state)\nuop not complete')
wire([(82, 16.5), (82, 14), (56.5, 14), (56.5, 12.6)], 'overflowed uop -> blocked', (58, 15.2), fs=8.5)
counter(48, 2.7, 'l1d_pend_miss.fb_full = cycles with >= 1 homeless (incl. replaying)')

box(68, 4, 26, 8.5, '_replay   (on every FB release)', 'pop the oldest blocked uop; it reaches\nthe FB replayDelay (rp = 2) cycles later\nFB free -> granted     else -> blocked again\nrace: a new miss reaching the FB inside the\nrp window takes the freed FB first')
wire([(65, 8.25), (68, 8.25)])
wire([(94, 10), (97, 10), (97, 42)], 'FB free:\ngrant', (97.3, 30), fs=8.5)
counter(101, 5.9, 'replay finds line in L2 -> l2_rqsts.swpf_hit')

queue(101, 44, 16.5, 7, 'to-L2 pipe', '+ l2Pipe (11) cycles', n=5)
wire([(98.5, 52), (100, 52), (100, 48), (101, 48)])
wire([(95, 20.5), (99.4, 20.5), (99.4, 46), (101, 46)])
box(101, 31, 16.5, 9.5, 'L2  2 MiB 16-way LRU', 'hit  -> data in L2 now\nmiss -> xqWait (FIFO),\n        in order\nvictims -> LLC 112 MiB')
wire([(109, 44), (109, 40.5)])
queue(101, 13, 16.5, 13.5, 'XQ  x36  (offcore)', 'entry held until data\nis back in L2:\n memLat 325 (+- jitter)\n LLC hit: llcLat 73\n\nlast-level miss queue', n=6)
wire([(106, 31), (106, 26.5)], 'miss', (106.4, 28.7), fs=9)
wire([(114, 26.5), (114, 31)], 'data back\n(l2Data)', (111.3, 28.7), fs=8.5)
counter(101, 10.5, 'offcore_requests_outstanding -> U = lambda*W')
counter(101, 8.2, 'xq.full_cycles')
wire([(101, 35), (88, 35), (88, 42)], 'data -> L1 (+l2ToL1 11):\nL1 insert, then FB freed', (88.6, 38.4), fs=8.5)
counter(73.5, 38.6, 't0 fill -> l1d.replacement')

# completion back to the core
wire([(78.5, 56), (44, 56), (44, 15), (43, 15)], 'Req.resolved  ->  uop complete (prefetch: FB grant + 1)', (51, 57.3), color='#1a5fb4', ls='--', fs=9)

# legend
lx, ly = 3, 63.0
for c, t in ((CORE, 'core block'), (Q, 'buffer / queue (ticks = entries)'), (DEC, 'decision')):
    pass
ax.text(56, 61.5, 'legend:  boxes with tick marks = buffers (capacity in title)   diamonds = per-request decision   '
        'green = hardware counter it maps to   blue dashed = completion back to the core', fontsize=9, color='#333')

out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'reports', 'model_schematic.png')
fig.savefig(out, dpi=110)
print(out)
