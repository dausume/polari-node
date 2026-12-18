"""
baybe-engines - the BayBE engine WORKER (the Polari engines pattern: torch-engines / proof-engines / cnt-engines):
BayBE on a pinned CPU PyTorch behind one JSON API (:9890), so an experiment campaign's next batch is recommended on
whatever device the topology assigns (`pol allocate experiment_optimization.engines <instance>`) while the core keeps
the rows. The backend resolves through polari-framework/modules/experiment_optimization/custom/baybe_engine.py:
BAYESOPT_ENGINES_URL knob wins; else `import baybe` in the framework process; else the isle binding / topology provider;
else an honest refusal.

  GET  /capability   {worker, engines: {baybe: {available, version, torch, contract}}, resources}
  GET  /system-info  res-1 shape (cpu/mem) like the other workers
  POST /recommend    one problem (baybe_solve.py: parameters, candidates, targets, measurements, batch size, seed)
                     -> {ok, recommendations, engine_version, cost}
                     One fixed call, no arbitrary code. The problem size is capped (WORKER_MAX_CANDIDATES,
                     WORKER_MAX_MEASUREMENTS, WORKER_MAX_BATCH) so a request cannot exhaust the worker. Stateless: the
                     campaign is rebuilt from the problem on every call; nothing is kept.
"""
import json
import os
import threading
import time

import falcon

from baybe_solve import CONTRACT, solve

MAX_CANDIDATES = int(os.environ.get('WORKER_MAX_CANDIDATES', '200000'))
MAX_MEASUREMENTS = int(os.environ.get('WORKER_MAX_MEASUREMENTS', '20000'))
MAX_BATCH = int(os.environ.get('WORKER_MAX_BATCH', '200'))
#: the isle agent drops a proxied request that sends no byte for 60 s; a solve that is not over after
#: WORKER_KEEPALIVE_S (default 20; 0 = never) answers as a stream: one space per interval, then the JSON
KEEPALIVE_S = float(os.environ.get('WORKER_KEEPALIVE_S', '20'))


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
        done = {}
        job = threading.Thread(target=lambda: done.update(zip(('status', 'media'), _job(p))), daemon=True)
        job.start()
        job.join(KEEPALIVE_S if KEEPALIVE_S > 0 else None)
        if not job.is_alive():
            resp.status = done.get('status', falcon.HTTP_500)
            resp.media = done.get('media', {'ok': False, 'error': 'the run left no answer'})
            return
        # still running: the answer becomes a stream (the same pattern as prf-esp-engines), so the status line goes
        # out now (200) and a refusal met later is said in the body: ok false, error, status
        resp.status = falcon.HTTP_200
        resp.content_type = falcon.MEDIA_JSON
        resp.set_header('X-Accel-Buffering', 'no')
        resp.stream = _alive(job, done)


def _job(p):
    """One solve -> (status, media); never raises."""
    try:
        t0 = time.perf_counter()
        out = solve(p)
        el = time.perf_counter() - t0
    except Exception as exc:
        return falcon.HTTP_422, {'ok': False, 'error': 'BayBE failed: %s: %s' % (type(exc).__name__, exc)}
    if not out.get('ok'):
        return falcon.HTTP_422, {'ok': False, 'error': out.get('error') or 'BayBE refused the problem'}
    import resource as _res
    out['cost'] = {'wall_s': round(el, 3),
                   'peak_rss_mb': round(_res.getrusage(_res.RUSAGE_SELF).ru_maxrss / 1024.0, 1),
                   'source': 'worker rusage(RUSAGE_SELF): the worker process\'s lifetime peak RSS'}
    return falcon.HTTP_200, out


def _alive(job, done):
    """One space every KEEPALIVE_S while BayBE runs, then the JSON (white space before a JSON value is JSON)."""
    while True:
        job.join(KEEPALIVE_S)
        if not job.is_alive():
            break
        yield b' '
    media = dict(done.get('media', {'ok': False, 'error': 'the run left no answer'}))
    if not str(done.get('status', '')).startswith('200'):
        media['status'] = int(str(done.get('status', falcon.HTTP_500)).split()[0])
    yield json.dumps(media).encode()

app = falcon.App()
app.add_route('/capability', Capability())
app.add_route('/system-info', SystemInfo())
app.add_route('/recommend', Recommend())
