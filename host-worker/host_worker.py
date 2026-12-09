"""
host-worker — the job service of a device's own FreeCAD and Blender (iwd-7c).

The same calls as the cad-engines worker container, answered by the programs installed on this device and started
as the desktop's own user with no window (see job_runner.py for what a job gets, ops.py for the jobs). Standard
library only.

  python3 host_worker.py            listens on POLARI_HOST_WORKER_BIND (default 127.0.0.1:9610)

  GET  /capability      what this device offers, the limits, busy or not
  GET  /system-info     the device's specs, in the shape the other workers give
  POST /cad/import      POST /cad/export      POST /render/still

It listens on this device only unless the knob says otherwise: the isle's own door (names, certificates) goes in
front of it when it is installed as a store entry (iwd-7d). It takes data, never a script.
"""
import json
import os
import platform
import shutil
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import job_runner  # noqa: E402
import ops  # noqa: E402

MAX_BODY = int(os.environ.get('POLARI_HOST_WORKER_MAX_BODY_MIB') or 64) << 20
POSTS = {'/cad/import': ops.cad_import, '/cad/export': ops.cad_export, '/render/still': ops.render_still}


def system_info():
    mem = {}
    try:
        with open('/proc/meminfo') as fh:
            for line in fh:
                parts = line.split()
                if parts and parts[0].rstrip(':') in ('MemTotal', 'MemAvailable'):
                    mem[parts[0].rstrip(':')] = int(parts[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    total, avail = mem.get('MemTotal', 0), mem.get('MemAvailable', 0)
    try:
        usage = shutil.disk_usage(os.path.expanduser('~'))
        disk = {'totalBytes': usage.total, 'freeBytes': usage.free}
    except OSError:
        disk = {'totalBytes': 0, 'freeBytes': 0}
    return [{'system-info': {
        'platform': {'systemType': platform.system(), 'networkName': platform.node(), 'arch': platform.machine(),
                     'isContainerized': False, 'service': 'host-worker'},
        'cpu': {'numLogicalCPUs': os.cpu_count() or 0, 'numPhysicalCPUs': 0, 'currentUsagePercent': 0},
        'memory': {'total': total, 'available': avail,
                   'percentUsed': round((total - avail) * 100.0 / total, 1) if total else 0,
                   'cgroupLimitBytes': job_runner.limits()['mem_mib'] << 20},
        'disk': disk, 'process': {}}}]


class Handler(BaseHTTPRequestHandler):
    server_version = 'polari-host-worker'

    def log_message(self, *_args):              # quiet: a job's own log is in its folder
        pass

    def _send(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == '/capability':
            return self._send(200, ops.capability())
        if self.path == '/system-info':
            return self._send(200, system_info())
        return self._send(404, {'ok': False, 'error': 'no such call'})

    def do_POST(self):
        call = POSTS.get(self.path)
        if call is None:
            return self._send(404, {'ok': False, 'error': 'no such call'})
        try:
            size = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            size = -1
        if size < 0 or size > MAX_BODY:
            return self._send(413, {'ok': False, 'error': 'a request body may be %d MiB at most' % (MAX_BODY >> 20)})
        try:
            body = json.loads(self.rfile.read(size) or b'{}')
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._send(400, {'ok': False, 'error': 'the body is one JSON object'})
        try:
            status, answer = call(body)
        except Exception as exc:                # noqa: BLE001 - the caller gets the reason, the service stays up
            status, answer = 500, {'ok': False, 'error': '%s: %s' % (type(exc).__name__, exc)}
        return self._send(status, answer)


def bind_of(env=None):
    env = os.environ if env is None else env
    host, _, port = (env.get('POLARI_HOST_WORKER_BIND') or '127.0.0.1:9610').rpartition(':')
    return host or '127.0.0.1', int(port)


def serve(bind=None):
    return ThreadingHTTPServer(bind or bind_of(), Handler)


if __name__ == '__main__':
    srv = serve()
    print('host-worker listening on %s:%d' % srv.server_address[:2], flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
