"""Memory-system model for uiCA (execution-driven mode, -state): L1 fill buffers (FB), L2, the L2's queue to the
uncore (XQ) and memory, advanced cycle by cycle next to the core model.

Every load uop (software prefetches are load uops without an output) that the scheduler dispatches calls
access(); the returned Req is resolved later, once the model knows when the uop finishes (prefetch) or when its
data is ready (load). Until then the core keeps the uop in flight (ROB, load buffer). uiCA calls tick(clock) at
the start and endCycle(clock) at the end of every cycle.

Request path of an L1 miss (times in core cycles):

    dispatch t -- FB free? --yes--> takes an FB ("direct"; cf. l2_rqsts.swpf_miss / a demand miss)
         |                          the request reaches the L2 at t + l2Pipe
         no
         +--> free prefetch-request-queue entry (PRQ, nPRQ; address only, no data: "homeless" requests)?
         |    --yes--> takes it; the request goes out without an FB ("overflow"; sent as an L2 hardware
         |    prefetch, cf. l2_rqsts.hwpf_miss), reaches the L2 at t + l2Pipe; the request takes an FB later
         |    (FIFO with the other homeless ones); the prefetch uop completes at that FB grant (ovfComplete
         |    'fb') or right away ('prq')
         +--no--> "stall": nothing is sent and the uop does not complete (the ROB cannot retire past it);
              stalled misses wait in order and are admitted as soon as an FB (-> direct) or a PRQ entry
              (-> overflow) frees, whichever comes first
    PRQ release (prqRelease): 'grant' = when the request gets its FB (homeless until then; patent claims 7/17);
              'data' = when its line is handed to an FB (it has its FB and the data is in L2).
    Sources: Qualcomm patent US9934149 ("Prefetch mechanism for servicing demand miss": a miss without a free FB
    goes to L2 at once from a PRQ that holds addresses only, and takes an FB when one frees; not Intel's design);
    Intel's E-core (Gracemont) prefetch MSR has an "L1_HOMELESS_THRESHOLD". What happens when both FBs and
    PRQ are full is not in the patent (assumed: stall).
    A stalled uop was dispatched once (measured: 1.01-1.02 load-port uops per prefetcht0) and waits in its load
    buffer / ROB entry, not in the scheduler.
    at the L2: hit -> data in L2 at once; miss -> needs an XQ entry (nXQ), waits in order while all are taken
              (an overflowed prefetcht1/t2 that finds the XQ full is dropped instead, if dropT2OnXQFull);
              the entry is held until the data is back in L2: llcLat (LLC hit) or memLat (memory) later
    data in L1 = max(data in L2, FB grant) + l2ToL1   (ld, t0 only; prefetcht1/t2 fill only the L2)

FB hold (release time):
    direct    ld/t0: until the data is in L1.   t1/t2: until the data is in L2 (t2DirectHold = 'l2') or a fixed
              number of cycles after the grant.
    overflow  ld/t0: until the data is in L1 (>= grant + l2ToL1).   t1/t2: t2OverflowHold cycles after the grant.
FB arbitration (fbArb): 'old' = waiting requests take free FBs first (oldest first), at the start of a cycle;
    'new' = requests dispatched in a cycle take free FBs first, waiting ones get what is left at its end.
Uop completion: a prefetch completes 1 cycle after it takes an FB (or its PRQ entry, ovfComplete 'prq'); a load when its data is in
    L1. An access to a line already in flight merges with it (level FB).

Statistics (summary): per kind (ld, pft0, pft1, ...): p = overflow share of its misses, H_d / H_o = FB hold of
direct / overflowed misses, H = mean hold, k = time an overflowed request waits for its FB after taking its PRQ entry,
stall_share / s = share of misses that stalled and their mean stall; per cycle: fb_full (all FBs taken), fb_wait
(some request waiting for an FB or stalled; cf. l1d_pend_miss.fb_full), prq_mean / prq_full, xq_full (all XQ entries taken; cf.
xq.full_cycles), U = mean L2 misses outstanding from their XQ entry (offcore request) until the data is back (cf.
offcore_requests_outstanding.data_rd), W = their mean time.
Caches are set-associative LRU; the LLC is non-inclusive (L2 victims go to the LLC). Stores are not modelled.
"""
import heapq, random
from collections import OrderedDict, deque

LINE = 64

PRESETS = {
   # Xeon Max 9462 (Sapphire Rapids + HBM), one thread on one core, data on HBM node 2, core 2.69 GHz.
   # Golden Cove: L1D 48 KiB 12-way, 16 FBs; L2 2 MiB 16-way; LLC 112.5 MiB per socket.
   # memLat: measured W (offcore_requests_outstanding.data_rd / offcore_requests.data_rd) at 1 core, ~121 ns.
   'XMAX_hbm': {
      'L1Size': 48 << 10, 'L1Assoc': 12, 'L1Lat': 5,
      'L2Size': 2 << 20, 'L2Assoc': 16,
      'LLCSize': 112 << 20, 'LLCAssoc': 15, 'llcLat': 73,
      'memLat': 325,
      'memLatDist': 'uniform', # 'uniform' (memLat +- memLatJitter) | 'gamma' (memLatMin + gamma: mean memLat, sd memLatSd)
      'memLatMin': 270, 'memLatSd': 50,
      'memLatJitter': 0,       # memory latency drawn uniformly from memLat +- memLatJitter per request (seeded: seed)
      'seed': 1,
      'l2Pipe': 11,            # L1 miss -> request at the L2
      'l2ToL1': 11,            # data in L2 -> data in L1
      'nFB': 16,
      'nXQ': 36,               # L2 misses outstanding per core (prefetch-only t1 saturates at ~35, xq.full 92 %)
      'fbArb': 'old',
      'nPRQ': 16,              # PRQ entries (overflowed requests); fitted
      'prqRelease': 'grant',   # 'grant' | 'data'
      'prqMode': 'claim7',     # 'claim7': PRQ entry held until the request gets its FB (homeless FIFO in the core);
                               # 'claim6': entry freed when the L2 picks the request up (L2 hit or XQ entry); the
                               # L2 tracks t0 lines and asks for an FB when the data is in L2 (L2 -> L1 fill); the
                               # prefetch uop completes when it takes its PRQ entry;
                               # 'replay' (R): entry freed when the L2 picks the request up; the uop waits in the
                               # core (FIFO with the other homeless ones) and is replayed into the next free FB, which
                               # it holds until the line is in L1 (t0) / for t2OverflowHold (t1); the replay looks
                               # up L2: a hit if the data is already there (cf. l2_rqsts.swpf_hit), else it merges
                               # with the miss in flight (counted nowhere; cf. l2_rqsts.references)
      'replayDelay': 4,        # 'replay': cycles from an FB freeing to the replayed uop reaching the FB (wake, pick,
                               # load pipeline); a new miss that reaches the FB in that window takes the FB first
      'ovfComplete': 'fb',     # an overflowed prefetch uop completes at its FB grant ('fb'; PEBS: t0 median
                               # 218 cycles dispatch -> completion at pad 0) or when it takes its PRQ entry ('prq')
      't2DirectHold': 'l2',
      't2OverflowHold': 1,
      'dropT2OnXQFull': True,
      'xqWaitMax': -1,         # >= 0: L2 miss queue in front of the XQ holds this many requests; a t1 arriving when it
                               # is full is dropped (t0 waits). -1: unbounded
      'dropT2Direct': True,
      'fbidT1Win': 0,          # H1: a freed FB whose tagged head is a t1 is first offered to new misses this many cycles
      't1Homeless': 'fb',      # 'fb': a homeless t1 waits for an FB grant (holds it t2OverflowHold) | 'l2q' (H2): it never
                               # takes an FB; its uop completes when it gets an XQ entry or hits L2, or is dropped
      't1Global': False,       # B: a homeless t1 carries no FB ID; it takes any freed FB nobody is tagged to (oldest
                               # first, after fbidT1Win idle cycles), competing with the t0 steal by program order
      't1Pick': 'oldest',      # B: which waiting t1 takes an FB: 'oldest' | 'random' | 'index' (lowest load-buffer slot)
      't1LB': 96,              # load-buffer slots per thread for t1Pick=index (192, halved with SMT)
      't1DirectDone': 'issue', # A: 'issue' (a direct t1 completes 1 cycle after its FB grant) | 'accept' (when the L2
                               # takes its request: L2 hit, a place in the L2 miss queue (xqWaitMax) or an XQ entry)
      't2OvfHoldTo': 'fixed',  # 'fixed': a granted homeless t1 holds its FB t2OverflowHold cycles | 'xq': until the L2
                               # takes its request (XQ entry, L2 hit or drop), then t2OverflowHold more
      'dropFree': True,        # a dropped homeless t1 leaves its FB queue and completes at once; False: its uop still
                               # waits for an FB grant (then holds it t2OverflowHold cycles), as before the drop    # xqWaitMax: also drop a t1 that holds an FB (direct), else only homeless t1
      # --- 'fbid' (prqMode=fbid; settings in FBID below). A miss that finds a free FB takes it (direct). Otherwise it
      # is sent to the L2 at once without an FB ("homeless", counted as an L2 HW prefetch, l2_rqsts.hwpf_miss) and
      # its uop waits (one dispatch; the uop completes at its FB grant). The request carries the ID of a busy FB
      # (the oldest-allocated busy FB no other request carries yet, else a random busy one; fbidBind=False: no ID,
      # one FIFO). An FB that frees is first offered to new misses (the L1 miss pipeline) for fbidWindow cycles; if
      # none takes it, it goes to the first request carrying its ID; an FB no request points to goes to the oldest
      # homeless request after fbidIdle cycles. The
      # granted request looks up the L2 again (l2Pipe; a hit if its data is there: l2_rqsts.swpf_hit) and holds the
      # FB until its line is in L1 (t0) / t2OverflowHold cycles (t1). homelessMax > 0: the window applies only while
      # at least homelessMax FBs are held by homeless requests (below that, the FB is handed over at once).
      'fbidWindow': 2,
      'fbidIdle': 16,          # an FB that nobody's ID points to and no new miss took for this many cycles goes to the
                               # oldest homeless request
      'fbidBind': True,
      'fbidQueue': 'perfb',    # 'perfb' (a queue per FB ID) | 'global' (one queue, oldest homeless first)
      'fbidReady': -1,         # >= 0: below the threshold too, a freed FB is offered to new misses for
                               # fbidWindow cycles unless its tagged request's data is in L2 within fbidReady cycles
      'fbidPress': -1,         # >= 0: while fewer than this many homeless requests wait, a tagged request
                               # gets a freed FB only once its data is in L2 (push); new misses may take it before
      'fbidT1Ready': True,     # 'simple': a homeless t1 counts as ready (needs no data to take its FB)
      'fbidReadyFirst': True,  # 'simple': a ready request (line in L2) takes a free FB at once
      'wbXQ': False,           # B: every L2 fill that evicts a line sends an eviction message (snoop-filter update /
                               # clean victim to the LLC; l2_lines_out.non_silent ~ l2_lines_in) that takes an XQ
                               # entry, in order with the reads, for wbHold cycles
      'wbHold': 100,           # cycles an eviction message holds its XQ entry (CHA TOR time 32 ns = 86 c)
      'l2Prefill': False,      # start with L2 full of unrelated lines, so fills evict from the start (steady state)
      'fbidPRQ': 0,            # > 0: PRQ entries in the fbid model. A homeless miss (no free FB) needs one to be sent to
                               # L2 (it holds the address and the FB-ID tag); with none free it stalls unsent, in
                               # order (its uop stays in the ROB). 0: no PRQ (homeless misses unbounded, as t1a)
      'fbidPRQRelease': 'l2data',  # when the entry frees: 'xq' (the request got its XQ entry) | 'l2data' (the line is in L2: the request has left the
                               # L1-L2 path) | 'accept' (the L2 has taken the request: L2 hit or queued for the XQ)
      'fbidPRQDropAt': 'none', # 'l2full': a homeless t1 reaching the L2 while the PRQ and the XQ are both full is dropped
      'fbidPRQDropT1': True,   # a t1 that finds no free FB and the PRQ full is dropped (completes at once)
      'fbidCap': 0,            # 'cap': requests one FB ID may carry (0: no cap; bounded by the load buffer). A miss
                               # finding no free FB and every queue at the cap stalls at the load port (not sent),
                               # in order, until an FB or a queue slot frees. No steal, no random tag.
      'fbidCapSteal': -1,      # 'cap': see fbidCap; -1: no steal
      'fbidFallback': 'random', # perfb: tag when every busy FB is tagged: 'random' | 'least' | 'oldest'
      'fbidSig': 'allTaken',   # fb_full signal: 'allTaken' (all FBs allocated) | 'reserved' (an FB in its window
                               # for a request carrying its ID counts as allocated: only a new miss can take it)
      'homelessMax': 0,
      'latOff': 4,             # PEBS latency = done - dispatch + latOff (a direct prefetch reports 5 cycles)
   },
}

# the 'fbid' model: MemSystem({'preset': 'XMAX_hbm', **FBID})
FBID = {'prqMode': 'fbid', 'homelessMax': 10, 'fbidWindow': 8, 'fbidIdle': 8, 't2OverflowHold': 60,
        'fbidSig': 'reserved', 'dropT2OnXQFull': False,
        'memLatDist': 'gamma', 'memLat': 338, 'memLatMin': 270, 'memLatSd': 50}

# best design so far, 't1a' (reports/DESIGN.md §6.5): fbid + push watermark (§6.3) + bounded L2 queue and t1 rules.
# It is the default: 'XMAX_hbm' below. The old default (prqMode claim7, a fixed 16-entry PRQ) stays as 'XMAX_claim7'.
T1A = dict(FBID, fbidPress=4, fbidIdle=4, t2OverflowHold=30, xqWaitMax=32, fbidT1Win=16, dropT2Direct=False,
           dropFree=False)
# t1a with a PRQ instead of the L2 miss queue (2026-12-07): homeless misses need a PRQ entry (bidding on FB IDs
# unchanged), freed when the line is in L2; no queue in front of the XQ, XQ at a nominal size so that FBs + PRQ are
# the per-core limit
# Scored 2026-12-07 (test/score.py): CORE 0.88, PEBS 0.99, 41/69 laws (t1a: 0.68 / 0.56 / 47). Misses: xq_full (no
# XQ ever fills; measured t1 .92) and t1 drops. Release at 'accept' never limits anything (same result for 16-28).
T1P = dict(T1A, xqWaitMax=-1, fbidPRQ=28, fbidPRQRelease='l2data', fbidPRQDropT1=False, nXQ=48)
# 'B + PRQ' (2026-12-07), the default: FB bidding (t1a) on the L1 side; homeless misses take one of 24 PRQ entries,
# freed when the request gets its XQ entry (full: the miss stalls unsent); XQ 48 entries shared by reads and L2
# eviction messages (every L2 fill evicts a line: l2_lines_out.non_silent ~ l2_lines_in), each held wbHold = 120 c
# (44 ns; CHA TOR time 32 ns), arriving from their own victim queue; so ~36 entries are left for reads. A homeless t1
# reaching the L2 with the PRQ and the XQ full is dropped. No L2 miss queue (xqWaitMax). Scored (test/score.py),
# seeds 1 / 2: CORE 0.61 / 0.65, PEBS 0.75 / 0.56, laws 50 / 52 (t1a: 0.68 / 0.69, 0.56 / 0.58, 47 / 49).
BPRQ = dict(T1A, nXQ=48, wbXQ=True, wbHold=120, l2Prefill=True, xqWaitMax=-1, fbidPRQ=24, fbidPRQRelease='xq',
            fbidPRQDropT1=False, fbidPRQDropAt='l2full')
PRESETS['XMAX_claim7'] = PRESETS['XMAX_hbm']
PRESETS['XMAX_t1a'] = dict(PRESETS['XMAX_claim7'], **T1A)
PRESETS['XMAX_t1p'] = dict(PRESETS['XMAX_claim7'], **T1P)
PRESETS['XMAX_hbm'] = dict(PRESETS['XMAX_claim7'], **BPRQ)    # default


class Cache:
   """Set-associative LRU over line numbers (state only, no timing)."""
   def __init__(self, size, assoc):
      self.assoc = assoc
      self.nSets = max(1, size // (assoc * LINE))
      self.sets = {}

   def lookup(self, line):
      s = self.sets.get(line % self.nSets)
      if s is not None and line in s:
         s.move_to_end(line)
         return True
      return False

   def insert(self, line):
      """-> evicted line or None"""
      s = self.sets.setdefault(line % self.nSets, OrderedDict())
      if line in s:
         s.move_to_end(line)
         return None
      s[line] = True
      if len(s) > self.assoc:
         return s.popitem(last=False)[0]
      return None


class Req:
   """One access. Once resolved, ready (data ready; loads) and done (earliest finish of the uop) are known."""
   __slots__ = ('rnd', 'kind', 'toL1', 'line', 't', 'path', 'level', 'fbGrant', 'fbRelease', 'atL2', 'l2Data',
                'l1Data', 'ready', 'done', 'resolved', 'merged', 'adm', 'atXQ', 'tries', 'fbId', 'deferred', 'victim')

   def __init__(self, rnd, kind, toL1, line, t):
      self.rnd, self.kind, self.toL1, self.line, self.t = rnd, kind, toL1, line, t
      self.path = None        # 'direct' | 'overflow' (L1 misses only)
      self.level = None       # L1, FB (merged), L2, LLC, MEM (+ '*': sent without an FB), drop
      self.fbGrant = self.fbRelease = self.atL2 = self.l2Data = self.l1Data = None
      self.ready = self.done = None
      self.resolved = False
      self.merged = []        # loads that hit this line while it is on its way to L1
      self.adm = None         # time the miss took an FB or a PRQ entry (> t if it stalled)
      self.atXQ = None        # time it got its XQ entry (offcore request sent)
      self.tries = 0          # 'replay': replays that found no FB free
      self.fbId = None        # 'fbid': FB held, or (homeless) the FB ID it carries
      self.victim = None      # wbXQ: line this request's L2 fill evicted
      self.deferred = False   # A: a direct t1 that completes only once the L2 takes it


class MemSystem:
   def __init__(self, config, regions, bases):
      """config: preset name, or {"preset": name, ...overrides...}; regions: {name: {"size", "warm"}};
      bases: {name: base address}"""
      cfg = config or 'XMAX_hbm'
      if isinstance(cfg, str):
         cfg = {'preset': cfg}
      self.cfg = dict(PRESETS[cfg.get('preset', 'XMAX_hbm')])
      self.cfg.update({k: v for k, v in cfg.items() if k != 'preset'})
      c = self.cfg
      self.L1, self.L2, self.LLC = Cache(c['L1Size'], c['L1Assoc']), Cache(c['L2Size'], c['L2Assoc']), Cache(c['LLCSize'], c['LLCAssoc'])
      self.fb = []                 # requests holding an FB
      self.fbWait = deque()        # overflowed requests waiting for an FB, oldest first
      self.prq = set()             # overflowed requests holding a PRQ entry
      self.stalled = deque()       # misses that found FBs and PRQ full: not sent, uop not complete; oldest first
      self.blocked = []            # 'replay': heap (program order, req) of blocked uops (overflowed: waiting for an FB)
      self.replays = []            # 'replay': heap (arrival at the FB, seq, req) of replays on their way
      nf = c['nFB']
      self.fbOcc = [None] * nf     # 'fbid': request holding each FB
      self.fbFree = list(range(nf))  # 'fbid': free FB IDs
      self.freeSince = {}          # 'fbid': FB ID -> cycle it freed
      self.fbq = [deque() for _ in range(nf)]   # 'fbid': homeless requests carrying each FB ID, in order
      self.stallq = deque()
      self.l2in = deque()          # A: requests that reached a full L2 miss queue, in order        # 'cap': misses waiting at the load port (no FB, every queue full), in order
      self.gq = []                 # 'global': homeless requests waiting for any FB
      self.gStat = []              # 'fbid': (rnd, rank among waiting homeless at its FB grant; 0 = oldest)
      self.fillPending = []        # claim6: heap (l2Data, seq, req) of overflowed L1-bound lines, until data in L2
      self.toL2 = []               # heap (atL2, seq, req): requests on their way to the L2
      self.xq = []                 # heap (l2Data, seq, req): XQ entries in use
      self.xqWait = deque()        # requests at the L2 waiting for an XQ entry
      self.wbWait = deque()        # wbXQ: eviction messages waiting for an XQ entry (L2 victim queue; not the
                                   # read input queue, so they do not count against xqWaitMax)
      self.inflight = {}           # line -> request bringing it in
      self.seq = 0
      self.rng = random.Random(c['seed'])
      self.outstanding = 0         # L2 misses from L2 arrival until the data is back
      self.reqs = []               # L1-miss requests (statistics)
      self.events = []             # (rnd, kind, level, t); uiCA reads [2] as the uop's memory level
      self.samples = {}            # clock -> (FBs taken, uops waiting for an FB, XQ entries taken, outstanding, PRQ taken)
      if c['l2Prefill']:                                   # steady state: L2 already full of other lines
         for line in range(1 << 52, (1 << 52) + c['L2Size'] // LINE):
            self.L2.insert(line)
      for name, r in regions.items():
         if r.get('warm'):
            self.warm(bases[name], int(r['size']))

   # --- cache state ---------------------------------------------------------------------------------
   def _fillL2(self, line):
      victim = self.L2.insert(line)
      if victim is not None:
         self.LLC.insert(victim)
      return victim

   def warm(self, base, size):
      """Touch every line of a region once (in address order), as an untimed warm-up lap would."""
      nLines = size // LINE
      if nLines > 4 * (self.cfg['LLCSize'] // LINE):
         return
      first = base // LINE
      for line in range(first, first + nLines):
         self._fillL2(line)
         self.L1.insert(line)

   # --- interface used by uiCA ----------------------------------------------------------------------
   def covers(self, instrI):
      return bool(getattr(instrI, 'memAddrs', None))

   def addressOf(self, instrI):
      return instrI.memAddrs[0]

   def canIssue(self, instrI, t):
      return True                  # a request that finds the FBs full waits in the core, not in the scheduler

   def noteBlocked(self, t):
      pass

   def noteForwarded(self, rnd, t):
      self.events.append((rnd, 'ld', 'SB', t))

   def access(self, instrI, t, isPrefetch, prefetchHint, firstTry=None):
      c = self.cfg
      line = self.addressOf(instrI) // LINE
      toL1 = (not isPrefetch) or prefetchHint in ('t0', 'nta')
      kind = 'ld' if not isPrefetch else 'pf' + prefetchHint
      r = Req(instrI.rnd, kind, toL1, line, t)
      prev = self.inflight.get(line)
      if prev is not None and prev.level != 'drop' and (prev.toL1 or not toL1):
         r.level = 'FB'                                    # merges with the miss in flight
         if isPrefetch:
            self._resolve(r, None, t + 1)
         elif prev.l1Data is not None:
            d = max(t + c['L1Lat'], prev.l1Data)
            self._resolve(r, d, d)
         else:
            prev.merged.append(r)
      elif toL1 and self.L1.lookup(line):
         r.level = 'L1'
         self._resolve(r, None if isPrefetch else t + c['L1Lat'], t + 1)
      elif not toL1 and (self.L1.lookup(line) or self.L2.lookup(line)):
         r.level = 'L2'                                    # prefetcht1/t2 of a cached line
         self._resolve(r, None, t + 1)
      else:
         self._miss(r, t)
      self.events.append((r.rnd, kind, r.level, t))
      return r

   def _miss(self, r, t):
      inL2 = self.L2.lookup(r.line)
      r.level = 'L2' if inL2 else ('LLC' if self.LLC.lookup(r.line) else 'MEM')
      self.reqs.append(r)
      self.inflight[r.line] = r
      if self.cfg['prqMode'] == 'fbid':
         return self._missF(r, t)
      if self.stalled and not (self.cfg['prqMode'] == 'replay' and len(self.fb) < self.cfg['nFB']):
         self.stalled.append(r)                            # in order behind older stalled misses
      elif len(self.fb) < self.cfg['nFB'] and not (self.cfg['fbArb'] == 'old' and self.fbWait):
         self._direct(r, t)
      elif len(self.prq) < self.cfg['nPRQ']:
         self._overflow(r, t)
      else:
         self.stalled.append(r)

   def _direct(self, r, t):
      r.path, r.adm = 'direct', t
      self._send(r, t)
      self._grant(r, t)

   def _overflow(self, r, t):
      r.path, r.adm = 'overflow', t
      self.prq.add(r)
      if self.cfg['prqMode'] == 'claim7':
         self.fbWait.append(r)
      elif self.cfg['prqMode'] == 'replay':
         heapq.heappush(self.blocked, ((r.rnd, r.t), r))
      if r.level != 'L2':
         r.level += '*'
      self._send(r, t)
      if r.kind != 'ld' and (self.cfg['ovfComplete'] == 'prq' or self.cfg['prqMode'] == 'claim6'):
         self._resolve(r, None, t + 1)                     # the prefetch uop completes; its FB comes later

   def _send(self, r, t):
      r.atL2 = t + self.cfg['l2Pipe']
      self.seq += 1
      heapq.heappush(self.toL2, (r.atL2, self.seq, r))

   def _grant(self, r, g):
      c = self.cfg
      r.fbGrant = g
      self.fb.append(r)
      if (c['t1DirectDone'] == 'accept' and not r.toL1 and r.path == 'direct' and c['xqWaitMax'] >= 0
            and len(self.xqWait) + len(self.l2in) >= c['xqWaitMax']):
         r.deferred = True                                 # A: L2 queue full: completes when the L2 takes it
      if not r.toL1 and r.path == 'overflow' and c['t2OvfHoldTo'] == 'xq':
         if r.atXQ is not None or r.l2Data is not None:
            r.fbRelease = g + c['t2OverflowHold']          # the L2 already has it
         self._update(r)
         return
      if r.path == 'overflow' and self.cfg['prqRelease'] == 'grant' and self.cfg['prqMode'] == 'claim7':
         self.prq.discard(r)
      if not r.toL1:
         if r.path == 'overflow':
            r.fbRelease = g + c['t2OverflowHold']
         elif c['t2DirectHold'] != 'l2':
            r.fbRelease = g + c['t2DirectHold']
      self._update(r)

   def _update(self, r):
      """fill in the times that are known now (called on every event of r); resolve r when they are"""
      c = self.cfg
      if r.toL1 and r.l1Data is None and r.l2Data is not None and r.fbGrant is not None:
         g = r.fbGrant + (c['l2Pipe'] if c['prqMode'] == 'fbid' and r.path == 'overflow' else 0)
         r.l1Data = max(r.l2Data, g) + c['l2ToL1']          # fbid: the granted request looks up the L2 again
         r.fbRelease = r.l1Data
         self.L1.insert(r.line)
         for m in r.merged:
            d = max(m.t + c['L1Lat'], r.l1Data)
            self._resolve(m, d, d)
         r.merged = []
      if not r.toL1 and r.fbRelease is None and r.fbGrant is not None and r.l2Data is not None:
         r.fbRelease = max(r.l2Data, r.fbGrant + 1)
      if not r.resolved:
         if r.kind == 'ld':
            if r.l1Data is not None:
               self._resolve(r, r.l1Data, r.l1Data)
         elif r.fbGrant is not None and not (c['t1DirectDone'] == 'accept' and not r.toL1 and r.path == 'direct'
                                              and r.deferred):
            self._resolve(r, None, r.fbGrant + 1)

   def _resolve(self, r, ready, done):
      r.ready, r.done, r.resolved = ready, done, True

   # --- per-cycle update ------------------------------------------------------------------------------
   def tick(self, clock):
      c = self.cfg
      nFb = len(self.fb)
      self.fb = [r for r in self.fb if r.fbRelease is None or r.fbRelease > clock]     # FB holds that ended
      if c['prqMode'] == 'replay':
         self._replay(clock, nFb - len(self.fb))
      if c['prqMode'] == 'fbid':
         self._tickF(clock)
      if c['prqRelease'] == 'data':                                                      # lines handed to an FB
         self.prq = {r for r in self.prq if r.fbGrant is None or r.l2Data is None or max(r.fbGrant, r.l2Data) > clock}
      while self.xq and self.xq[0][0] <= clock:                                          # data back in L2
         r = heapq.heappop(self.xq)[2]
         if r.kind == 'wb':
            continue                                                                     # eviction message done
         self._prqDone(r, 'l2data')
         self.outstanding -= 1
         if c['wbXQ'] and r.victim is not None:                                         # the fill's victim goes out
            w = Req(-1, 'wb', False, r.victim, clock)
            w.level = 'WB'
            self.wbWait.append(w)                                                       # L2 victim queue
      while self.toL2 and self.toL2[0][0] <= clock:                                      # requests at the L2
         _, _, r = heapq.heappop(self.toL2)
         if r.level == 'L2':
            r.l2Data = clock
            self._prqDone(r, 'hit')
            self._accept(r, clock)
            self._picked(r)
            self._update(r)
         elif not r.toL1 and r.path == 'overflow' and c['dropT2OnXQFull'] and len(self.xq) >= c['nXQ']:
            r.level = 'drop'
            r.l2Data = clock
            self.prq.discard(r)
            self.inflight.pop(r.line, None)
         elif not r.toL1 and ((c['xqWaitMax'] >= 0 and len(self.xqWait) >= c['xqWaitMax']
                                and (r.path == 'overflow' or c['dropT2Direct']))           # L2 miss queue full, or
                               or (c['fbidPRQDropAt'] == 'l2full' and r.path == 'overflow'  # PRQ and XQ both full:
                                   and len(self.prq) >= c['fbidPRQ'] and len(self.xq) >= c['nXQ'])):
            r.level = 'drop'                                                              # the t1 is dropped
            r.l2Data = clock
            self.prq.discard(r)
            self.inflight.pop(r.line, None)
            if r.path == 'overflow' and r.fbGrant is None and c['prqMode'] == 'fbid' and c['dropFree']:
               q = self.fbq[r.fbId] if r.fbId is not None else self.gq                    # it needs none now
               if r in q:
                  q.remove(r)
               self._resolve(r, None, clock + 1)
            else:
               self._update(r)                                                            # direct: FB released
         elif c['t1DirectDone'] == 'accept' and c['xqWaitMax'] >= 0 and len(self.xqWait) >= c['xqWaitMax']:
            self.l2in.append(r)                                                           # A: waits to be taken
         else:
            self.xqWait.append(r)
            self._prqDone(r, 'accept')
            self._accept(r, clock)
      while self.l2in and len(self.xqWait) < c['xqWaitMax']:                              # A: L2 queue has room
         r = self.l2in.popleft()
         self.xqWait.append(r)
         self._accept(r, clock)
      while (self.xqWait or self.wbWait) and len(self.xq) < c['nXQ']:                   # XQ departures, oldest first
         if self.wbWait and (not self.xqWait or self.wbWait[0].t <= (self.xqWait[0].atL2 or 0)):
            r = self.wbWait.popleft()
            r.atXQ = clock
            self.seq += 1
            heapq.heappush(self.xq, (clock + c['wbHold'], self.seq, r))
            continue
         r = self.xqWait.popleft()
         self._prqDone(r, 'xq')
         self.outstanding += 1                                                           # offcore request sent
         r.atXQ = clock
         if (c['t2OvfHoldTo'] == 'xq' and not r.toL1 and r.path == 'overflow' and r.fbGrant is not None
               and r.fbRelease is None):
            r.fbRelease = clock + c['t2OverflowHold']       # the L2 has taken it: the FB is released
         r.l2Data = clock + (c['llcLat'] if r.level.startswith('LLC') else
                             self._memLat())
         self.seq += 1
         heapq.heappush(self.xq, (r.l2Data, self.seq, r))
         r.victim = self._fillL2(r.line)
         self._picked(r)
         self._update(r)
      while self.fillPending and self.fillPending[0][0] <= clock:                        # claim6: data in L2,
         self.fbWait.append(heapq.heappop(self.fillPending)[2])                          # the L1 fill needs an FB
      if c['prqMode'] == 'fbid' and c['fbidPRQ'] > 0:
         while self.stallq and (self.fbFree or len(self.prq) < c['fbidPRQ']):
            self._missF(self.stallq.popleft(), clock, admit=True)   # stalled misses, in order
      if c['prqMode'] == 'replay':
         self._admitStalledToPRQ(clock)
      elif c['fbArb'] == 'old' and c['prqMode'] != 'fbid':
         self._grantWaiters(clock)

   def endCycle(self, clock):
      if self.cfg['fbArb'] == 'new' and self.cfg['prqMode'] not in ('replay', 'fbid'):
         self._grantWaiters(clock)
      for line in [l for l, r in self.inflight.items()
                   if (r.l1Data if r.toL1 else r.l2Data) is not None and (r.l1Data if r.toL1 else r.l2Data) <= clock]:
         del self.inflight[line]
      nres = self._reservedF(clock) if self.cfg['prqMode'] == 'fbid' and self.cfg['fbidSig'] == 'reserved' else 0
      self.samples[clock] = (len(self.fb) + nres, len(self.fbWait) + len(self.stalled) + len(self.blocked) + len(self.replays), len(self.xq), self.outstanding, len(self.prq),
                             sum(1 for r in self.fb if r.path == 'overflow'), len(self.replays), len(self.blocked) + len(self.stalled),
                             len(self.blocked) + sum(1 for x in self.replays if x[2].path == 'overflow'),
                             len(self.fb) >= self.cfg['nFB'] and (self._nWait() + len(self.stallq)) > 0 if self.cfg['prqMode'] == 'fbid' else False)   # x[8]: homeless (went through the PRQ, no FB yet; in-flight replays included) = fb_full signal

   def _memLat(self):
      c = self.cfg
      if c['memLatDist'] == 'uniform':
         return c['memLat'] + self.rng.randint(-c['memLatJitter'], c['memLatJitter'])
      m, sd = c['memLat'] - c['memLatMin'], c['memLatSd']
      return c['memLatMin'] + int(round(self.rng.gammavariate((m / sd) ** 2, sd * sd / m)))

   # --- 'fbid' ------------------------------------------------------------------------------------------
   def _admitCap(self, r, t):
      """'cap': direct if an FB is free, else homeless on the least-filled busy FB (oldest grant first) with a free
      queue slot; False if every queue is full (the miss stalls, unsent)"""
      c = self.cfg
      if self.fbFree:
         r.path, r.adm = 'direct', t
         self._send(r, t)
         self._grantF(r, self.fbFree.pop(0), t)
         return True
      cap = c['fbidCap']
      cand = [j for j in range(c['nFB']) if self.fbOcc[j] is not None and (cap == 0 or len(self.fbq[j]) < cap)]
      if not cand:
         return False
      j = min(cand, key=lambda j: (len(self.fbq[j]), self.fbOcc[j].fbGrant))
      r.path, r.adm = 'overflow', t
      if r.level != 'L2':
         r.level += '*'
      self._send(r, t)
      r.fbId = j
      self.fbq[j].append(r)
      return True

   def _missF(self, r, t, admit=False):
      c = self.cfg
      if c['fbidPRQ'] > 0 and ((self.stallq and not admit) or (not self.fbFree and len(self.prq) >= c['fbidPRQ'])):
         if not r.toL1 and c['fbidPRQDropT1']:
            r.level, r.l2Data = 'drop', t                  # PRQ full: the t1 is dropped
            self.inflight.pop(r.line, None)
            self._resolve(r, None, t + 1)
         elif admit:
            self.stallq.appendleft(r)
         else:
            self.stallq.append(r)                          # stalls unsent, behind older stalled misses
         return
      if c['fbidQueue'] == 'cap':
         if self.stallq or not self._admitCap(r, t):
            self.stallq.append(r)
         return
      if self.fbFree:                                      # a free FB: direct
         r.path, r.adm = 'direct', t
         self._send(r, t)
         self._grantF(r, self.fbFree.pop(0), t)
         return
      r.path, r.adm = 'overflow', t                        # homeless: sent now, FB later
      if r.level != 'L2':
         r.level += '*'
      if c['fbidPRQ'] > 0:
         self.prq.add(r)
      self._send(r, t)
      if not r.toL1 and c['t1Homeless'] == 'l2q':
         return                                            # H2: no FB; completes when the L2 takes it
      if not r.toL1 and c['t1Global'] and c['fbidQueue'] == 'perfb':
         self.gq.append(r)                                 # B: no FB ID
         return
      if c['fbidQueue'] in ('global', 'simple'):
         self.gq.append(r)
         return
      busy = [j for j in range(c['nFB']) if self.fbOcc[j] is not None]
      if c['fbidBind']:
         fr = [j for j in busy if not self.fbq[j]]
         if fr:
            j = min(fr, key=lambda j: self.fbOcc[j].fbGrant)
         elif c['fbidFallback'] == 'least':
            m = min(len(self.fbq[j]) for j in busy)
            j = min((j for j in busy if len(self.fbq[j]) == m), key=lambda j: self.fbOcc[j].fbGrant)
         elif c['fbidFallback'] == 'oldest':
            j = min(busy, key=lambda j: self.fbOcc[j].fbGrant)
         else:
            j = self.rng.choice(busy)
      else:
         j = 0                                             # one FIFO
      r.fbId = j
      self.fbq[j].append(r)

   def _nWait(self):
      return len(self.gq) + sum(len(q) for q in self.fbq)

   def _reservedF(self, clock):
      c = self.cfg
      if c['fbidSig'] == 'waitFull':
         return 0
      if c['fbidQueue'] == 'simple':                      # free FBs about to go to a ready request
         return min(len(self.fbFree), sum(1 for y in self.gq if (c['fbidT1Ready'] if not y.toL1 else (y.l2Data is not None and y.l2Data <= clock)))) if c['fbidReadyFirst'] else 0
      if c['fbidQueue'] == 'global':
         return min(len(self.fbFree), len(self.gq))
      push = c['fbidPress'] >= 0 and self._nWait() < c['fbidPress']
      if c['t1Global'] and self.gq:                       # B: free FBs a waiting t1 will take count as taken
         nt = sum(1 for j in self.fbFree if not self.fbq[j])
         tagged = sum(1 for j in self.fbFree if self.fbq[j] and not (push and self.fbq[j][0].toL1 and not (self.fbq[j][0].l2Data is not None and self.fbq[j][0].l2Data <= clock)))
         return tagged + min(nt, len(self.gq))
      return sum(1 for j in self.fbFree if self.fbq[j] and not (push and self.fbq[j][0].toL1 and not (self.fbq[j][0].l2Data is not None and self.fbq[j][0].l2Data <= clock)))

   def _waiting(self):
      return list(self.gq) if self.cfg['fbidQueue'] == 'global' else [x for q in self.fbq for x in q] + list(self.gq)

   def _grantF(self, r, j, g):
      if r.path == 'overflow':                             # stat: grant order among waiting homeless
         k = (r.rnd, r.t)
         rank = sum(1 for x in self._waiting() if (x.rnd, x.t) < k)
         self.gStat.append((r.rnd, rank))
      r.fbId = j
      self.fbOcc[j] = r
      self._grant(r, g)

   def _tickF(self, clock):
      c = self.cfg; K = c['homelessMax']
      for j, x in enumerate(self.fbOcc):                   # FB holds that ended
         if x is not None and x.fbRelease is not None and x.fbRelease <= clock:
            self.fbOcc[j] = None
            self.fbFree.append(j)
            self.freeSince[j] = clock
      if c['fbidQueue'] == 'cap':                         # per-FB queues of bounded length, no steal
         for j in list(self.fbFree):
            q = self.fbq[j]
            if not q:                                      # nobody tagged: free for new / stalled misses; with
               if c['fbidCapSteal'] < 0 or self.stallq or clock - self.freeSince.get(j, -10 ** 9) < c['fbidCapSteal']:
                  continue                                 # fbidCapSteal >= 0, after that many idle cycles the oldest
               h = [y for y in self.fbq if y]              # waiting load (any FB ID) takes it
               if not h:
                  continue
               q = min(h, key=lambda y: (y[0].rnd, y[0].t))
               self.fbFree.remove(j)
               r = q[0]
               self._grantF(r, j, clock)
               q.popleft()
               continue
            idle = clock - self.freeSince.get(j, -10 ** 9)
            nH = sum(1 for x in self.fbOcc if x is not None and x.path == 'overflow')
            if idle < (c['fbidWindow'] if (K == 0 or nH >= K) else 0):
               continue                                    # held open for new misses
            self.fbFree.remove(j)
            r = q[0]
            self._grantF(r, j, clock)
            q.popleft()
         while self.stallq and self._admitCap(self.stallq[0], clock):
            self.stallq.popleft()                          # stalled misses, in order: a free FB or a queue slot
         return
      if c['fbidQueue'] == 'simple':                      # one age-ordered table, no FB tags, no steal
         key = lambda y: (y.rnd, y.t)
         for j in list(self.fbFree):
            if not self.gq:
               break
            ready = [y for y in self.gq if (c['fbidT1Ready'] if not y.toL1 else (y.l2Data is not None and y.l2Data <= clock))] if c['fbidReadyFirst'] else []
            if ready:
               r = min(ready, key=key)                     # oldest whose line is in L2 (t1: always)
            elif len(self.gq) >= c['fbidPress'] and clock - self.freeSince.get(j, -10 ** 9) >= c['fbidWindow']:
               r = min(self.gq, key=key)                   # deep backlog: oldest, before its data
            else:
               continue                                    # stays free for new misses
            self._grantF(r, j, clock)
            self.gq.remove(r)
            self.fbFree.remove(j)
         return
      if c['fbidQueue'] == 'global':
         for j in list(self.fbFree):
            if not self.gq:
               break
            idle = clock - self.freeSince.get(j, -10 ** 9)
            nH = sum(1 for x in self.fbOcc if x is not None and x.path == 'overflow')
            if idle < (c['fbidWindow'] if (K == 0 or nH >= K) else 0):
               continue
            r = min(self.gq, key=lambda y: (y.rnd, y.t))
            self._grantF(r, j, clock)                      # stat computed while r is still waiting
            self.gq.remove(r)
            self.fbFree.remove(j)
         return
      for j in list(self.fbFree):
         idle = clock - self.freeSince.get(j, -10 ** 9)
         q = self.fbq[j]
         if q:                                             # requests carry its ID: offered to new misses for fbidWindow
            nH = sum(1 for x in self.fbOcc if x is not None and x.path == 'overflow')
            win = K == 0 or nH >= K
            if c['fbidPress'] >= 0 and self._nWait() < c['fbidPress']:
               h0 = q[0]
               if h0.toL1 and not (h0.l2Data is not None and h0.l2Data <= clock):
                  continue                                 # push (t0): wait for the data (or a new miss)
               win = False
            elif c['fbidReady'] >= 0 and not win:
               h0 = q[0]
               win = not (h0.l2Data is not None and h0.l2Data <= clock + c['fbidReady'])
            if idle < (c['fbidWindow'] if win else 0):
               continue
            if c['fbidT1Win'] > 0 and not q[0].toL1 and idle < c['fbidT1Win']:
               continue
         else:                                             # nobody carries its ID: after fbidIdle cycles with no new
            h = [y for y in self.fbq if y] if idle >= c['fbidIdle'] else []   # miss, the oldest homeless takes it
            if self.gq and c['t1Global'] and idle >= c['fbidT1Win']:
               if c['t1Pick'] == 'random':
                  g = self.rng.choice(self.gq)
               elif c['t1Pick'] == 'index':                # lowest load-buffer slot (iteration mod t1LB)
                  g = min(self.gq, key=lambda y: y.rnd % c['t1LB'])
               else:
                  g = min(self.gq, key=lambda y: (y.rnd, y.t))
               if not h or c['t1Pick'] != 'oldest' or (g.rnd, g.t) < (min(h, key=lambda y: (y[0].rnd, y[0].t))[0].rnd, 0):
                  self.fbFree.remove(j)
                  self._grantF(g, j, clock)
                  self.gq.remove(g)
                  continue
            if not h:
               continue
            q = min(h, key=lambda y: (y[0].rnd, y[0].t))
         self.fbFree.remove(j)
         r = q[0]
         self._grantF(r, j, clock)
         q.popleft()

   def _prqDone(self, r, event):
      """fbid PRQ: free r's entry at 'hit' (L2 hit), 'accept' (queued for the XQ) or 'l2data' (data in L2)"""
      if self.cfg['prqMode'] != 'fbid' or r not in self.prq:
         return
      if event == 'hit' or event == self.cfg['fbidPRQRelease']:
         self.prq.discard(r)

   def _accept(self, r, clock):
      if (self.cfg['t1DirectDone'] == 'accept' and not r.toL1 and r.path == 'direct' and r.deferred
            and not r.resolved):
         self._resolve(r, None, clock + 1)                 # A: the direct t1 completes once the L2 has taken it

   def _picked(self, r):
      """the L2 has taken the request (L2 hit, or an XQ entry); claim6: its PRQ entry is freed and, for an
      L1-bound line, the L2 will ask for an FB once the data is in L2"""
      if (self.cfg['prqMode'] == 'fbid' and self.cfg['t1Homeless'] == 'l2q' and not r.toL1 and r.path == 'overflow'
            and r.fbGrant is None):
         t = r.atXQ if r.atXQ is not None else r.l2Data
         r.fbGrant = r.fbRelease = t                       # H2: accepted by the L2 (no FB); marks it for the stats
         self._resolve(r, None, t + 1)
      if self.cfg['prqMode'] in ('claim6', 'replay') and r.path == 'overflow':
         self.prq.discard(r)
         if r.toL1 and self.cfg['prqMode'] == 'claim6':
            self.seq += 1
            heapq.heappush(self.fillPending, (r.l2Data, self.seq, r))

   def _replay(self, clock, nFreed):
      """'replay': each FB that frees wakes the oldest blocked uop (program order) not already replaying; it reaches
      the FB replayDelay cycles later and takes one if one is free (else it is blocked again). Stalled uops (never
      sent: FBs and PRQ were full) are younger than every blocked one and come after them."""
      c = self.cfg
      for _ in range(nFreed):
         if self.blocked:
            r = heapq.heappop(self.blocked)[1]
         elif self.stalled:
            r = self.stalled.popleft()
         else:
            break
         self.seq += 1
         heapq.heappush(self.replays, (clock + c['replayDelay'], self.seq, r))
      while self.replays and self.replays[0][0] <= clock:
         r = heapq.heappop(self.replays)[2]
         if len(self.fb) < c['nFB']:
            if r.path == 'overflow':
               self._grant(r, clock)
            else:
               self._direct(r, clock)                       # a stalled uop: sent now, with its FB
         else:
            r.tries += 1
            if r.path == 'overflow':
               heapq.heappush(self.blocked, ((r.rnd, r.t), r))
            else:
               self.stalled.appendleft(r)

   def _admitStalledToPRQ(self, clock):
      while self.stalled and len(self.prq) < self.cfg['nPRQ'] and len(self.fb) >= self.cfg['nFB']:
         self._overflow(self.stalled.popleft(), clock)

   def _grantWaiters(self, clock):
      while self.fbWait and len(self.fb) < self.cfg['nFB']:
         self._grant(self.fbWait.popleft(), clock)
      while self.stalled:                                  # admit stalled misses, in order
         if len(self.fb) < self.cfg['nFB'] and not self.fbWait:
            self._direct(self.stalled.popleft(), clock)
         elif len(self.prq) < self.cfg['nPRQ']:
            self._overflow(self.stalled.popleft(), clock)
         else:
            break

   # --- reporting -----------------------------------------------------------------------------------
   def summary(self, firstRnd, lastRnd):
      nIter = max(1, lastRnd - firstRnd + 1)
      out = {'iterations': nIter, 'per_iter': {}, 'avg': {}}
      ev = [e for e in self.events if firstRnd <= e[0] <= lastRnd]
      if not ev:
         return out
      t0, t1 = min(e[-1] for e in ev), max(e[-1] for e in ev)
      s = [v for k, v in self.samples.items() if t0 <= k <= t1]
      n = max(1, len(s))
      out['window_cycles'] = (t0, t1)
      a = out['avg']
      a['fb_full_frac'] = sum(1 for x in s if x[0] >= self.cfg['nFB']) / n
      a['fb_wait_frac'] = sum(1 for x in s if x[1] > 0) / n
      a['fb_mean'] = sum(x[0] for x in s) / n
      a['xq_full_frac'] = sum(1 for x in s if x[2] >= self.cfg['nXQ']) / n
      a['U'] = sum(x[3] for x in s) / n
      a['prq_mean'] = sum(x[4] for x in s) / n
      a['prq_full_frac'] = sum(1 for x in s if x[4] >= self.cfg['nPRQ']) / n
      a['fb_mean_replay'] = sum(x[5] for x in s) / n                         # FBs held by replayed (overflowed) requests
      a['fb_mean_direct'] = a['fb_mean'] - a['fb_mean_replay']
      nf = self.cfg['nFB']
      a['fb_free_replay_in_transit'] = sum(1 for x in s if x[0] < nf and x[6] > 0) / n   # FB free, a replay on its way
      a['fb_free_waiters_blocked'] = sum(1 for x in s if x[0] < nf and x[6] == 0 and x[7] > 0) / n
      a['fb_free_no_waiter'] = sum(1 for x in s if x[0] < nf and x[6] == 0 and x[7] == 0) / n
      a['blocked_mean'] = sum(x[7] for x in s) / n
      # cf. l1d_pend_miss.fb_full (one yes/no signal, event 0x48/0x2): on while some uop is blocked for want of an FB
      # (a woken uop whose replay is on its way is not blocked); _periods = its off -> on transitions (cmask 1, edge)
      # 'fbid': fb_full = all FBs allocated
      sig = ((lambda x: x[9]) if self.cfg['fbidSig'] == 'waitFull' else (lambda x: x[0] >= nf)) if self.cfg['prqMode'] == 'fbid' else (lambda x: x[8] > 0)
      a['fb_sig_frac'] = sum(1 for x in s if sig(x)) / n
      a['fb_sig_periods_per_cycle'] = sum(1 for x0, x1 in zip(s, s[1:]) if sig(x1) and not sig(x0)) / n
      miss = [r for r in self.reqs if firstRnd <= r.rnd <= lastRnd and r.l2Data is not None
              and not r.level.startswith('L2') and r.level != 'drop']
      seq = [e[0] for e in self.events if firstRnd <= e[0] <= lastRnd]   # prefetch rnd in dispatch order
      mx, inv, lag = -1, 0, []
      for x in seq:
         if x < mx:
            inv += 1; lag.append(mx - x)
         mx = max(mx, x)
      a['disp_inv'] = inv / max(1, len(seq))                 # dispatched after a younger prefetch
      a['disp_inv_lag'] = sum(lag) / max(1, len(lag))        # how many iterations younger the overtaker was
      gs = [k for rn, k in self.gStat if firstRnd <= rn <= lastRnd]
      a['grant_oldest'] = sum(1 for k in gs if k == 0) / max(1, len(gs))
      a['grant_rank_mean'] = sum(gs) / max(1, len(gs))
      a['W'] = sum(r.l2Data - r.atXQ for r in miss) / max(1, len(miss))
      for k in sorted({e[1] for e in ev}):
         for lvl in sorted({e[2] for e in ev if e[1] == k}):
            out['per_iter'][f'{k}_{lvl}'] = sum(1 for e in ev if e[1] == k and e[2] == lvl) / nIter
         rk = [r for r in self.reqs if r.kind == k and firstRnd <= r.rnd <= lastRnd and r.fbRelease is not None]
         if rk:
            d, o = [r for r in rk if r.path == 'direct'], [r for r in rk if r.path == 'overflow']
            hold = lambda r: r.fbRelease - r.fbGrant
            a[f'{k}_p'] = len(o) / len(rk)
            st = [r for r in rk if r.adm > r.t]
            a[f'{k}_stall_share'] = len(st) / len(rk)          # found FBs and PRQ full (not sent, uop not complete)
            a[f'{k}_s'] = sum(r.adm - r.t for r in st) / max(1, len(st))
            a[f'{k}_H'] = sum(map(hold, rk)) / len(rk)
            a[f'{k}_H_d'] = sum(map(hold, d)) / max(1, len(d))
            a[f'{k}_H_o'] = sum(map(hold, o)) / max(1, len(o))
            a[f'{k}_k'] = sum(r.fbGrant - r.adm for r in o) / max(1, len(o))
            # overflowed requests whose FB grant (replay) reaches the L2 after the data: cf. l2_rqsts.swpf_hit
            a[f'{k}_tries'] = sum(r.tries for r in o) / max(1, len(o))   # failed replays per overflowed miss
            a[f'{k}_late'] = sum(1 for r in o if r.l2Data is not None and r.l2Data <= r.fbGrant + self.cfg['l2Pipe']) / len(rk)
            a[f'{k}_lat_list'] = [r.done - r.t + self.cfg['latOff'] for r in rk if r.done is not None]
      return out


def prefetchHintOf(instr):
   s = instr.instrStr.upper()
   for h in ('PREFETCHT0', 'PREFETCHT1', 'PREFETCHT2', 'PREFETCHNTA', 'PREFETCHW'):
      if s.startswith(h):
         return {'PREFETCHT0': 't0', 'PREFETCHT1': 't1', 'PREFETCHT2': 't2', 'PREFETCHNTA': 'nta', 'PREFETCHW': 't0'}[h]
   return None
