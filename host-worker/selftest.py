"""
host-worker selftest — the job runner, the fixed jobs and the HTTP face, with made-up programs in a temporary
folder (no FreeCAD, no Blender, nothing outside the temporary folder is written).

  python3 selftest.py
"""
import base64
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True

import host_worker  # noqa: E402
import job_runner  # noqa: E402
import ops  # noqa: E402
import tools  # noqa: E402

N = [0, 0]


def check(what, ok, detail=''):
    N[0] += 1
    N[1] += bool(ok)
    print('%s: %s%s' % ('PASS' if ok else 'FAIL', what, '' if ok else '   <- %s' % (detail,)))


FAKE = '''#!/usr/bin/env python3
import json, os, sys, time
if '--version' in sys.argv:
    print('%(banner)s')
    sys.exit(0)
job_dir = sys.argv[sys.argv.index('--') + 1] if '--' in sys.argv else os.environ['POLARI_JOB_DIR']
job = json.load(open(os.path.join(job_dir, 'job.json')))
time.sleep(float(os.environ.get('FAKE_SLEEP') or 0))
if os.environ.get('FAKE_SILENT'):
    sys.exit(3)
if 'size' in job:
    open(os.path.join(job_dir, 'still.png'), 'wb').write(b'PNG %%dx%%d s%%d' %% (job['size'][0], job['size'][1], job['samples']))
    res = dict(ok=True, output='still.png', version='7.7.7 made up')
elif job['op'] == 'import':
    n = os.path.getsize(os.path.join(job_dir, job['input']))
    res = dict(ok=True, importer='freecad', volume=float(n), bbox=[[0, 1]] * 3, centroid=[0, 0, 0],
               meshPoints=[[0, 0, 0]], triangles=[], parametricParams={}, version='9.9.9')
else:
    open(os.path.join(job_dir, 'out.' + job['format']), 'wb').write(b'solid of %%d points' %% len(job['meshPoints']))
    res = dict(ok=True, format=job['format'], output='out.' + job['format'], version='9.9.9')
json.dump(res, open(os.path.join(job_dir, 'result.json'), 'w'))
'''
EATER = ('import time\nheld = []\nfor _ in range(40):\n    held.append(bytearray(b"x") * (8 << 20))\n'
         '    time.sleep(0.1)\n')
TRI = dict(meshPoints=[[0, 0, 0], [1, 0, 0], [0, 1, 0]], triangles=[[0, 1, 2]])


def _program(folder, name, banner):
    p = Path(folder) / name
    p.write_text(FAKE % dict(banner=banner))
    p.chmod(0o755)
    return str(p)


def _get(url):
    with urllib.request.urlopen(url, timeout=20) as r:
        return r.status, json.load(r)


def _post(url, body, raw=None):
    req = urllib.request.Request(url, data=raw if raw is not None else json.dumps(body).encode(), method='POST',
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        jobs = os.path.join(tmp, 'jobs')
        base = {'POLARI_HOST_JOBS_DIR': jobs, 'PATH': os.environ.get('PATH', '')}
        lim = job_runner.limits(base)
        py = sys.executable

        print('== the limits are knobs ==')
        check('defaults: 2048 MiB, 900 s, nice 19, 2 threads, folder removed after the answer',
              (lim['mem_mib'], lim['seconds'], lim['nice'], lim['threads'], lim['keep']) == (2048, 900, 19, 2, False), lim)
        other = job_runner.limits(dict(base, POLARI_HOST_JOB_MEM_MIB='512', POLARI_HOST_JOB_SECONDS='5',
                                       POLARI_HOST_JOB_NICE='10', POLARI_HOST_JOB_THREADS='1', POLARI_HOST_JOB_KEEP='1'))
        check('each one is set by its knob', (other['mem_mib'], other['seconds'], other['nice'], other['threads'],
                                              other['keep']) == (512, 5, 10, 1, True), other)

        print('== one job, in its own folder, at low priority ==')
        with job_runner.Job(lim, scope=False) as job:
            folder = job.dir
            rep = job.run([py, '-c', 'import os, time; open("said.txt", "w").write("%d %s %s" % (os.nice(0), '
                                     'os.getcwd(), os.environ["POLARI_JOB_DIR"])); time.sleep(0.5)'])
            said = (folder / 'said.txt').read_text().split()
            check('the job ran: exit 0, its peak memory measured (%d MiB)' % rep['peak_mib'],
                  rep['ok'] and rep['exit'] == 0 and rep['peak_mib'] > 0 and not rep['stopped'], rep)
            check('at the priority of the knob (nice %s)' % said[0], said[0] == '19')
            check('in its own folder under the jobs folder, told where it is',
                  said[1] == str(folder) == said[2] and folder.parent == Path(jobs))
            check('held by the watch when no kernel cap was asked', rep['cap'] == dict(watched_mib=2048, kernel_mib=None,
                                                                                    held_by='the watch'), rep['cap'])
        check('the job folder is gone after the answer', not folder.exists())
        with job_runner.Job(dict(lim, keep=True), scope=False) as job:
            kept = job.dir
            job.run([py, '-c', 'pass'])
        check('the knob keeps it (to look at a failed job)', (kept / 'tool.log').exists())

        print('== one at a time, and only what fits ==')
        with job_runner.Job(lim, scope=False):
            try:
                with job_runner.Job(lim, scope=False):
                    refused = None
            except job_runner.Refused as r:
                refused = r
            check('a second job while one runs is refused, not queued', refused is not None and refused.kind == 'busy'
                  and 'one at a time' in refused.reason, refused)
        try:
            with job_runner.Job(lim, available=lambda: 300, scope=False):
                refused = None
        except job_runner.Refused as r:
            refused = r
        check('a job that would not fit is refused with the numbers: %s' % (refused and refused.reason),
              refused is not None and refused.kind == 'memory' and '2048 MiB' in refused.reason and '300 MiB' in refused.reason)
        with job_runner.Job(lim, scope=False) as job:
            check('a refusal leaves the device free for the next job', job.run([py, '-c', 'pass'])['ok'])

        print('== the caps stop a job ==')
        with job_runner.Job(dict(lim, mem_mib=80), available=lambda: 4000, scope=False) as job:
            t0 = time.time()
            rep = job.run([py, '-c', EATER])
            check('a job growing past its 80 MiB cap is stopped (at %d MiB, after %.1f s): %s'
                  % (rep['peak_mib'], time.time() - t0, rep['stopped']),
                  not rep['ok'] and rep['stopped'].startswith('memory') and 80 < rep['peak_mib'] < 200, rep)
        with job_runner.Job(dict(lim, seconds=1), scope=False) as job:
            t0 = time.time()
            rep = job.run([py, '-c', 'import time; time.sleep(60)'])
            check('a job past its 1 s limit is stopped (after %.1f s)' % (time.time() - t0),
                  not rep['ok'] and rep['stopped'].startswith('time') and time.time() - t0 < 8, rep)
        with job_runner.Job(lim, scope=False) as job:
            rep = job.run([py, '-c', 'import subprocess, sys; p = subprocess.Popen([sys.executable, "-c", "import time; '
                                     'time.sleep(60)"]); open("child.txt", "w").write(str(p.pid))'])
            child = int((job.dir / 'child.txt').read_text())
            time.sleep(0.3)
            gone = not os.path.exists('/proc/%d' % child) or 'Z' in Path('/proc/%d/stat' % child).read_text().split(')')[-1][:3]
            check('nothing of a job outlives it (a process it left behind is ended)', rep['exit'] == 0 and gone)
        if job_runner.scope_available():
            with job_runner.Job(lim, scope=True) as job:
                rep = job.run([py, '-c', 'import time; x = bytearray(b"x") * (30 << 20); time.sleep(1.2)'])
                check('this device offers a kernel cap, and the job was inside it (backstop %s MiB)' % rep['cap']['kernel_mib'],
                      rep['ok'] and rep['cap'] == dict(watched_mib=2048, kernel_mib=2560, held_by='the kernel and the watch'),
                      rep)
            with job_runner.Job(dict(lim, mem_mib=80), available=lambda: 4000, scope=True) as job:
                rep = job.run([py, '-c', 'import time; x = bytearray(b"x") * (400 << 20); time.sleep(5)'])
                check('a job that grows faster than the watch reads is stopped all the same: %s' % rep['stopped'],
                      not rep['ok'] and rep['stopped'].startswith('memory'), rep)
            import subprocess
            left = subprocess.run(['systemctl', '--user', 'list-units', '--all', '--no-legend', 'polari-job-*'],
                                  capture_output=True, text=True).stdout.strip()
            check('no unit of a job is left with the device afterwards', left == '', left)
        else:
            print('     (this device offers no kernel cap to a normal user: the watch alone holds)')
        check('the jobs folder holds only the lock and the kept job', sorted(os.listdir(jobs)) == sorted(['lock', kept.name]),
              os.listdir(jobs))

        print('== the fixed jobs, with made-up programs ==')
        fc, bl = _program(tmp, 'fake-freecadcmd', 'FreeCAD 9.9.9 Revision: 1'), _program(tmp, 'fake-blender', 'Blender 7.7.7')
        env = dict(base, POLARI_FREECAD=fc, POLARI_BLENDER=bl)
        kw = dict(scope=False)
        cap = ops.capability(env, scope=False)
        check('capability: both programs, their printed versions, found by the knob',
              cap['freecad'] and cap['blender'] and [(t['tool'], t['version'], t['found_by']) for t in cap['tools']]
              == [('freecad', '9.9.9', 'knob'), ('blender', '7.7.7', 'knob')], cap['tools'])
        check('capability: the formats of the cad-engines worker that FreeCAD covers, no trimesh, one still render',
              cap['importFormats'] == ['fcstd', 'step', 'stp', 'iges', 'igs'] and cap['exportFormats'] ==
              ['step', 'stp', 'fcstd', 'iges'] and cap['trimesh'] is False and cap['renders'] == ['still'])
        check('capability: the limits and that nothing is running',
              cap['limits'] == dict(memMib=2048, seconds=900, nice=19, threads=2, atOnce=1, memoryHeldBy='the watch')
              and cap['busy'] is False, cap['limits'])
        none = ops.capability(dict(base, POLARI_FREECAD=os.path.join(tmp, 'absent'), POLARI_BLENDER=os.path.join(tmp, 'absent')))
        check('capability: a knob that names no program offers nothing (never another install instead)',
              not none['freecad'] and not none['blender'] and none['importFormats'] == [] and none['renders'] == [])
        st, res = ops.cad_import(dict(filename='../../x.STEP', contentBase64=base64.b64encode(b'12345').decode()), env, kw)
        check('import: the answer has the worker shape and the bytes reached the program under a fixed name',
              st == 200 and res['ok'] and res['importer'] == 'freecad' and res['volume'] == 5.0 and 'meshPoints' in res, res)
        check('import: the answer names the install that made it and what the job used',
              res['engine'] == dict(tool='freecad', version='9.9.9', program=fc, found_by='knob')
              and set(res['job']) == {'seconds', 'peak_mib', 'stopped', 'cap', 'nice'} and 'version' not in res, res.get('engine'))
        st, res = ops.cad_export(dict(TRI, format='STEP'), env, kw)
        check('export: the file comes back as shape.step',
              st == 200 and res['ok'] and res['filename'] == 'shape.step' and 'output' not in res
              and base64.b64decode(res['contentBase64']) == b'solid of 3 points', res)
        st, res = ops.render_still(dict(TRI, size=[5000, 9], samples=500), env, kw)
        check('still: a PNG comes back; size and samples are held to the worker limits (1024 x 16, 64)',
              st == 200 and res['ok'] and res['contentType'] == 'image/png' and res['size'] == [1024, 16]
              and res['samples'] == 64 and base64.b64decode(res['contentBase64']) == b'PNG 1024x16 s64'
              and res['engine']['version'] == '7.7.7 made up', res)
        st, res = ops.cad_import(dict(format='stl', contentBase64=''), env, kw)
        check('a format FreeCAD does not cover is refused with what the worker does offer',
              st == 400 and "no importer for 'stl'" in res['error'] and 'capability' in res)
        st, res = ops.cad_import(dict(format='step', contentBase64='***'), env, kw)
        check('a body that is not base64 is refused', st == 400 and res['error'] == 'contentBase64 invalid')
        st, res = ops.cad_export(dict(format='step', meshPoints=[[0, 0, 0]], triangles=[[0, 1, 2]]), env, kw)
        check('a triangle pointing outside the points is refused before any program starts',
              st == 400 and 'indices' in res['error'])
        st, res = ops.cad_export(dict(TRI, format='step'), dict(base, POLARI_FREECAD=os.path.join(tmp, 'absent')), kw)
        check('no program: the answer says it is not installed and which knob states it',
              st == 400 and 'not installed on this device' in res['error'] and 'POLARI_FREECAD' in res['error'])
        st, res = ops.cad_export(dict(TRI, format='step'), dict(env, FAKE_SILENT='1'), kw)
        check('a program that ends without a result: said so, with the end of its log',
              st == 200 and not res['ok'] and 'without a result (exit 3)' in res['error'] and 'log_tail' in res, res)
        st, res = ops.cad_export(dict(TRI, format='step'), dict(env, FAKE_SLEEP='30', POLARI_HOST_JOB_SECONDS='1'), kw)
        check('a job past its time limit: the answer says it was stopped and why',
              st == 200 and not res['ok'] and res['error'].startswith('the job was stopped: time'), res)

        print('== the HTTP face ==')
        saved = dict(os.environ)
        os.environ.update(env)
        try:
            srv = host_worker.serve(('127.0.0.1', 0))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            url = 'http://127.0.0.1:%d' % srv.server_address[1]
            st, cap = _get(url + '/capability')
            check('GET /capability', st == 200 and cap['service'] == 'host-worker' and cap['freecad'])
            st, info = _get(url + '/system-info')
            check('GET /system-info: the shape the other workers give, not containerized',
                  st == 200 and info[0]['system-info']['platform']['isContainerized'] is False
                  and info[0]['system-info']['memory']['total'] > 0)
            st, res = _post(url + '/cad/export', dict(TRI, format='step'))
            check('POST /cad/export runs a job', st == 200 and res['ok'] and res['engine']['tool'] == 'freecad', res)
            with job_runner.Job(job_runner.limits(), scope=False):
                st, res = _post(url + '/cad/export', dict(TRI, format='step'))
                check('while a job runs a second call is refused with 409 and the reason',
                      st == 409 and res['refused'] == 'busy' and not res['ok'], res)
                check('and /capability says busy', _get(url + '/capability')[1]['busy'] is True)
            check('an unknown call is 404', _post(url + '/run', {})[0] == 404 and _post(url + '/cad/script', {})[0] == 404)
            check('a body that is not a JSON object is 400', _post(url + '/cad/export', None, raw=b'[1, 2')[0] == 400
                  and _post(url + '/cad/export', None, raw=b'[1, 2]')[0] == 400)
            srv.shutdown()
        finally:
            os.environ.clear()
            os.environ.update(saved)
        check('it listens on this device only unless the knob says otherwise',
              host_worker.bind_of({}) == ('127.0.0.1', 9610)
              and host_worker.bind_of({'POLARI_HOST_WORKER_BIND': '192.0.2.7:9700'}) == ('192.0.2.7', 9700))
    print('\n%d/%d checks passed' % (N[1], N[0]))
    return 0 if N[0] == N[1] else 1


if __name__ == '__main__':
    sys.exit(main())
