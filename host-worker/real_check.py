"""
host-worker real check — the fixed jobs through the programs really installed on this device (no made-up ones).
Skips a program the device does not have. Writes only in the jobs folder, and the still picture where asked.

  python3 real_check.py [where to put still.png]
"""
import base64
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.dont_write_bytecode = True

import job_runner  # noqa: E402
import ops  # noqa: E402

N = [0, 0]
P = [[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0], [0, 0, 10], [10, 0, 10], [10, 10, 10], [0, 10, 10]]
T = [[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6],
     [3, 0, 4], [3, 4, 7]]
CUBE = dict(meshPoints=P, triangles=T)


def check(what, ok, detail=''):
    N[0] += 1
    N[1] += bool(ok)
    print('%s: %s%s' % ('PASS' if ok else 'FAIL', what, '' if ok else '   <- %s' % (str(detail)[:900],)), flush=True)


def used(res):
    j = res.get('job') or {}
    return '%.1f s, peak %s MiB, held by %s' % (j.get('seconds', 0), j.get('peak_mib'), (j.get('cap') or {}).get('held_by'))


def main():
    cap = ops.capability()
    print(json.dumps(dict(tools=[dict(t, program=os.path.basename(t['program'])) for t in cap['tools']],
                          limits=cap['limits'], memAvailableMib=cap['memAvailableMib'])), flush=True)
    if cap['freecad']:
        st, exp = ops.cad_export(dict(CUBE, format='step'))
        raw = base64.b64decode(exp.get('contentBase64') or '')
        check('FreeCAD wrote a 10 mm cube as STEP (%d bytes; %s; FreeCAD %s)' % (len(raw), used(exp),
                                                                               (exp.get('engine') or {}).get('version')),
              st == 200 and exp.get('ok') and raw.startswith(b'ISO-10303-21'), exp)
        st, imp = ops.cad_import(dict(format='step', contentBase64=base64.b64encode(raw).decode()))
        box = imp.get('bbox') or []
        check('FreeCAD read it back as a mesh: box %s, %d points, %d triangles (%s)'
              % (box, len(imp.get('meshPoints') or []), len(imp.get('triangles') or []), used(imp)),
              st == 200 and imp.get('ok') and all(abs(a) < 1e-6 and abs(b - 10) < 1e-6 for a, b in box)
              and len(imp['triangles']) >= 12, imp)
    else:
        print('     (no FreeCAD on this device)')
    if cap['blender']:
        seen = {}

        def render():
            seen['st'], seen['res'] = ops.render_still(dict(CUBE, size=[480, 360], samples=16))
        th = threading.Thread(target=render)
        th.start()
        time.sleep(1.0)
        st2, busy = ops.cad_export(dict(CUBE, format='step')) if cap['freecad'] else ops.render_still(dict(CUBE))
        check('while the render runs a second job is refused: %s' % busy.get('error'), st2 == 409 and busy.get('refused') == 'busy')
        th.join()
        res = seen['res']
        png = base64.b64decode(res.get('contentBase64') or '')
        check('Blender rendered a still with no window (%d bytes PNG; %s; Blender %s)'
              % (len(png), used(res), (res.get('engine') or {}).get('version')),
              seen['st'] == 200 and res.get('ok') and png.startswith(b'\x89PNG'), res)
        if len(sys.argv) > 1 and png:
            with open(os.path.join(sys.argv[1], 'still.png'), 'wb') as fh:
                fh.write(png)
        os.environ['POLARI_HOST_JOB_MEM_MIB'] = '48'
        st, res = ops.render_still(dict(CUBE, size=[480, 360], samples=16))
        os.environ.pop('POLARI_HOST_JOB_MEM_MIB')
        check('with a 48 MiB cap the same render is stopped: %s (%s)' % (res.get('error'), used(res)),
              st == 200 and not res.get('ok') and 'memory' in (res.get('error') or ''), res)
    else:
        print('     (no Blender on this device)')
    if cap['tools']:
        import urllib.request
        import host_worker
        srv = host_worker.serve(('127.0.0.1', 0))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        path, body = ('/cad/export', dict(CUBE, format='step')) if cap['freecad'] else ('/render/still', CUBE)
        req = urllib.request.Request('http://127.0.0.1:%d%s' % (srv.server_address[1], path), method='POST',
                                     data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=120) as r:
            res = json.load(r)
        srv.shutdown()
        check('the same job asked over HTTP on this device (POST %s): %s %s (%s)'
              % (path, res.get('engine', {}).get('tool'), res.get('engine', {}).get('version'), used(res)),
              res.get('ok') and res.get('contentBase64'), res)
    jobs_dir = job_runner.limits()['jobs_dir']
    left = sorted(os.listdir(jobs_dir)) if os.path.isdir(jobs_dir) else []
    check('the jobs folder holds only its lock afterwards', left in ([], ['lock']), left)
    print('\n%d/%d checks passed' % (N[1], N[0]))
    return 0 if N[0] == N[1] else 1


if __name__ == '__main__':
    sys.exit(main())
