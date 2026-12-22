"""Interactive, cycle-by-cycle view of the simulator (scripts/run_emulator is the entry point).

Shows, every cycle: the code, the architectural registers (as of the oldest unretired instruction), memory, the
front end (IDQ), the ROB (every entry, with its state and why the head waits), the scheduler (RS), the load and
store buffers, the scheduler ports (per port: uops waiting, a dispatch timeline, utilization), and the memory model
(fill buffers, PRQ, XQ, the queues in front of them, the caches).

Keys: space/s = 1 cycle, n = until the next retire, i = next iteration (round), c = continue (to a breakpoint or
the end), g = go N cycles, b = breakpoint on an instruction (stops when an instance of it retires), x = memory
address to show (e.g. buf+0x40, rsp, rdi+64), Tab = pick a column (marked *), up/down (j/k), PgUp/PgDn,
Home = scroll it (^n / vn = lines hidden above / below), f = fill buffers compact (2 per line) / full, r = ROB/requests panel toggle,
p = play / pause (one cycle per second; + / - = faster / slower), h = help, q = quit.  Non-interactive: --dump N prints the screen after N cycles."""
import argparse, copy, curses, importlib, json, os, re, subprocess, sys, tempfile, threading
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import buildpath  # noqa: F401  (puts build/ on sys.path: xed, instrData)
import xed
import uiCA
from uiCA import (getInstructions, adjustLatenciesAndAddMergeUops, computeUopProperties, ReorderBuffer, Scheduler,
                  FrontEnd, LoadStoreQueue, allRetired, allPorts, ALUPorts)
from microArchConfigs import MicroArchConfigs
import memsys
import execstate
import branchpred

REGS = execstate.SNAP_REGS
DEFAULT_STATE = {
   # a cold 1 GiB buffer at rdi (and rsi = its size in lines - 1, a mask); every other register 0
   "config": {"preset": "XMAX_hbm"},
   "registers": {"rdi": "buf", "rsi": (1 << 24) - 1},
   "memory": {"buf": {"size": 1 << 30, "warm": False, "init": [{"kind": "random", "seed": 1, "elem": 8}]}},
   "run": {"maxRounds": 200},
}
PORT_HIST = 64                       # cycles of dispatch history kept per port
IDX_CHARS = '0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ'   # CODE index -> timeline character


def portUnits(arch):
   """port -> functional unit label (Intel port layout: SNB..CFL 6/8 ports, ICL/EMR 10/12)"""
   ports = allPorts[arch]
   if len(ports) <= 8:
      mem = {'2': 'LD/STA', '3': 'LD/STA', '4': 'STD', '7': 'STA'}
   else:
      mem = {'2': 'LD', '3': 'LD', 'A': 'LD', '4': 'STD', '9': 'STD', '7': 'STA', '8': 'STA'}
   return {p: 'ALU' if p in ALUPorts[arch] else mem.get(p, '') for p in ports}


def portSlot(u):
   """the port whose dispatch slot the uop takes: uiCA's Scheduler dispatches divider uops (readyDivUops) through
   port 0, whatever their actualPort"""
   return '0' if u.prop.divCycles else u.actualPort


# ----------------------------------------------------------------------------------------------------- simulation
class Sim:
   """runSimulation's loop (uiCA.py), one cycle per step(), with the state kept for display."""

   def __init__(self, objFile, state, arch='EMR', smt=False, stateDir='.', branchPredictor=None, mispredictPenalty=None):
      cfg = MicroArchConfigs[arch]
      if smt:
         cfg = copy.deepcopy(cfg)
         for k in ('RBWidth', 'LBWidth', 'SBWidth', 'IDQWidth'):
            setattr(cfg, k, getattr(cfg, k) // 2)
      self.cfg = cfg
      raw = objFile.endswith('.bin')          # raw code bytes (e.g. a traced function, uiCA -raw)
      disas = xed.disasFile(objFile, chip=cfg.XEDName, raw=raw, useIACAMarkers=False)
      self.instructions = getInstructions(disas, cfg, importlib.import_module('instrData.' + cfg.name + '_data'),
                                          0, False, False)
      if not self.instructions:
         raise SystemExit('no instructions found in ' + objFile)
      adjustLatenciesAndAddMergeUops(self.instructions, cfg)
      computeUopProperties(self.instructions)

      if 'trace' in state:                    # native trace (steptrace): replay it instead of emulating
         import tracestate
         self.execution = tracestate.TraceExecution(state, self.instructions, stateDir)
      else:
         execstate.Execution.CHUNK = 64       # keep the functional emulator close to the fetch point
         self.execution = execstate.Execution(state, self.instructions, stateDir)
      self.execution.snapRegs = True
      regions = {n: {'size': r.size, 'warm': r.warm} for n, r in self.execution.regions.items()}
      self.mem = memsys.MemSystem(state.get('config', 'XMAX_hbm'), regions, self.execution.bases)
      self.initRegs = tuple(self.execution.reg(r) for r in REGS)

      self.retireQueue = deque()
      self.lsq = LoadStoreQueue(cfg) if (cfg.LBWidth is not None or cfg.SBWidth is not None) else None
      self.rb = ReorderBuffer(self.retireQueue, cfg, self.lsq)
      self.sched = Scheduler(cfg, self.mem)
      self.perfEvents = {}
      bp = branchPredictor or state.get('branchPredictor', 'none')
      predictor = branchpred.Predictor(bp) if bp != 'none' else None
      if mispredictPenalty is None:
         mispredictPenalty = state.get('mispredictPenalty', cfg.mispredictPenalty)
      self.fe = FrontEnd(self.instructions, self.rb, self.sched, cfg, not self.instructions[-1].isBranchInstr, 0,
                         'diff', self.perfEvents, False, self.execution, predictor, mispredictPenalty or 0)
      self.nMispLogged = 0
      self.fe.renamer.memSys = self.mem
      if self.lsq is not None:
         self.lsq.concreteStoreDict = self.fe.renamer.concreteStoreDict

      self.clock = 0
      self.done = False
      self.nRetired = 0              # instructions
      self.nRetiredUops = 0
      self.lastRetiredRegs = None    # registers after the youngest retired instruction (if known)
      self.retiredThisCycle = []     # instruction instances
      self.log = deque(maxlen=2000)  # (clock, text)
      self.seqOf = {}                # id(instrI) -> program-order number
      self.nSeen = 0
      self.roundStart = {}           # round -> first cycle one of its instructions retired
      self.ports = allPorts[cfg.name]
      self.portUnit = portUnits(cfg.name)
      self.instrIdx = {id(ins): k for k, ins in enumerate(self.instructions)}
      self.portHist = {p: deque(maxlen=PORT_HIST) for p in self.ports}   # per cycle: timeline character
      self.portLast = dict.fromkeys(self.ports)       # uop dispatched on the port in the last cycle (or None)
      self.portHeld = dict.fromkeys(self.ports, 0)    # ready uops left undispatched on the port in the last cycle
      self.portBusy = dict.fromkeys(self.ports, 0)    # cycles the port dispatched a uop
      self.portWait = dict.fromkeys(self.ports, 0)    # cycles a ready uop was left waiting on the port

   def seq(self, instrI):
      gen = self.fe.allGeneratedInstrInstances
      while self.nSeen < len(gen):
         self.seqOf[id(gen[self.nSeen])] = self.nSeen
         self.nSeen += 1
      return self.seqOf.get(id(instrI), -1)

   def step(self):
      if self.done:
         return
      clock = self.clock
      self.mem.tick(clock)
      nReqBefore = len(self.mem.reqs)
      try:
         self.fe.cycle(clock)
      except Exception as e:      # a simulator error (e.g. uiCA's front end on some loop ends): stop, keep the view
         self.done = True
         self.log.append((clock, 'SIMULATOR ERROR: {}: {}'.format(type(e).__name__, e)))
         return
      self.mem.endCycle(clock)
      self.recordPorts()
      self.retiredThisCycle = []
      while self.retireQueue:
         fused = self.retireQueue.popleft()
         self.nRetiredUops += 1
         u = fused.getUnfusedUops()[0]
         instrI = u.instrI
         if not self.retiredThisCycle or self.retiredThisCycle[-1] is not instrI:
            self.retiredThisCycle.append(instrI)
      for instrI in self.retiredThisCycle:
         self.nRetired += 1 + (1 if instrI.instr.macroFusedWithNextInstr else 0)
         self.roundStart.setdefault(instrI.rnd, clock)
      if self.fe.mispredBranch is not None and getattr(self.fe.mispredBranch, '_logged', None) is None:
         self.fe.mispredBranch._logged = True
         b = self.fe.mispredBranch.getUnfusedUops()[0].instrI
         self.log.append((clock, 'MISPREDICT branch +0x{:x} (instr #{}, {}): front end stalls until it executes + {}'.format(
            b.address, self.seq(b), 'taken' if getattr(b, 'taken', False) else 'not taken', self.fe.mispredictPenalty)))
      while self.nMispLogged < len(self.fe.mispredEvents):
         b, inIDQ, ex, resume = self.fe.mispredEvents[self.nMispLogged]
         self.nMispLogged += 1
         self.log.append((clock, 'resolve  branch +0x{:x}: entered IDQ @{}, executed @{} (wait {}), delivery resumes @{}'.format(
            b.address, inIDQ, ex, ex - inIDQ, resume)))
      for r in self.mem.reqs[nReqBefore:]:
         self.log.append((clock, 'miss  {} line {} -> {} ({})'.format(r.kind, self.fmtLine(r.line), r.level, r.path)))
      if self.retiredThisCycle:
         q = [self.seq(i) for i in self.retiredThisCycle]
         self.log.append((clock, 'retire {} instr #{}..#{} ({})'.format(len(q), min(q), max(q),
                          ', '.join(i.instr.asm.split()[0] for i in self.retiredThisCycle))))
      if self.fe.done and not self.fe.IDQ and allRetired(self.fe.allGeneratedInstrInstances):
         self.done = True
         self.log.append((clock, 'program finished'))
      self.clock += 1

   def recordPorts(self):
      """after the scheduler's cycle: uopsDispatchedInPrevCycle = this cycle's dispatches, readyQueue = ready leftovers"""
      sc = self.sched
      disp = {portSlot(u): u for u in sc.uopsDispatchedInPrevCycle}
      for p in self.ports:
         u = disp.get(p)
         held = len(sc.readyQueue[p]) + (len(sc.readyDivUops) if p == '0' else 0)
         self.portLast[p], self.portHeld[p] = u, held
         if u is not None:
            self.portBusy[p] += 1
            k = self.instrIdx.get(id(u.prop.instr), -1)
            ch = IDX_CHARS[k] if 0 <= k < len(IDX_CHARS) else '*'
         else:
            ch = '!' if held else '.'
         if held:
            self.portWait[p] += 1
         self.portHist[p].append(ch)

   # helpers for display -------------------------------------------------------------------------------
   def fmtLine(self, line):
      return self.fmtAddr(line * memsys.LINE)

   def fmtAddr(self, a):
      for name, base in self.execution.bases.items():
         size = self.execution.regions[name].size
         if base <= a < base + size:
            return '{}+{:#x}'.format(name, a - base)
      return '{:#x}'.format(a)

   def archRegs(self):
      """registers as of the oldest instruction not yet retired (= after the youngest retired one)"""
      if self.rb.uops:
         r = getattr(self.rb.uops[0].getUnfusedUops()[0].instrI, 'regsBefore', None)
         if r is not None:
            return r, 'before ROB head'
      if self.fe.IDQ:
         r = getattr(self.fe.IDQ[0].getUnfusedUops()[0].instrI, 'regsBefore', None)
         if r is not None:
            return r, 'before IDQ head'
      if self.done or self.nRetired == 0:
         if self.nRetired == 0:
            return self.initRegs, 'initial'
         return tuple(self.execution.reg(r) for r in REGS), 'final'
      for instrI in reversed(self.fe.allGeneratedInstrInstances):
         r = getattr(instrI, 'regsBefore', None)
         if r is not None and not all(fu.retired is not None for lu in instrI.uops for fu in lu.getFusedUops()):
            return r, 'before oldest unretired'
      return tuple(self.execution.reg(r) for r in REGS), 'emulator'

   def readMem(self, addr, n):
      try:
         return self.execution.readMem(addr, n)
      except Exception:
         return None


def uopState(u, clock, sched):
   """short state of one unfused uop and a reason"""
   if u.executed is not None and u.executed < clock:
      return 'done', ''
   if u.dispatched is not None:
      if u.memReq is not None and not (u.executed is not None):
         r = u.memReq
         lvl = {'MEM': 'HBM', 'MEM*': 'HBM, no FB'}.get(r.level, r.level)
         eta = ', back in {}'.format(r.done - clock) if r.done is not None and r.done > clock else ''
         return 'mem', '{} waited {}{}'.format(lvl, clock - u.dispatched, eta)
      if u.executed is not None:
         return 'exec', 'p{} done in {}'.format(u.actualPort, u.executed - clock)
      return 'exec', 'p{}'.format(u.actualPort)
   if u in sched.blockedLoads:
      return 'FBwait', 'ready, no fill buffer'
   if u.readyForDispatch is not None and u.readyForDispatch <= clock:
      return 'ready', 'waiting for port ' + ''.join(u.prop.possiblePorts or [])
   if not u.prop.possiblePorts or u.eliminated:
      return 'done', 'no port (eliminated)'
   return 'deps', 'operands not ready'


# ----------------------------------------------------------------------------------------------------- rendering
B, R_, G, Y, C, M, DIM = 'bold', 'red', 'green', 'yellow', 'cyan', 'magenta', 'dim'


def bar(n, cap, width=20):
   cap = max(cap, 1)
   k = min(width, round(width * n / cap))
   return '[' + '#' * k + '.' * (width - k) + '] {:>3}/{}'.format(n, cap)


class View:
   def __init__(self, sim):
      self.sim = sim
      self.robScroll = 0
      self.memAddr = None
      self.memExpr = 'rsp'
      self.prevRegs = None
      self.curRegs = None
      self.breaks = set()
      self.msg = 'h = help'
      self.showReqs = False
      self.compactFB = True        # f: two fill buffers per line (no address)
      self.scroll = [0, 0, 0]      # per column: left, ROB, right
      self.focus = 1               # Tab: which column the arrows / PgUp / PgDn scroll

   # each panel -> list of (text, color)
   def header(self):
      s = self.sim
      ipc = s.nRetired / s.clock if s.clock else 0
      st = 'FINISHED' if s.done else 'running'
      return [('cycle {:<7} retired instr {:<7} uops {:<7} IPC {:.2f}   round {}   {}   {}{}'.format(
         s.clock, s.nRetired, s.nRetiredUops, ipc, max(s.roundStart) if s.roundStart else 0, st,
         s.cfg.name, ' (SMT: half ROB/LB/SB/IDQ)' if s.cfg.RBWidth < 400 else ''), B)]

   def code(self):
      s = self.sim
      head = s.rb.uops[0].getUnfusedUops()[0].instrI.instr if s.rb.uops else None
      inflight = {}
      for fu in s.rb.uops:
         i = fu.getUnfusedUops()[0].instrI
         inflight[id(i.instr)] = inflight.get(id(i.instr), set()) | {id(i)}
      out = [('CODE  (n = instances in the ROB, * = breakpoint, > = ROB head)', B)]
      for k, ins in enumerate(s.instructions):
         n = len(inflight.get(id(ins), ()))
         mark = '>' if ins is head else ' '
         bp = '*' if k in self.breaks else ' '
         col = Y if ins is head else (C if n else None)
         if ins.macroFusedWithPrevInstr:
            out.append(('{}{}{:>2} {:<34} (macro-fused into {})'.format(mark, bp, k, ins.asm[:34], k - 1), DIM))
            continue
         out.append(('{}{}{:>2} {:<34} n={:<3} uops={}'.format(mark, bp, k, ins.asm[:34], n, ins.retireSlots), col))
      return out

   def regs(self):
      s = self.sim
      vals, where = s.archRegs()
      if vals != self.curRegs:
         self.prevRegs, self.curRegs = self.curRegs, vals
      out = [('REGISTERS (architectural: {}; yellow = changed)'.format(where), B)]
      row = []
      for k, name in enumerate(REGS):
         v = vals[k]
         ch = self.prevRegs is not None and self.prevRegs[k] != v
         row.append(('{:>6} {:016x}'.format(name, v), Y if ch else None))
         if len(row) == 2 or k == len(REGS) - 1:
            out.append(('   '.join(t for t, _ in row), Y if any(c for _, c in row) else None))
            row = []
      return out

   def resolve(self, expr):
      s = self.sim
      vals, _ = s.archRegs()
      env = dict(zip(REGS, vals))
      env.update(s.execution.bases)
      try:
         return int(eval(expr, {'__builtins__': {}}, env)) & ((1 << 64) - 1)
      except Exception:
         return None

   def memory(self, rows=8):
      s = self.sim
      a = self.resolve(self.memExpr)
      out = [('MEMORY  x {} = {}   (contents: functional emulator, may be ahead of retirement)'.format(
         self.memExpr, s.fmtAddr(a) if a is not None else '?'), B)]
      if a is None:
         return out + [('  cannot evaluate', R_)]
      a &= ~0xf
      for r in range(rows):
         b = s.readMem(a + 16 * r, 16)
         line = (a + 16 * r) // memsys.LINE
         where = ''
         if line in s.mem.L1.sets.get(line % s.mem.L1.nSets, {}):
            where = 'L1'
         elif line in s.mem.inflight:
            where = 'in flight'
         txt = '{:#014x} '.format(a + 16 * r) + (' '.join('{:02x}'.format(x) for x in b) if b else '  (unmapped)')
         out.append((txt + '  ' + where, None))
      return out

   def pipeline(self):
      s = self.sim
      c = s.cfg
      out = [('PIPELINE', B)]
      out.append(('  IDQ  ' + bar(len(s.fe.IDQ), c.IDQWidth), None))
      out.append(('  ROB  ' + bar(len(s.rb.uops), c.RBWidth), R_ if s.rb.isFull() else None))
      out.append(('  RS   ' + bar(len(s.sched.uops), c.RSWidth), R_ if s.sched.isFull() else None))
      if s.lsq is not None:
         out.append(('  LB   ' + bar(s.lsq.nLoads, c.LBWidth or 0), R_ if s.lsq.lbFull() else None))
         out.append(('  SB   ' + bar(s.lsq.nStores, c.SBWidth or 0), R_ if s.lsq.sbFull() else None))
      ev = s.perfEvents.get(s.clock - 1, {})
      if ev:
         out.append(('  stalls this cycle: ' + ' '.join(sorted(ev)), R_))
      if s.retiredThisCycle:
         out.append(('  retired last cycle: ' + ', '.join(i.instr.asm.split()[0] for i in s.retiredThisCycle), G))
      return out

   def ports(self, width):
      s, sc = self.sim, self.sim.sched
      n = max(8, min(PORT_HIST, width - 50))
      clk = max(s.clock, 1)
      rs = dict.fromkeys(s.ports, 0)
      for u in sc.uops:
         rs[portSlot(u)] += 1
      out = [('PORTS  (timeline: CODE index dispatched, . idle, ! ready but held)', B)]
      out.append(('  port unit    RS rdy {:<{}} busy wait  last cycle'.format('<- {} cycles'.format(n), n), DIM))
      for p in s.ports:
         u, held = s.portLast[p], s.portHeld[p]
         if u is not None:
            now, col = '{} #{}'.format(u.prop.instr.asm.split()[0], s.seq(u.instrI)), C
         elif held:
            fb = sum(1 for _, q in sc.readyQueue[p] if q in sc.blockedLoads)
            now, col = '{} held{}'.format(held, ' (no FB)' if fb == held else ''), R_
         else:
            now, col = '', (None if rs[p] else DIM)
         out.append(('  p{:<3} {:<6} {:>3} {:>3} {:>{}} {:>3}% {:>3}%  {}'.format(
            p, s.portUnit[p], rs[p], held, ''.join(s.portHist[p])[-n:], n,
            round(100 * s.portBusy[p] / clk), round(100 * s.portWait[p] / clk), now), col))
      nNow = sum(1 for p in s.ports if s.portLast[p] is not None)
      out.append(('  dispatched: {}/{} ports last cycle, {:.2f} uops/cycle so far'.format(
         nNow, len(s.ports), sum(s.portBusy.values()) / clk), None))
      return out

   def rob(self, rows):
      s = self.sim
      out = [('ROB  oldest first  (#seq round | instr | uop states)', B)]
      entries = list(s.rb.uops)
      if entries:
         st, why = uopState(entries[0].getUnfusedUops()[-1], s.clock, s.sched)
         for u in entries[0].getUnfusedUops():
            st, why = uopState(u, s.clock, s.sched)
            if st != 'done':
               break
         out.append(('  head waits: {} {}'.format(st, why) if st != 'done' else '  head is done: retires next cycle',
                     R_ if st in ('mem', 'FBwait') else Y))
      self.robScroll = max(0, min(self.robScroll, max(0, len(entries) - rows + 2)))
      colors = {'done': G, 'mem': M, 'FBwait': R_, 'exec': C, 'ready': Y, 'deps': DIM}
      for fu in entries[self.robScroll:self.robScroll + rows - 2]:
         us = fu.getUnfusedUops()
         i = us[0].instrI
         parts, col = [], None
         for u in us:
            st, why = uopState(u, s.clock, s.sched)
            parts.append(st + ('(' + why + ')' if why and st in ('mem', 'exec') else ''))
            col = col or (colors.get(st) if st != 'done' else None)
         addr = ''
         if getattr(i, 'memAddrs', None):
            addr = ' @' + s.fmtAddr(i.memAddrs[0])
         out.append(('  #{:<6} r{:<4} {:<26} {}{}'.format(s.seq(i), i.rnd, i.instr.asm[:26], ' '.join(parts), addr)[:110],
                     col or G))
      if len(entries) > self.robScroll + rows - 2:
         out.append(('  ... {} more (down/PgDn)'.format(len(entries) - self.robScroll - rows + 2), DIM))
      return out

   def reqName(self, r):
      return '{} {}'.format(r.kind, self.sim.fmtLine(r.line))

   def memsys(self):
      s, m = self.sim, self.sim.mem
      c, t = m.cfg, s.clock
      out = [('MEMORY SYSTEM  ({}: memLat {} c, L1 {} / L2 {} / LLC {} c)'.format(
         'XMAX', c['memLat'], c['L1Lat'], c.get('L2Lat', '?'), c['llcLat']), B)]
      fbid = c['prqMode'] == 'fbid'
      out.append(('  LFB  ' + bar(len(m.fb), c['nFB']), R_ if len(m.fb) >= c['nFB'] else None))
      if fbid:
         nH = sum(len(q) for q in m.fbq) + len(m.gq)
         nHF = sum(1 for r in m.fbOcc if r is not None and r.path == 'overflow')
         out.append(('  homeless: {} waiting for their tagged FB; FBs held by homeless fills {}/{} '
                     '(>= {}: a freed FB goes to new misses first for {} c)'.format(nH, nHF, c['nFB'], c['homelessMax'],
                     c['fbidWindow']), R_ if nHF >= c['homelessMax'] else None))
         if c.get('fbidPRQ', 0) > 0:
            out.append(('  PRQ  ' + bar(len(m.prq), c['fbidPRQ']) + '  (homeless misses sent to L2, until the line is in L2; '
                        'full: new misses stall unsent)', R_ if len(m.prq) >= c['fbidPRQ'] else None))
      else:
         out.append(('  PRQ  ' + bar(len(m.prq), c['nPRQ']) + '  (overflow: misses waiting for an FB)', R_ if len(m.prq) >= c['nPRQ'] else None))
      out.append(('  XQ   ' + bar(len(m.xq), c['nXQ']) + '  (L2 misses to the mesh)', R_ if len(m.xq) >= c['nXQ'] else None))
      if c.get('xqWaitMax', -1) >= 0:
         out.append(('  L2Q  ' + bar(len(m.xqWait), c['xqWaitMax']) + '  (L2 miss queue in front of the XQ)',
                     R_ if len(m.xqWait) >= c['xqWaitMax'] else None))
      out.append(('  waiting: FB {}  XQ {}  stalled {}  to L2 {}  outstanding {}'.format(
         len(m.fbWait), len(m.xqWait), len(m.stalled) + len(m.stallq), len(m.toL2), m.outstanding), None))
      out.append(('  fill buffers{}:'.format(' (+n = homeless requests tagged with this FB ID)' if fbid else ''), None))
      slots = m.fbOcc if fbid else (m.fb + [None] * c['nFB'])[:c['nFB']]
      def fbCell(k):
         r = slots[k]
         tag = ' +{}'.format(len(m.fbq[k])) if fbid and m.fbq[k] else ''
         if r is None:
            return '[{:>2}] free{}'.format(k, tag), DIM
         left = 'in {:>3}'.format(r.l1Data - t) if r.l1Data and r.l1Data > t else 'fill  '
         if self.compactFB:
            return '[{:>2}] {:<4} {:<3} age{:>4} {}{}'.format(k, r.kind[2:] if r.kind != 'ld' else 'ld',
                   'hom' if r.path == 'overflow' else 'dir', t - (r.fbGrant or r.t), left, tag), M
         return '[{:>2}] {:<30} {:<4} {:<8} age {:>4}  {}{}'.format(k, self.reqName(r), r.level, r.path or '',
                t - (r.fbGrant or r.t), left, tag), M
      if self.compactFB:
         for k in range(0, c['nFB'], 2):
            a, ca = fbCell(k)
            b, cb = fbCell(k + 1) if k + 1 < c['nFB'] else ('', None)
            out.append(('   {:<34} {}'.format(a, b), ca if ca == M or cb != M else cb))
      else:
         for k in range(c['nFB']):
            txt, col = fbCell(k)
            out.append(('   ' + txt, col))
      if self.showReqs:
         xs = sorted(m.xq, key=lambda e: e[0])
         out.append(('  XQ entries (data back in):', None))
         for l2Data, _, r in xs[:12]:
            out.append(('   {:<30} {:<4} back in {:>4}'.format(self.reqName(r), r.level, l2Data - t), C))
         if len(xs) > 12:
            out.append(('   ... {} more'.format(len(xs) - 12), DIM))
      L1 = sum(len(v) for v in m.L1.sets.values())
      L2 = sum(len(v) for v in m.L2.sets.values())
      LLC = sum(len(v) for v in m.LLC.sets.values())
      out.append(('  caches (lines held): L1 {}  L2 {}  LLC {}   misses so far: {}'.format(L1, L2, LLC, len(m.reqs)), None))
      return out

   def logPanel(self, rows):
      out = [('EVENTS', B)]
      for clk, txt in list(self.sim.log)[-(rows - 1):]:
         out.append(('  {:>6} {}'.format(clk, txt), G if txt.startswith('retire') else (M if txt.startswith('miss') else None)))
      return out

   def help(self):
      return [(l, None) for l in __doc__.split('\n')]

   def screen(self, H, W):
      """-> list of columns, each a list of (text, color); laid out left to right"""
      left = self.header() + [('', None)] + self.code() + [('', None)] + self.regs() + [('', None)] + self.memory()
      rw = W - 156 if W >= 220 else (W - 58 if W >= 140 else W)    # right column width (tui's layout)
      right = self.pipeline() + [('', None)] + self.ports(rw) + [('', None)] + self.memsys()
      robRows = max(8, H - len(left) - 4)
      left += [('', None)] + self.logPanel(max(4, H - len(left) - 2))
      mid = self.rob(10 ** 6)
      return [left, mid, right]

   def dump(self, H=60):
      cols = self.screen(H, 300)
      for name, col in zip(('', '', ''), cols):
         for t, _ in col:
            print(t)
         print('-' * 80)

   # stepping -----------------------------------------------------------------------------------------
   def runUntil(self, pred, limit=200000):
      s = self.sim
      for _ in range(limit):
         if s.done:
            return
         s.step()
         if any(s.instructions.index(i.instr) in self.breaks for i in s.retiredThisCycle):
            self.msg = 'breakpoint at cycle {}'.format(s.clock - 1)
            return
         if pred():
            return
      self.msg = 'stopped after {} cycles'.format(limit)


# ----------------------------------------------------------------------------------------------------- curses UI
def tui(stdscr, view):
   curses.curs_set(0)
   curses.start_color()
   curses.use_default_colors()
   names = {R_: curses.COLOR_RED, G: curses.COLOR_GREEN, Y: curses.COLOR_YELLOW, C: curses.COLOR_CYAN, M: curses.COLOR_MAGENTA}
   attr = {}
   for k, (n, col) in enumerate(names.items(), 1):
      curses.init_pair(k, col, -1)
      attr[n] = curses.color_pair(k)
   attr[B] = curses.A_BOLD
   attr[DIM] = curses.A_DIM
   helpOn = False
   playing, delay = False, 1000   # p: animation, one cycle per `delay` ms
   s = view.sim

   def prompt(q):
      H, W = stdscr.getmaxyx()
      curses.echo(); curses.curs_set(1)
      stdscr.addstr(H - 1, 0, q.ljust(W - 1)[:W - 1], curses.A_REVERSE)
      v = stdscr.getstr(H - 1, len(q), 60).decode().strip()
      curses.noecho(); curses.curs_set(0)
      return v

   while True:
      stdscr.erase()
      H, W = stdscr.getmaxyx()
      if helpOn:
         cols = [view.help()]
      else:
         cols = view.screen(H, W)
      widths = [64, 92, W] if W >= 220 else ([58, W - 58, 0] if W >= 140 else [W, 0, 0])
      x = 0
      if not helpOn and W < 220:
         # narrow terminal: left + ROB, memory system below the ROB
         cols = [cols[0], cols[1][:max(10, H // 2)] + [('', None)] + cols[2]]
      for ci, (col, w) in enumerate(zip(cols, widths)):
         if w <= 0:
            continue
         if not helpOn:
            view.scroll[ci] = max(0, min(view.scroll[ci], len(col) - (H - 1)))
            off = view.scroll[ci]
            more = len(col) - off - (H - 1)
            col = col[off:off + H - 1]
            mark = ('^{} '.format(off) if off else '') + ('v{}'.format(more) if more > 0 else '')
            if mark or ci == view.focus:
               try:
                  stdscr.addstr(0, x + max(0, min(w, W - x) - len(mark) - 4), ('*' if ci == view.focus else ' ') + mark + ' ',
                                curses.A_REVERSE if ci == view.focus else 0)
               except curses.error:
                  pass
         for y, (t, c) in enumerate(col[:H - 1]):
            try:
               stdscr.addstr(y, x, t[:max(0, min(w, W - x) - 1)], attr.get(c, 0))
            except curses.error:
               pass
         x += w
      try:
         stdscr.addstr(H - 1, 0, (' ' + ('PLAYING {:.3g} cycles/s  '.format(1000 / delay) if playing else '') + view.msg + '   [p] play/pause [+/-] speed [space] cycle [n] next retire [i] next round [c] continue [g] go N [b] break [x] memory [Tab/arrows/PgUp/PgDn] scroll [f] FB compact [r] XQ list [h] help [q] quit')[:W - 1], curses.A_REVERSE)
      except curses.error:
         pass
      stdscr.refresh()
      stdscr.timeout(delay if playing else -1)
      k = stdscr.getch()
      if playing and k == -1:            # timer tick: advance one cycle
         view.runUntil(lambda: True)
         if s.done or view.msg.startswith('breakpoint'):
            playing = False
         continue
      view.msg = ''
      if k == ord('p') or (playing and k == ord(' ')):
         playing = not playing and not s.done
         continue
      if k in (ord('+'), ord('=')):
         delay = max(20, delay // 2)
         continue
      if k == ord('-'):
         delay = min(4000, delay * 2)
         continue
      playing = False                    # any other key pauses, then acts
      if helpOn:
         helpOn = False
         continue
      if k in (ord('q'), 27):
         return
      elif k in (ord(' '), ord('s')):
         view.runUntil(lambda: True)
      elif k == ord('n'):
         view.runUntil(lambda: bool(s.retiredThisCycle))
      elif k == ord('i'):
         r0 = max(s.roundStart) if s.roundStart else -1
         view.runUntil(lambda: s.roundStart and max(s.roundStart) > r0)
      elif k == ord('c'):
         view.msg = 'running ...'
         view.runUntil(lambda: False, limit=10_000_000)
      elif k == ord('g'):
         v = prompt('go N cycles: ')
         if v.isdigit():
            end = s.clock + int(v)
            view.runUntil(lambda: s.clock >= end, limit=int(v) + 1)
      elif k == ord('b'):
         v = prompt('toggle breakpoint on instruction index (CODE panel): ')
         if v.isdigit() and int(v) < len(s.instructions):
            view.breaks ^= {int(v)}
      elif k == ord('x'):
         v = prompt('memory at (e.g. rsp, buf+0x40, rdi+rax): ')
         if v:
            view.memExpr = v
      elif k == ord('r'):
         view.showReqs = not view.showReqs
      elif k == ord('h'):
         helpOn = True
      elif k == 9:                       # Tab: next column to scroll
         nCols = 3 if W >= 220 else 2
         view.focus = (view.focus + 1) % nCols
      elif k == ord('f'):
         view.compactFB = not view.compactFB
      elif k in (curses.KEY_DOWN, ord('j')):
         view.scroll[view.focus] += 1
      elif k in (curses.KEY_UP, ord('k')):
         view.scroll[view.focus] = max(0, view.scroll[view.focus] - 1)
      elif k == curses.KEY_NPAGE:
         view.scroll[view.focus] += H - 4
      elif k == curses.KEY_PPAGE:
         view.scroll[view.focus] = max(0, view.scroll[view.focus] - (H - 4))
      elif k == curses.KEY_HOME:
         view.scroll[view.focus] = 0


def assemble(path):
   if path.endswith(('.o', '.bin')):
      return path
   out = tempfile.NamedTemporaryFile(suffix='.o', delete=False).name
   src = open(path).read()
   if '.intel_syntax' not in src and 'att_syntax' not in src:
      src = '.intel_syntax noprefix\n' + src
   tmp = out[:-2] + '.s'
   with open(tmp, 'w') as f:
      f.write(src + '\n')
   subprocess.run(['as', tmp, '-o', out], check=True)
   return out


def main():
   p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
   p.add_argument('kernel', help='assembly (.s, Intel syntax unless it says otherwise), object file (.o), or raw '
                  'code bytes (.bin, e.g. a traced function; use with a --state that has a "trace" entry)')
   p.add_argument('--state', help='initial registers and memory (format: src/execstate.py). Default: a cold 1 GiB '
                  '"buf" at rdi, rsi = 2^24 - 1, 200 rounds')
   p.add_argument('--arch', default='EMR')
   p.add_argument('--smt', action='store_true', help='sibling hyperthread active (ROB, LB, SB, IDQ halved)')
   p.add_argument('--rounds', type=int, help='stop after this many loop iterations')
   p.add_argument('--dump', type=int, metavar='N', help='print the screen after N cycles and exit (no UI)')
   p.add_argument('--tui', action='store_true', help='terminal (curses) view instead of the web view')
   p.add_argument('--web', action='store_true', help='web view (the default; kept for old commands)')
   p.add_argument('--branchPredictor', help='none (default), bimodal, gshare, tage: model branch mispredictions')
   p.add_argument('--mispredictPenalty', type=int, help='cycles from the branch executing to correct-path uops (default: uArch)')
   p.add_argument('--port', type=int, default=8765, help='web view: port (default 8765)')
   p.add_argument('--open', action='store_true', help='web view: also open it in the default browser')
   a = p.parse_args()
   state, sdir = DEFAULT_STATE, '.'
   if a.state:
      state, sdir = json.load(open(a.state)), os.path.dirname(os.path.abspath(a.state))
   state = copy.deepcopy(state)
   if a.rounds:
      state.setdefault('run', {})['maxRounds'] = a.rounds
   obj = assemble(a.kernel)
   sim = Sim(obj, copy.deepcopy(state), a.arch, a.smt, sdir, a.branchPredictor, a.mispredictPenalty)
   if not a.tui and a.dump is None:
      import webui
      if a.open:
         import webbrowser
         threading.Timer(1.0, webbrowser.open, ['http://127.0.0.1:{}/'.format(a.port)]).start()
      webui.serve(sim, a.port, factory=lambda: Sim(obj, copy.deepcopy(state), a.arch, a.smt, sdir,
                                                     a.branchPredictor, a.mispredictPenalty))
      return
   view = View(sim)
   if a.dump is not None:
      view.runUntil(lambda: sim.clock >= a.dump, limit=a.dump + 1)
      view.dump()
      return
   curses.wrapper(tui, view)


if __name__ == '__main__':
   main()
