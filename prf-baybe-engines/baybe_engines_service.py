"""
baybe-engines - the BayBE engine WORKER (the Polari engines pattern: torch-engines / proof-engines / cnt-engines):
BayBE on a pinned CPU PyTorch behind one JSON API (:9890), so an experiment campaign's next batch is recommended on
whatever device the topology assigns (`pol allocate experiment_optimization.engines <instance>`) while the core keeps
the rows. The backend resolves through polari-framework/modules/experiment_optimization/custom/baybe_engine.py:
BAYBE_ENGINES_URL knob wins; else `import baybe` in the framework process; else the isle binding / topology provider;
else an honest refusal.

  GET  /capability   {worker, engines: {baybe: {available, version, torch, contract}}, resources}
  GET  /system-info  res-1 shape (cpu/mem) like the other workers
  POST /recommend    one problem (baybe_solve.py: parameters, candidates, targets, measurements, batch size, seed)
                     -> {ok, recommendations, engine_version, cost}
                     One fixed call, no arbitrary code. The problem size is capped (WORKER_MAX_CANDIDATES,
                     WORKER_MAX_MEASUREMENTS, WORKER_MAX_BATCH) so a request cannot exhaust the worker. Stateless: the
                     campaign is rebuilt from the problem on every call; nothing is kept.
"""
import os
import time

import falcon

from baybe_solve import CONTRACT, solve

MAX_CANDIDATES = int(os.environ.get('WORKER_MAX_CANDIDATES', '200000'))
MAX_MEASUREMENTS = int(os.environ.get('WORKER_MAX_MEASUREMENTS', '20000'))
MAX_BATCH = int(os.environ.get('WORKER_MAX_BATCH', '200'))


def _process_block():
    """res-3 contract: this worker process's resident / peak RSS from /proc/self/status (residentMb, peakMb)."""
    out = {}
    try:
        for line in open('/proc/self/status'):
            if line.startswith('VmRSS:'):
                out['residentMb'] = round(int(line.split()[1]) / 1024.0, 1)
            elif line.startswith('VmHWM:'):
                out['peakMb'] = round(int(line.split()[1]) / 1024.0, 1)
    except Exception:
        pass
    return out


class Capability:
    def on_get(self, req, resp):
        try:
            import baybe
            import torch
            resp.media = {'worker': 'baybe-engines',
                          'engines': {'baybe': {'available': True, 'version': str(baybe.__version__),
                                                'torch': str(torch.__version__), 'device': 'cpu', 'contract': CONTRACT,
                                                'note': 'recommend only; stateless; CPU wheel'}},
                          'resources': {'ramMb': 1200, 'minThreads': 1, 'threadCeiling': int(torch.get_num_threads()),
                                        'cpuBenefit': 'sublinear', 'fidelity': 'declared',
                                        'note': 'res-2 block; ramMb is a declared starting value, not measured'}}
        except Exception as exc:
            resp.media = {'worker': 'baybe-engines', 'engines': {'baybe': {'available': False, 'error': str(exc)}}}


class SystemInfo:
    def on_get(self, req, resp):
        try:
            import psutil
            vm = psutil.virtual_memory()
            resp.media = {'ok': True, 'cpu_count': os.cpu_count(), 'cpu_percent': psutil.cpu_percent(interval=0.1),
                          'mem_total_bytes': vm.total, 'mem_available_bytes': vm.available,
                          'worker': 'baybe-engines', 'process': _process_block()}
        except Exception:
            resp.media = {'ok': True, 'cpu_count': os.cpu_count(), 'worker': 'baybe-engines',
                          'process': _process_block()}


def _refuse(resp, status, error):
    resp.status = status
    resp.media = {'ok': False, 'error': error}


class Recommend:
    def on_post(self, req, resp):
        p = req.media if isinstance(req.media, dict) else {}
        if not isinstance(p.get('parameters'), list) or not p['parameters'] or not isinstance(p.get('targets'), list) \
                or not p['targets'] or p.get('objective') not in ('single', 'desirability'):
            return _refuse(resp, falcon.HTTP_422, 'parameters, targets and objective (single | desirability) are '
                                                  'required')
        cands, meas = p.get('candidates'), p.get('measurements') or []
        try:
            batch = int(p.get('batch_size') or 1)
        except (TypeError, ValueError):
            return _refuse(resp, falcon.HTTP_422, 'batch_size must be a whole number')
        if cands is not None and (not isinstance(cands, list) or len(cands) > MAX_CANDIDATES):
            return _refuse(resp, falcon.HTTP_413, 'candidates must be a list of at most WORKER_MAX_CANDIDATES %d'
                           % MAX_CANDIDATES)
        if not isinstance(meas, list) or len(meas) > MAX_MEASUREMENTS:
            return _refuse(resp, falcon.HTTP_413, 'measurements must be a list of at most WORKER_MAX_MEASUREMENTS %d'
                           % MAX_MEASUREMENTS)
        if not 1 <= batch <= MAX_BATCH:
            return _refuse(resp, falcon.HTTP_413, 'batch_size must be 1..WORKER_MAX_BATCH %d' % MAX_BATCH)
        try:
            t0 = time.perf_counter()
            out = solve(p)
            el = time.perf_counter() - t0
        except Exception as exc:
            return _refuse(resp, falcon.HTTP_422, 'BayBE failed: %s: %s' % (type(exc).__name__, exc))
        if not out.get('ok'):
            return _refuse(resp, falcon.HTTP_422, out.get('error') or 'BayBE refused the problem')
        import resource as _res
        out['cost'] = {'wall_s': round(el, 3),
                       'peak_rss_mb': round(_res.getrusage(_res.RUSAGE_SELF).ru_maxrss / 1024.0, 1),
                       'source': 'worker rusage(RUSAGE_SELF): the worker process\'s lifetime peak RSS'}
        resp.media = out


app = falcon.App()
app.add_route('/capability', Capability())
app.add_route('/system-info', SystemInfo())
app.add_route('/recommend', Recommend())
