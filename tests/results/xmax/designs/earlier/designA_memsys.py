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
 'wakeRedisp': 1,         # 'wakeall': woken (block code NONE) uops re-dispatched per cycle (MOB -> load pipe)
      'wakeNewPrio': False,
      'stallWake': 'fb',       # 'wakeall': a stalled uop (FBs and PRQ full) has block code DCU_BLK too ('fb': woken by
                               # 'FBs not full') or a PRQ block code woken by 'PRQ not full' ('prq')
      'sigStalled': True,      # 'wakeall': the fb_full signal also counts stalled (PRQ-blocked) uops
      'replayL2Trip': True,    # 'wakeall': a homeless uop's FB is filled no earlier than grant + l2Pipe + l2ToL1
      'wakePrqHold': 'l2',     # 'wakeall': PRQ entry freed when the L2 takes the request ('l2', claims 6/16) or held until
                               # the uop gets its FB ('grant', claims 7/17)
      'wakeStallAdmit': 'redisp',  # 'wakeall': a stalled (FBs and PRQ full, not sent) uop enters a freed PRQ entry only when
                               # it is re-dispatched ('redisp') or at once ('any', as in 'replay')    # 'wakeall': a new load dispatched in a cycle takes the MOB re-dispatch slot of that cycle
      'replayDelay': 4,        # 'replay': cycles from an FB freeing to the replayed uop reaching the FB (wake, pick,
                               # load pipeline); a new miss that reaches the FB in that window takes the FB first
      'ovfComplete': 'fb',     # an overflowed prefetch uop completes at its FB grant ('fb'; PEBS: t0 median
                               # 218 cycles dispatch -> completion at pad 0) or when it takes its PRQ entry ('prq')
      't2DirectHold': 'l2',
      't2OverflowHold': 1,
      'dropT2OnXQFull': True,
   },
}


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
                'l1Data', 'ready', 'done', 'resolved', 'merged', 'adm', 'atXQ', 'tries')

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
      self.woken = []              # 'wakeall': heap (program order, req) of woken uops (block code NONE) not yet re-dispatched
      self.nWake = self.nRedisp = 0
      self.dbg = {}
      self.lastAccess = -1
      self.blocked = []            # 'replay': heap (program order, req) of blocked uops (overflowed: waiting for an FB)
      self.replays = []            # 'replay': heap (arrival at the FB, seq, req) of replays on their way
      self.fillPending = []        # claim6: heap (l2Data, seq, req) of overflowed L1-bound lines, until data in L2
      self.toL2 = []               # heap (atL2, seq, req): requests on their way to the L2
      self.xq = []                 # heap (l2Data, seq, req): XQ entries in use
      self.xqWait = deque()        # requests at the L2 waiting for an XQ entry
      self.inflight = {}           # line -> request bringing it in
      self.seq = 0
      self.rng = random.Random(c['seed'])
      self.outstanding = 0         # L2 misses from L2 arrival until the data is back
      self.reqs = []               # L1-miss requests (statistics)
      self.events = []             # (rnd, kind, level, t); uiCA reads [2] as the uop's memory level
      self.samples = {}            # clock -> (FBs taken, uops waiting for an FB, XQ entries taken, outstanding, PRQ taken)
      for name, r in regions.items():
         if r.get('warm'):
            self.warm(bases[name], int(r['size']))

   # --- cache state ---------------------------------------------------------------------------------
   def _fillL2(self, line):
      victim = self.L2.insert(line)
      if victim is not None:
         self.LLC.insert(victim)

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
      self.lastAccess = t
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
      if self.stalled and not (self.cfg['prqMode'] in ('replay', 'wakeall') and len(self.fb) < self.cfg['nFB']):
         self.stalled.append(r)                            # in order behind older stalled misses
      elif len(self.fb) < self.cfg['nFB'] and not (self.cfg['fbArb'] == 'old' and self.fbWait):
         self._direct(r, t)
      elif len(self.prq) < self.cfg['nPRQ']:
         self._overflow(r, t)
      else:
         self.stalled.append(r)

   def _direct(self, r, t):
      r.path, r.adm = 'direct', t
      k = 'direct_new' if r.t == t else 'direct_redisp'
      self.dbg[k] = self.dbg.get(k, 0) + 1
      self._send(r, t)
      self._grant(r, t)

   def _overflow(self, r, t):
      r.path, r.adm = 'overflow', t
      self.prq.add(r)
      if self.cfg['prqMode'] == 'claim7':
         self.fbWait.append(r)
      elif self.cfg['prqMode'] in ('replay', 'wakeall'):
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
      if r.path == 'overflow' and ((self.cfg['prqRelease'] == 'grant' and self.cfg['prqMode'] == 'claim7') or
                                   (self.cfg['prqMode'] == 'wakeall' and self.cfg['wakePrqHold'] == 'grant')):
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
         g = r.fbGrant
         if r.path == 'overflow' and c['prqMode'] == 'wakeall' and c['replayL2Trip']:
            g += c['l2Pipe']           # the replay (now with its FB) must reach the L2 before the L2 can fill the FB
         r.l1Data = max(r.l2Data, g) + c['l2ToL1']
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
         elif r.fbGrant is not None:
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
      elif c['prqMode'] == 'wakeall':
         nf = nFb - len(self.fb)
         self.dbg['freed'] = self.dbg.get('freed', 0) + nf
         self._arrive(clock)
      if c['prqRelease'] == 'data':                                                      # lines handed to an FB
         self.prq = {r for r in self.prq if r.fbGrant is None or r.l2Data is None or max(r.fbGrant, r.l2Data) > clock}
      while self.xq and self.xq[0][0] <= clock:                                          # data back in L2
         heapq.heappop(self.xq)
         self.outstanding -= 1
      while self.toL2 and self.toL2[0][0] <= clock:                                      # requests at the L2
         _, _, r = heapq.heappop(self.toL2)
         if r.level == 'L2':
            r.l2Data = clock
            self._picked(r)
            self._update(r)
         elif not r.toL1 and r.path == 'overflow' and c['dropT2OnXQFull'] and len(self.xq) >= c['nXQ']:
            r.level = 'drop'
            r.l2Data = clock
            self.prq.discard(r)
            self.inflight.pop(r.line, None)
         else:
            self.xqWait.append(r)
      while self.xqWait and len(self.xq) < c['nXQ']:                                     # XQ departures, in order
         r = self.xqWait.popleft()
         self.outstanding += 1                                                           # offcore request sent
         r.atXQ = clock
         r.l2Data = clock + (c['llcLat'] if r.level.startswith('LLC') else
                             c['memLat'] + self.rng.randint(-c['memLatJitter'], c['memLatJitter']))
         self.seq += 1
         heapq.heappush(self.xq, (r.l2Data, self.seq, r))
         self._fillL2(r.line)
         self._picked(r)
         self._update(r)
      while self.fillPending and self.fillPending[0][0] <= clock:                        # claim6: data in L2,
         self.fbWait.append(heapq.heappop(self.fillPending)[2])                          # the L1 fill needs an FB
      if c['prqMode'] == 'replay' or (c['prqMode'] == 'wakeall' and c['wakeStallAdmit'] == 'any'):
         self._admitStalledToPRQ(clock)
      elif c['fbArb'] == 'old' and c['prqMode'] != 'wakeall':
         self._grantWaiters(clock)

   def endCycle(self, clock):
      if self.cfg['prqMode'] == 'wakeall':
         self._wakeAndRedispatch(clock)
      if self.cfg['fbArb'] == 'new' and self.cfg['prqMode'] != 'replay':
         self._grantWaiters(clock)
      for line in [l for l, r in self.inflight.items()
                   if (r.l1Data if r.toL1 else r.l2Data) is not None and (r.l1Data if r.toL1 else r.l2Data) <= clock]:
         del self.inflight[line]
      self.samples[clock] = (len(self.fb), len(self.fbWait) + len(self.stalled) + len(self.blocked) + len(self.replays), len(self.xq), self.outstanding, len(self.prq),
                             sum(1 for r in self.fb if r.path == 'overflow'), len(self.replays), len(self.blocked) + len(self.stalled),
                             (len(self.blocked) + (len(self.stalled) if self.cfg['sigStalled'] else 0)) if self.cfg['prqMode'] == 'wakeall' else
                             len(self.blocked) + sum(1 for x in self.replays if x[2].path == 'overflow'),
                             len(self.woken) + len(self.replays))   # x[8]: homeless (went through the PRQ, no FB yet; in-flight replays included) = fb_full signal

   def _picked(self, r):
      """the L2 has taken the request (L2 hit, or an XQ entry); claim6: its PRQ entry is freed and, for an
      L1-bound line, the L2 will ask for an FB once the data is in L2"""
      if (self.cfg['prqMode'] in ('claim6', 'replay') or (self.cfg['prqMode'] == 'wakeall' and self.cfg['wakePrqHold'] == 'l2')) and r.path == 'overflow':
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

   def _arrive(self, clock):
      """'wakeall': re-dispatched uops reaching the FB this cycle take a free FB (a homeless one: its FB grant, which
      looks up the L2 again; a stalled one: sent now as a direct miss) or find the FBs full and get block code
      DCU_BLK again"""
      c = self.cfg
      while self.replays and self.replays[0][0] <= clock:
         r = heapq.heappop(self.replays)[2]
         if len(self.fb) < c['nFB']:
            if r.path == 'overflow':
               self.dbg['grant_redisp'] = self.dbg.get('grant_redisp', 0) + 1
               self._grant(r, clock)
            else:
               self._direct(r, clock)
         elif r.path is None and len(self.prq) < c['nPRQ']:
            self._overflow(r, clock)                 # a stalled uop finds the FBs full but a PRQ entry free: homeless now
         else:
            r.tries += 1
            if r.path == 'overflow':
               heapq.heappush(self.blocked, ((r.rnd, r.t), r))
            else:
               self.stalled.appendleft(r)        # oldest stalled re-blocks at the front (stalled are in program order)
               self.stalled = deque(sorted(self.stalled, key=lambda x: (x.rnd, x.t)))

   def _wakeAndRedispatch(self, clock):
      """'wakeall' (Intel P6 MOB, US5724536): at the end of a cycle in which an FB is free (not taken by this
      cycle's loads), the single 'FBs not full' signal resets every DCU_BLK block code to NONE; the MOB then
      re-dispatches the oldest ready (woken) uops, wakeRedisp per cycle, each reaching the FB replayDelay later."""
      c = self.cfg
      if len(self.fb) < c['nFB'] and not (self.blocked or self.stalled):
         self.dbg['free_noblk'] = self.dbg.get('free_noblk', 0) + 1
      wakeStalled = self.stalled and ((c['stallWake'] == 'fb' and len(self.fb) < c['nFB']) or
                                      (c['stallWake'] == 'prq' and len(self.prq) < c['nPRQ']))
      if len(self.fb) < c['nFB'] and self.blocked:
         self.nWake += 1
         for _, r in self.blocked:
            heapq.heappush(self.woken, ((r.rnd, r.t), r))
         self.blocked = []
      if wakeStalled:
         for r in self.stalled:
            heapq.heappush(self.woken, ((r.rnd, r.t), r))
         self.stalled = deque()
      n = c['wakeRedisp']
      if c['wakeNewPrio'] and self.lastAccess == clock:
         n -= 1
      for _ in range(n):
         if not self.woken:
            break
         r = heapq.heappop(self.woken)[1]
         self.nRedisp += 1
         self.seq += 1
         heapq.heappush(self.replays, (clock + c['replayDelay'], self.seq, r))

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
      a['sig_mean'] = sum(x[8] for x in s) / n
      a['woken_mean'] = sum(x[9] for x in s) / n
      import os
      if os.environ.get('MEMTRACE'):
         import json as _j
         _j.dump({str(k): v for k, v in self.samples.items() if t0 <= k <= t1}, open(os.environ['MEMTRACE'], 'w'))
      a['wakes'] = self.nWake; a['redisp'] = self.nRedisp; a['dbg'] = self.dbg
      # cf. l1d_pend_miss.fb_full (one yes/no signal, event 0x48/0x2): on while some uop is blocked for want of an FB
      # (a woken uop whose replay is on its way is not blocked); _periods = its off -> on transitions (cmask 1, edge)
      a['fb_sig_frac'] = sum(1 for x in s if x[8] > 0) / n
      a['fb_sig_periods_per_cycle'] = sum(1 for x0, x1 in zip(s, s[1:]) if x1[8] > 0 and x0[8] == 0) / n
      miss = [r for r in self.reqs if firstRnd <= r.rnd <= lastRnd and r.l2Data is not None
              and not r.level.startswith('L2') and r.level != 'drop']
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
            lat = sorted(r.done - r.t for r in rk if r.done is not None)
            if lat:
               a[f'{k}_lat_med'] = lat[len(lat) // 2]; a[f'{k}_lat_mean'] = sum(lat) / len(lat)
               a[f'{k}_lat_p90'] = lat[int(len(lat) * 0.9)]; a[f'{k}_lat_max'] = lat[-1]
               a[f'{k}_lat_all'] = lat
            a[f'{k}_late_of_ovf'] = sum(1 for r in o if r.l2Data <= r.fbGrant + self.cfg['l2Pipe']) / max(1, len(o))
            a[f'{k}_tries'] = sum(r.tries for r in o) / max(1, len(o))   # failed replays per overflowed miss
            a[f'{k}_late'] = sum(1 for r in o if r.l2Data <= r.fbGrant + self.cfg['l2Pipe']) / len(rk)
      return out


def prefetchHintOf(instr):
   s = instr.instrStr.upper()
   for h in ('PREFETCHT0', 'PREFETCHT1', 'PREFETCHT2', 'PREFETCHNTA', 'PREFETCHW'):
      if s.startswith(h):
         return {'PREFETCHT0': 't0', 'PREFETCHT1': 't1', 'PREFETCHT2': 't2', 'PREFETCHNTA': 'nta', 'PREFETCHW': 't0'}[h]
   return None
