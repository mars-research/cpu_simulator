"""Web front end of the learning view (src/learn.py): `run_emulator <kernel> --web [--port N]`.

A local HTTP server (standard library only, bound to 127.0.0.1) drives one learn.Sim; the page (webui.html) asks for
a JSON snapshot of every structure after each step. Endpoints:
  GET /                       the page
  GET /api/state              snapshot
  GET /api/step?n=N           N cycles (default 1), then snapshot
  GET /api/until?what=retire|round|end|cycle&n=C    run to the next retire / round / the end / cycle C (stops at a
                              breakpoint), then snapshot
  GET /api/until?what=goto&n=C   jump to cycle C, also backward (re-simulates from cycle 0; ignores breakpoints)
  GET /api/break?idx=K        toggle a breakpoint on CODE instruction K
  GET /api/mem?expr=E&n=B     B bytes at the address expression E (registers, region names, + - * numbers)
"""
import json, os, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import memsys
from learn import REGS, uopState, View

HERE = os.path.dirname(os.path.abspath(__file__))
MAX_ROWS = 4000        # entries per structure in one snapshot (the ROB is at most 512)


def _v(x):
   return x if x is None or isinstance(x, (int, float, str, bool)) else str(x)


class Snapshot:
   def __init__(self, view):
      self.view, self.sim = view, view.sim
      self.reqOwner = {}       # id(memsys.Req) -> (seq, asm) of the uop that made it

   # helpers -------------------------------------------------------------------------------------------
   def instrRef(self, instrI):
      s = self.sim
      return {'seq': s.seq(instrI), 'round': instrI.rnd, 'idx': s.instrIdx.get(id(instrI.instr), -1),
              'asm': instrI.instr.asm}

   def req(self, r, extra=None):
      s, t = self.sim, self.sim.clock
      own = self.reqOwner.get(id(r))
      d = {'kind': r.kind, 'addr': s.fmtLine(r.line) if r.line >= 0 and r.line < (1 << 52) else 'line {:#x}'.format(r.line),
           'level': r.level, 'path': r.path, 'fbId': getattr(r, 'fbId', None),
           'by': '#{} {}'.format(*own) if own else ('L2 eviction' if r.kind == 'wb' else ''),
           'issued': r.t, 'age': t - r.t,
           'fbGrant': r.fbGrant, 'atL2': r.atL2, 'atXQ': r.atXQ, 'l2Data': r.l2Data, 'l1Data': r.l1Data,
           'fbRelease': r.fbRelease, 'done': r.done}
      for k in ('fbGrant', 'atL2', 'atXQ', 'l2Data', 'l1Data', 'fbRelease', 'done'):
         if d[k] is not None:
            d[k] = '{} ({:+d})'.format(d[k], d[k] - t)
      if extra:
         d.update(extra)
      return d

   # the snapshot --------------------------------------------------------------------------------------
   def build(self, inspect=None):
      v, s = self.view, self.sim
      t, cfg, m, sc, rb = s.clock, s.cfg, s.mem, s.sched, s.rb
      self.reqOwner = {}
      robRows = []
      for fu in list(rb.uops):
         us = fu.getUnfusedUops()
         i = us[0].instrI
         states = []
         for u in us:
            st, why = uopState(u, t, sc)
            states.append({'state': st, 'why': why, 'port': u.actualPort, 'ports': ''.join(u.prop.possiblePorts or []),
                           'ready': u.readyForDispatch, 'dispatched': u.dispatched, 'executed': u.executed,
                           'load': u.prop.isLoadUop, 'staddr': u.prop.isStoreAddressUop})
            if u.memReq is not None:
               self.reqOwner[id(u.memReq)] = (s.seq(i), i.instr.asm)
         robRows.append(dict(self.instrRef(i), issued=fu.issued, uops=states,
                             addr=s.fmtAddr(i.memAddrs[0]) if getattr(i, 'memAddrs', None) else '',
                             state=next((x['state'] for x in states if x['state'] != 'done'), 'done'),
                             why=next((x['why'] for x in states if x['state'] != 'done'), '')))
      head = None
      if robRows:
         h = robRows[0]
         head = 'head #{} {}: {}'.format(h['seq'], h['asm'], ('waits: ' + h['state'] + (' (' + h['why'] + ')' if h['why'] else ''))
                                         if h['state'] != 'done' else 'done, retires next cycle')

      S = {}   # structure name -> {cap, desc, cols, rows}

      def struct(name, cap, desc, rows, cols=None):
         rows = rows[:MAX_ROWS]
         if cols is None:
            cols = list(rows[0].keys()) if rows else []
         S[name] = {'n': len(rows), 'cap': cap, 'desc': desc, 'cols': cols, 'rows': rows}

      idq = []
      for lu in list(s.fe.IDQ):
         i = lu.getUnfusedUops()[0].instrI
         idq.append(dict(self.instrRef(i), uops=len(lu.getUnfusedUops()), source=lu.uopSource, addedToIDQ=lu.addedToIDQ))
      struct('IDQ', cfg.IDQWidth, 'decoded uops waiting to be renamed / issued', idq)
      struct('ROB', cfg.RBWidth, 'issued, not yet retired (fused-domain), oldest first', [
         {k: r[k] for k in ('seq', 'round', 'idx', 'asm', 'state', 'why', 'addr', 'issued')}
         | {'uops': ' | '.join('{}{}'.format(x['state'], '@p' + x['port'] if x['port'] else '') for x in r['uops'])}
         for r in robRows])
      rs = []
      for u in sorted(sc.uops, key=lambda u: (s.seq(u.instrI), u.idx)):
         st, why = uopState(u, t, sc)
         rs.append(dict(self.instrRef(u.instrI), state=st, why=why, ports=''.join(u.prop.possiblePorts or []),
                        ready=u.readyForDispatch, blockedOnFB=u in sc.blockedLoads))
      struct('RS', cfg.RSWidth, 'scheduler: issued uops not yet dispatched', rs)
      lb = [dict(r, uop=x) for r in robRows for x in [u['state'] for u in r['uops'] if u['load']]]
      struct('LB', cfg.LBWidth, 'load buffer: load uops from issue to retirement',
             [{k: r[k] for k in ('seq', 'round', 'asm', 'addr', 'uop')} for r in lb])
      sb = [dict(r, uop=x) for r in robRows for x in [u['state'] for u in r['uops'] if u['staddr']]]
      sbRows = [{k: r[k] for k in ('seq', 'round', 'asm', 'addr', 'uop')} | {'retired': False} for r in sb]
      if s.lsq is not None:
         for e in list(s.lsq.retiredStores):
            sbRows.append({'seq': '', 'round': '', 'asm': 'retired store', 'addr': s.fmtAddr(e.concreteAddress) if e is not None and e.concreteAddress is not None else '', 'uop': 'commit pending', 'retired': True})
      struct('SB', cfg.SBWidth, 'store buffer: stores from issue until written to L1 after retirement', sbRows)

      # memory system
      c = m.cfg
      fbid = c['prqMode'] == 'fbid'
      fbRows = []
      slots = m.fbOcc if fbid else (list(m.fb) + [None] * c['nFB'])[:c['nFB']]
      for k in range(c['nFB']):
         r = slots[k]
         tagged = len(m.fbq[k]) if fbid else 0
         if r is None:
            fbRows.append({'fb': k, 'kind': 'free', 'addr': '', 'by': '', 'level': '', 'path': '', 'age': '',
                           'l1Data': '', 'fbRelease': '', 'tagged': tagged, 'freeFor': t - m.freeSince[k] if fbid and k in m.freeSince else ''})
         else:
            d = self.req(r)
            fbRows.append({'fb': k, 'kind': d['kind'], 'addr': d['addr'], 'by': d['by'], 'level': d['level'],
                           'path': d['path'], 'age': t - (r.fbGrant if r.fbGrant is not None else r.t),
                           'l1Data': d['l1Data'], 'fbRelease': d['fbRelease'], 'tagged': tagged, 'freeFor': ''})
      struct('LFB', c['nFB'], 'L1 fill buffers' + (' (fbid: per FB, homeless requests carrying its ID = tagged)' if fbid else ''), fbRows)
      S['LFB']['n'] = sum(1 for r in fbRows if r['kind'] != 'free')   # rows include the free FBs
      if fbid:
         hl = []
         for k, q in enumerate(m.fbq):
            for pos, r in enumerate(q):
               hl.append(self.req(r, {'taggedFB': k, 'pos': pos}))
         for r in m.gq:
            hl.append(self.req(r, {'taggedFB': 'any', 'pos': ''}))
         struct('Homeless', None, 'misses sent to L2 without an FB, waiting for their tagged FB (threshold {}: at or above it a freed FB '
                'goes to new misses first for {} c)'.format(c['homelessMax'], c['fbidWindow']), hl)
      prqCap = c.get('fbidPRQ', 0) if fbid else c['nPRQ']
      if prqCap:
         rel = c.get('fbidPRQRelease') if fbid else c.get('prqRelease')
         struct('PRQ', prqCap, 'homeless misses holding a PRQ entry (freed at: {})'.format(rel),
                [self.req(r) for r in sorted(m.prq, key=lambda r: (r.rnd, r.t))])
      stalled = list(m.stalled) + list(getattr(m, 'stallq', []))
      struct('Stalled', None, 'misses not sent: no FB and no PRQ entry; their uops wait in the ROB', [self.req(r) for r in stalled])
      struct('ToL2', None, 'requests on the L1 -> L2 path ({} c)'.format(c['l2Pipe']),
             [self.req(r) for _, _, r in sorted(m.toL2, key=lambda e: e[0])])
      if c.get('xqWaitMax', -1) >= 0:
         struct('L2Q', c['xqWaitMax'], 'L2 miss queue in front of the XQ', [self.req(r) for r in m.xqWait])
      else:
         struct('XQwait', None, 'L2 misses waiting for an XQ entry', [self.req(r) for r in m.xqWait])
      if hasattr(m, 'wbWait'):
         struct('WBwait', None, 'L2 eviction messages waiting for an XQ entry (victim queue)', [self.req(r) for r in m.wbWait])
      xq = sorted(m.xq, key=lambda e: e[0])
      struct('XQ', c['nXQ'], 'L2 -> mesh: offcore reads{} (entry held until data is back in L2)'.format(
         ' and L2 eviction messages (held {} c)'.format(c['wbHold']) if c.get('wbXQ') else ''),
         [self.req(r, {'freeAt': '{} ({:+d})'.format(e, e - t)}) for e, _, r in xq])
      struct('Inflight', None, 'lines on their way in (later accesses to them merge)',
             [self.req(r) for r in list(m.inflight.values())])

      def cacheRows(cache, limit):
         rows = []
         if {'L1': m.L1, 'L2': m.L2, 'LLC': m.LLC}.get(inspect) is not cache:
            return rows                                    # contents only for the cache being inspected
         for si in sorted(cache.sets):
            for way, line in enumerate(cache.sets[si]):
               rows.append({'set': si, 'way(LRU->MRU)': way, 'addr': s.fmtLine(line) if line < (1 << 52) else 'prefill {:#x}'.format(line)})
               if len(rows) >= limit:
                  return rows
         return rows
      nL1 = sum(len(x) for x in m.L1.sets.values())
      nL2 = sum(len(x) for x in m.L2.sets.values())
      nLLC = sum(len(x) for x in m.LLC.sets.values())
      cols = ['set', 'way(LRU->MRU)', 'addr']
      struct('L1', c['L1Size'] // memsys.LINE, 'L1D lines held ({} sets x {} ways)'.format(m.L1.nSets, m.L1.assoc), cacheRows(m.L1, MAX_ROWS), cols)
      S['L1']['n'] = nL1
      struct('L2', c['L2Size'] // memsys.LINE, 'L2 lines held (first {} shown)'.format(MAX_ROWS), cacheRows(m.L2, MAX_ROWS), cols)
      S['L2']['n'] = nL2
      struct('LLC', c['LLCSize'] // memsys.LINE, 'LLC lines held (first {} shown)'.format(MAX_ROWS), cacheRows(m.LLC, MAX_ROWS), cols)
      S['LLC']['n'] = nLLC

      # ports
      ports = []
      for p in s.ports:
         u = s.portLast.get(p)
         ports.append({'port': p, 'unit': s.portUnit.get(p, '') if hasattr(s, 'portUnit') else '',
                       'now': u.prop.instr.asm if u is not None else '', 'readyWaiting': s.portHeld.get(p, 0),
                       'busy%': round(100 * s.portBusy[p] / max(1, s.clock)), 'hist': ''.join(s.portHist[p])})
      struct('Ports', None, 'dispatch per port: last cycle, uops ready but not dispatched, history (char = CODE index, ! = ready uop waited, . = idle)', ports)

      # code, registers
      head0 = rb.uops[0].getUnfusedUops()[0].instrI.instr if rb.uops else None
      counts = {}
      for r in robRows:
         counts[r['idx']] = counts.get(r['idx'], 0) + 1
      code = [{'idx': k, 'asm': ins.asm, 'inROB': counts.get(k, 0), 'uops': ins.retireSlots,
               'fusedWithPrev': bool(ins.macroFusedWithPrevInstr), 'head': ins is head0, 'bp': k in v.breaks}
              for k, ins in enumerate(s.instructions)]
      vals, where = s.archRegs()
      if vals != v.curRegs:
         v.prevRegs, v.curRegs = v.curRegs, vals
      regs = [{'name': n, 'value': '{:016x}'.format(vals[k]),
               'changed': v.prevRegs is not None and v.prevRegs[k] != vals[k]} for k, n in enumerate(REGS)]
      ev = s.perfEvents.get(t - 1, {})
      return {
         'clock': t, 'retired': s.nRetired, 'retiredUops': s.nRetiredUops, 'ipc': s.nRetired / t if t else 0,
         'round': max(s.roundStart) if s.roundStart else 0, 'done': s.done, 'arch': cfg.name,
         'smt': cfg.RBWidth < 400, 'trace': hasattr(s.execution, 'lo'), 'msg': v.msg, 'head': head, 'stalls': sorted(ev),
         'retiredNow': [i.instr.asm for i in s.retiredThisCycle],
         'model': {k: _v(c[k]) for k in sorted(c)},
         'code': code, 'regs': regs, 'regsWhere': where,
         'structs': S,
         'log': [{'clock': a, 'text': b} for a, b in list(s.log)[-1000:]],
      }


class Handler(BaseHTTPRequestHandler):
   app = None

   def log_message(self, *a):
      pass

   def send(self, code, body, ctype='application/json'):
      b = body.encode() if isinstance(body, str) else body
      self.send_response(code)
      self.send_header('Content-Type', ctype)
      self.send_header('Content-Length', str(len(b)))
      self.send_header('Cache-Control', 'no-store')
      self.end_headers()
      self.wfile.write(b)

   def do_GET(self):
      u = urlparse(self.path)
      q = {k: v[0] for k, v in parse_qs(u.query).items()}
      app = self.app
      try:
         if u.path in ('/', '/index.html'):
            with open(os.path.join(HERE, 'webui.html'), 'rb') as f:
               return self.send(200, f.read(), 'text/html; charset=utf-8')
         with app.lock:
            view, sim = app.view, app.view.sim
            view.msg = ''
            if u.path == '/api/step':
               n = max(1, min(int(q.get('n', 1)), 1_000_000))
               end = sim.clock + n
               view.runUntil(lambda: sim.clock >= end, limit=n + 1)
            elif u.path == '/api/until':
               what = q.get('what', 'retire')
               if what == 'retire':
                  view.runUntil(lambda: bool(sim.retiredThisCycle))
               elif what == 'round':
                  r0 = max(sim.roundStart) if sim.roundStart else -1
                  view.runUntil(lambda: sim.roundStart and max(sim.roundStart) > r0)
               elif what == 'goto':
                  app.goto(max(0, int(q.get('n', sim.clock))))
               elif what == 'cycle':
                  c = int(q.get('n', sim.clock + 1))
                  view.runUntil(lambda: sim.clock >= c, limit=max(1, c - sim.clock + 1))
               else:
                  view.runUntil(lambda: False, limit=10_000_000)
            elif u.path == '/api/break':
               k = int(q['idx'])
               view.breaks ^= {k}
            elif u.path == '/api/mem':
               a = view.resolve(q.get('expr', 'rsp'))
               n = max(16, min(int(q.get('n', 256)), 4096))
               if a is None:
                  return self.send(200, json.dumps({'error': 'cannot evaluate'}))
               b = sim.readMem(a, n)
               lines = []
               for off in range(0, n, 16):
                  line = (a + off) // memsys.LINE
                  where = 'L1' if line in sim.mem.L1.sets.get(line % sim.mem.L1.nSets, {}) else \
                          ('in flight' if line in sim.mem.inflight else '')
                  lines.append({'addr': '{:#x}'.format(a + off), 'sym': sim.fmtAddr(a + off),
                                'bytes': b[off:off + 16].hex(' ') if b else None, 'where': where})
               return self.send(200, json.dumps({'addr': '{:#x}'.format(a), 'lines': lines}))
            elif u.path != '/api/state':
               return self.send(404, json.dumps({'error': 'unknown path'}))
            return self.send(200, json.dumps(Snapshot(view).build(q.get('inspect')), default=str))
      except Exception as e:
         return self.send(500, json.dumps({'error': '{}: {}'.format(type(e).__name__, e)}))


class App:
   def __init__(self, sim, factory=None):
      self.view = View(sim)
      self.lock = threading.Lock()
      self.factory = factory       # -> a fresh Sim in the initial state (rewinding re-simulates: the model is deterministic)

   def goto(self, c):
      """run to cycle c, forward or (by re-simulating from cycle 0) backward; breakpoints are not checked"""
      view = self.view
      if c < view.sim.clock:
         if self.factory is None:
            view.msg = 'rewind not available'
            return
         t0 = time.time()
         view.sim = self.factory()
         view.prevRegs = view.curRegs = None
         sim = view.sim
         while sim.clock < c and not sim.done:
            sim.step()
         view.msg = 'rewound to cycle {} (re-simulated in {:.1f} s)'.format(sim.clock, time.time() - t0)
      else:
         sim = view.sim
         while sim.clock < c and not sim.done:
            sim.step()


def serve(sim, port=8765, host='127.0.0.1', factory=None):
   Handler.app = App(sim, factory)
   srv = ThreadingHTTPServer((host, port), Handler)
   print('emulator web view: http://{}:{}/   (Ctrl-C to stop)'.format(host, port), flush=True)
   try:
      srv.serve_forever()
   except KeyboardInterrupt:
      pass
