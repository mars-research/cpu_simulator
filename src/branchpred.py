"""Branch-direction predictors for execution-driven simulation (-state).

uiCA's timing model sees only the correct path (the trace / emulator gives the executed instructions).
A misprediction is modeled in the front end (see FrontEnd.cycle): after the mispredicted branch enters
the IDQ, no younger (correct-path) uop is delivered until the branch uop has executed, plus
`penalty` cycles (redirect, RAT recovery, refetch from the DSB/MITE to the IDQ).  The wrong-path uops
themselves are not simulated: in the real core they occupy ROB/RS entries that are flushed, and their
effect on correct-path throughput is exactly this bubble.

Which executions mispredict is decided here, online over the executed branch stream:
  none     never (upstream uiCA behaviour)
  bimodal  per-branch 2-bit counters (always-guess-the-common-direction: the floor for a random branch)
  gshare   2-bit counters indexed by pc ^ global history
  tage     small TAGE: bimodal base + 4 tagged tables, geometric histories 8/16/32/64
Only conditional direct branches are predicted; jmp/call/ret are assumed correct (BTB/RSB hits).
"""
MASK = (1 << 64) - 1


class Bimodal:
   def __init__(self, bits=14):
      self.m = (1 << bits) - 1
      self.t = [2] * (1 << bits)  # weakly taken

   def predict(self, pc, hist):
      return self.t[pc & self.m] >= 2

   def update(self, pc, hist, taken):
      i = pc & self.m
      self.t[i] = min(3, self.t[i] + 1) if taken else max(0, self.t[i] - 1)


class Gshare(Bimodal):
   def __init__(self, bits=14, hbits=14):
      super().__init__(bits)
      self.hm = (1 << hbits) - 1

   def _i(self, pc, hist):
      return (pc ^ (hist & self.hm) * 0x9E37) & self.m

   def predict(self, pc, hist):
      return self.t[self._i(pc, hist)] >= 2

   def update(self, pc, hist, taken):
      i = self._i(pc, hist)
      self.t[i] = min(3, self.t[i] + 1) if taken else max(0, self.t[i] - 1)


class Tage:
   HIST = (8, 16, 32, 64)

   def __init__(self, bits=10, tagbits=9):
      self.base = Bimodal(13)
      self.m, self.tm = (1 << bits) - 1, (1 << tagbits) - 1
      # entry: [tag, ctr (-4..3, >=0 taken), useful]
      self.tab = [[[0, 0, 0] for _ in range(1 << bits)] for _ in self.HIST]
      self.bits = bits

   def _fold(self, hist, n, width):
      h, out = hist & ((1 << n) - 1), 0
      while h:
         out ^= h & ((1 << width) - 1)
         h >>= width
      return out

   def _idx(self, k, pc, hist):
      n = self.HIST[k]
      return (pc ^ (pc >> self.bits) ^ self._fold(hist, n, self.bits)) & self.m, \
             ((pc >> 2) ^ self._fold(hist, n, 9) * 3) & self.tm

   def _lookup(self, pc, hist):
      prov = alt = None
      for k in reversed(range(len(self.HIST))):
         i, tag = self._idx(k, pc, hist)
         if self.tab[k][i][0] == tag:
            if prov is None:
               prov = (k, i)
            elif alt is None:
               alt = (k, i)
               break
      return prov, alt

   def _predict(self, pc, hist):
      prov, alt = self._lookup(pc, hist)
      if prov is None:
         p = self.base.predict(pc, hist)
         return prov, alt, p, p, p
      e = self.tab[prov[0]][prov[1]]
      provpred = e[1] >= 0
      altpred = (self.tab[alt[0]][alt[1]][1] >= 0) if alt else self.base.predict(pc, hist)
      # USE_ALT_ON_NA: a newly allocated (weak, not yet useful) entry defers to the alternate prediction,
      # while the global useAlt counter says that this pays off
      newEntry = e[1] in (-1, 0) and e[2] == 0
      return prov, alt, provpred, altpred, (altpred if newEntry and self.useAlt >= 8 else provpred)

   useAlt = 8

   def predict(self, pc, hist):
      return self._predict(pc, hist)[4]

   def update(self, pc, hist, taken):
      prov, alt, provpred, altpred, final = self._predict(pc, hist)
      pred = final
      if prov is not None:
         e = self.tab[prov[0]][prov[1]]
         if e[1] in (-1, 0) and e[2] == 0 and provpred != altpred:
            self.useAlt = min(15, self.useAlt + 1) if altpred == taken else max(0, self.useAlt - 1)
         if provpred != altpred:
            pred_ = provpred
            e[2] = min(3, e[2] + 1) if pred_ == taken else max(0, e[2] - 1)
         e[1] = min(3, e[1] + 1) if taken else max(-4, e[1] - 1)
      if prov is None or alt is None:
         self.base.update(pc, hist, taken)
      if pred != taken:   # allocate in a longer table
         start = 0 if prov is None else prov[0] + 1
         for k in range(start, len(self.HIST)):
            i, tag = self._idx(k, pc, hist)
            if self.tab[k][i][2] == 0:
               self.tab[k][i] = [tag, 0 if taken else -1, 0]
               break
            self.tab[k][i][2] -= 1


class Predictor:
   KINDS = {'bimodal': Bimodal, 'gshare': Gshare, 'tage': Tage}

   def __init__(self, kind):
      self.impl = self.KINDS[kind]()
      self.hist = 0
      self.n = self.miss = 0

   def step(self, pc, taken):
      """returns True if this execution of the branch at pc mispredicts"""
      pred = self.impl.predict(pc, self.hist)
      self.impl.update(pc, self.hist, taken)
      self.hist = ((self.hist << 1) | int(taken)) & MASK
      self.n += 1
      miss = pred != taken
      self.miss += miss
      return miss


def isConditional(instr):
   a = instr.asm.split()[0].lower() if instr.asm else ''
   return instr.isBranchInstr and a.startswith('j') and a != 'jmp'
