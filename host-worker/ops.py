"""
host-worker / ops — the fixed jobs this worker runs on the device's own install.

A caller sends data, never a script: each job is one of the scripts in jobs/, copied into the job folder and run
inside the program with no window. The CAD calls have the shapes of the cad-engines worker, so the backend's
mathshapes/cad_remote reaches either one through the same binding row.

  capability()            what this device offers now (never more than is installed), the limits, busy or not
  cad_import(body)        {filename, format, contentBase64}        FreeCAD: fcstd, step, stp, iges, igs
  cad_export(body)        {format, meshPoints, triangles}          FreeCAD: step, stp, fcstd, iges
  render_still(body)      {meshPoints, triangles, size, samples}   Blender: one PNG

Each returns (HTTP status, answer). An answer names the install that made it (`engine`) and what the job used
(`job`: seconds, peak memory, how it was capped).
"""
import base64
import fcntl
import json
import os
import shutil
from pathlib import Path

import job_runner
import tools

JOBS = Path(__file__).resolve().parent / 'jobs'
FREECAD_IMPORT = ('fcstd', 'step', 'stp', 'iges', 'igs')
FREECAD_EXPORT = ('step', 'stp', 'fcstd', 'iges')
MAX_PX, MAX_SAMPLES = 1024, 64


def _busy(lim):
    try:
        with open(Path(lim['jobs_dir']) / 'lock', 'a') as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def capability(env=None, scope=None):
    lim = job_runner.limits(env)
    found = [t for t in (tools.find('freecad', env), tools.find('blender', env)) if t]
    has = {t['tool'] for t in found}
    scope = job_runner.scope_available() if scope is None else scope
    return {
        'ok': True, 'service': 'host-worker', 'trimesh': False, 'freecad': 'freecad' in has, 'blender': 'blender' in has,
        'importFormats': list(FREECAD_IMPORT) if 'freecad' in has else [],
        'exportFormats': list(FREECAD_EXPORT) if 'freecad' in has else [],
        'renders': ['still'] if 'blender' in has else [],
        'tools': found, 'busy': _busy(lim), 'memAvailableMib': job_runner.mem_available_mib(),
        'limits': {'memMib': lim['mem_mib'], 'seconds': lim['seconds'], 'nice': lim['nice'], 'threads': lim['threads'],
                   'atOnce': 1, 'memoryHeldBy': 'the kernel and the watch' if scope else 'the watch'},
        'note': "the device's own FreeCAD and Blender, started with no window, one job at a time; the person at "
                'the desktop keeps using them. Each answer says who held its memory cap: a program that leaves '
                "the job's kernel scope (a snap does) is held by the watch alone",
        'resources': {'minThreads': 1, 'threadCeiling': lim['threads'], 'cpuBenefit': 'none', 'ramMb': lim['mem_mib'],
                      'imageMb': 0, 'fidelity': 'declared'},
    }


def _job(tool, script, spec, argv, files=None, collect=None, env=None, job_kw=None, own_home=False):
    found = tools.find(tool, env)
    if not found:
        return 400, {'ok': False, 'error': '%s is not installed on this device (knob %s, or a program named %s on '
                                           'the PATH)' % (tool, tools.knob_name(tool), ' or '.join(tools.NAMES[tool])),
                     'capability': capability(env)}
    lim = job_runner.limits(env)
    try:
        with job_runner.Job(lim, **(job_kw or {})) as job:
            for name, data in (files or {}).items():
                (job.dir / name).write_bytes(data)
            (job.dir / 'job.json').write_text(json.dumps(spec))
            shutil.copy(JOBS / script, job.dir / script)
            run_env = dict(os.environ if env is None else env)
            if own_home:                        # the program's settings folder is the job's, never the person's
                (job.dir / 'home').mkdir()
                run_env['FREECAD_USER_HOME'] = str(job.dir / 'home')
            report = job.run(argv(found['program'], job.dir / script, job.dir, lim), env=run_env)
            try:
                res = json.loads((job.dir / 'result.json').read_text())
            except (OSError, ValueError):
                res = {'ok': False, 'error': 'the job ended without a result (exit %s)' % report['exit']}
            if report['stopped']:
                res = {'ok': False, 'error': 'the job was stopped: ' + report['stopped']}
            if res.get('ok') and collect:
                res = collect(res, job.dir)
    except job_runner.Refused as refused:
        return (409 if refused.kind == 'busy' else 503), {'ok': False, 'error': refused.reason, 'refused': refused.kind}
    res['engine'] = {'tool': tool, 'version': res.pop('version', '') or found['version'], 'program': found['program'],
                     'found_by': found['found_by']}
    res['job'] = {k: report[k] for k in ('seconds', 'peak_mib', 'stopped', 'cap', 'nice')}
    if not res.get('ok'):
        res['log_tail'] = report['log_tail']
    return 200, res


def _freecad_argv(program, script, _job_dir, _lim):
    return [program, script]


def _blender_argv(program, script, job_dir, lim):
    return [program, '-b', '--factory-startup', '-noaudio', '-t', lim['threads'], '--python-exit-code', '1',
            '--python', script, '--', job_dir]


def _mesh_error(body):
    pts, tris = body.get('meshPoints') or [], body.get('triangles') or []
    if not pts or not tris:
        return 'meshPoints and triangles required'
    try:
        if any(len(p) != 3 or not all(isinstance(c, (int, float)) for c in p) for p in pts):
            return 'each mesh point is three numbers'
        if any(len(t) != 3 or not all(isinstance(i, int) and 0 <= i < len(pts) for i in t) for t in tris):
            return 'each triangle is three indices into meshPoints'
    except TypeError:
        return 'meshPoints and triangles are lists of lists'
    return ''


def cad_import(body, env=None, job_kw=None):
    fmt = (body.get('format') or (body.get('filename') or '').rsplit('.', 1)[-1]).lower().lstrip('.')
    if fmt not in FREECAD_IMPORT:
        return 400, {'ok': False, 'error': "no importer for '%s' on this worker" % fmt, 'capability': capability(env)}
    try:
        data = base64.b64decode(body.get('contentBase64') or '', validate=True)
    except ValueError:
        return 400, {'ok': False, 'error': 'contentBase64 invalid'}
    name = 'in.' + fmt                          # never the caller's file name
    return _job('freecad', 'freecad_job.py', {'op': 'import', 'input': name, 'format': fmt}, _freecad_argv,
                files={name: data}, env=env, job_kw=job_kw, own_home=True)


def cad_export(body, env=None, job_kw=None):
    fmt = (body.get('format') or '').lower().lstrip('.')
    if fmt not in FREECAD_EXPORT:
        return 400, {'ok': False, 'error': "no exporter for '%s' on this worker" % fmt, 'capability': capability(env)}
    bad = _mesh_error(body)
    if bad:
        return 400, {'ok': False, 'error': bad}

    def collect(res, job_dir):
        raw = (job_dir / res.pop('output')).read_bytes()
        return dict(res, filename='shape.' + fmt, contentType='application/octet-stream',
                    contentBase64=base64.b64encode(raw).decode())
    return _job('freecad', 'freecad_job.py', {'op': 'export', 'format': fmt, 'meshPoints': body['meshPoints'],
                                              'triangles': body['triangles']}, _freecad_argv, collect=collect,
                env=env, job_kw=job_kw, own_home=True)


def render_still(body, env=None, job_kw=None):
    bad = _mesh_error(body)
    if bad:
        return 400, {'ok': False, 'error': bad}
    try:
        size = [max(16, min(MAX_PX, int(v))) for v in (body.get('size') or [640, 480])][:2]
        samples = max(1, min(MAX_SAMPLES, int(body.get('samples') or 16)))
    except (TypeError, ValueError):
        return 400, {'ok': False, 'error': 'size is [width, height] and samples a count'}
    if len(size) != 2:
        return 400, {'ok': False, 'error': 'size is [width, height]'}

    def collect(res, job_dir):
        raw = (job_dir / res.pop('output')).read_bytes()
        return dict(res, filename='still.png', contentType='image/png', size=size, samples=samples,
                    contentBase64=base64.b64encode(raw).decode())
    return _job('blender', 'blender_still.py', {'meshPoints': body['meshPoints'], 'triangles': body['triangles'],
                                                'size': size, 'samples': samples}, _blender_argv, collect=collect,
                env=env, job_kw=job_kw)
