"""
host-worker / job_runner — one windowless job at a time on a device's own install (iwd-7c).

The person at the desktop keeps using Blender or FreeCAD normally; a job of the isle is a separate process of the
same install, kept small beside them. Standard library only: it runs under the device's own python3, nothing to
install.

  with Job(limits()) as job:        # refused with the reason when busy or when the job would not fit
      ... write the job's input files into job.dir ...
      report = job.run([program, ...])
      ... read the job's output files from job.dir ...

What a job gets:
  one folder     POLARI_HOST_JOBS_DIR/<stamp>-<id>, the only place the worker writes; removed after the answer
  one at a time  a lock on the jobs folder, held across processes; a second job is refused, never queued
  a memory cap   the summed resident memory of the job's processes is watched and the job is stopped above the
                 cap; where the device offers it the kernel also holds a backstop a quarter above (systemd scope)
  low priority   nice and idle I/O class
  a time limit   wall-clock seconds
"""
import fcntl
import math
import os
import secrets
import shutil
import signal
import subprocess
import time
from pathlib import Path

KNOBS = {
    'POLARI_HOST_JOBS_DIR': ('~/polari-jobs', 'the one folder the worker writes in (under the home folder: a snap '
                                              'program cannot read elsewhere)'),
    'POLARI_HOST_JOB_MEM_MIB': ('2048', 'memory cap of a job, MiB'),
    'POLARI_HOST_JOB_SECONDS': ('900', 'time limit of a job, wall-clock seconds'),
    'POLARI_HOST_JOB_NICE': ('19', 'priority of a job (19 = lowest)'),
    'POLARI_HOST_JOB_THREADS': ('2', 'threads a job may use, where the program takes a count'),
    'POLARI_HOST_JOB_KEEP': ('0', '1 keeps each job folder after the answer (to look at a failed job)'),
}
BACKSTOP = 1.25                 # the kernel backstop sits this far above the watched cap
POLL_S = 0.2
_SCOPE = {}


def limits(env=None):
    env = os.environ if env is None else env
    v = {k: str(env.get(k) or d).strip() for k, (d, _why) in KNOBS.items()}
    return dict(jobs_dir=os.path.expanduser(v['POLARI_HOST_JOBS_DIR']), mem_mib=int(v['POLARI_HOST_JOB_MEM_MIB']),
                seconds=int(v['POLARI_HOST_JOB_SECONDS']), nice=int(v['POLARI_HOST_JOB_NICE']),
                threads=int(v['POLARI_HOST_JOB_THREADS']), keep=v['POLARI_HOST_JOB_KEEP'] == '1')


def mem_available_mib():
    try:
        for line in Path('/proc/meminfo').read_text().splitlines():
            if line.startswith('MemAvailable'):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        pass
    return None


def scope_available():
    """Can this user ask the kernel for a memory cap on a job (a systemd user scope)? Tried once."""
    if 'ok' not in _SCOPE:
        ok = False
        if shutil.which('systemd-run'):
            try:
                ok = subprocess.run(['systemd-run', '--user', '--scope', '--quiet', '--collect', 'true'],
                                    capture_output=True, timeout=15).returncode == 0
            except (OSError, subprocess.SubprocessError):
                ok = False
        _SCOPE['ok'] = ok
    return _SCOPE['ok']


def session_pids(sid):
    """The processes of a job: everything in the session its first process leads."""
    out = []
    for d in os.listdir('/proc'):
        if not d.isdigit():
            continue
        try:
            stat = Path('/proc/%s/stat' % d).read_text()
            if int(stat[stat.rindex(')') + 2:].split()[3]) == sid:
                out.append(int(d))
        except (OSError, ValueError, IndexError):
            continue
    return out


def _rss_mib(pid):
    try:
        return int(Path('/proc/%d/statm' % pid).read_text().split()[1]) * os.sysconf('SC_PAGE_SIZE') / 1048576.0
    except (OSError, ValueError, IndexError):
        return 0.0


def _in_unit(pid, unit):
    try:
        return unit in Path('/proc/%d/cgroup' % pid).read_text()
    except OSError:
        return False


def _signal_all(sid, sig):
    for pid in session_pids(sid):
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass


def kernel_stops():
    """How many processes of this user's apps the kernel has ended for memory so far (None when the device does
    not say). A job's capped scope is one of those apps, so a rise across a job that ended by signal 9 is the
    kernel's backstop at work."""
    uid = os.getuid()
    try:
        text = Path('/sys/fs/cgroup/user.slice/user-%d.slice/user@%d.service/app.slice/memory.events' % (uid, uid)).read_text()
        return int(dict(line.split() for line in text.splitlines())['oom_kill'])
    except (OSError, ValueError, KeyError):
        return None


class Refused(Exception):
    """A job that is not started: kind 'busy' or 'memory', and the sentence for the person."""

    def __init__(self, kind, reason):
        super().__init__(reason)
        self.kind, self.reason = kind, reason


class Job:
    def __init__(self, lim, available=mem_available_mib, scope=None):
        self.lim, self.available = lim, available
        self.scope = scope_available() if scope is None else scope
        self.dir, self._lock = None, None

    def __enter__(self):
        root = Path(self.lim['jobs_dir'])
        root.mkdir(parents=True, exist_ok=True)
        self._lock = open(root / 'lock', 'a')
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._lock.close()
            raise Refused('busy', 'another job is running on this device (one at a time; nothing is queued)') from None
        free = self.available()
        if free is not None and free < self.lim['mem_mib']:
            self._lock.close()
            raise Refused('memory', 'a job may use %d MiB and this device has %d MiB available now'
                          % (self.lim['mem_mib'], free))
        self.id = '%s-%s' % (time.strftime('%Y%m%dT%H%M%S', time.gmtime()), secrets.token_hex(4))
        self.dir = root / self.id
        self.dir.mkdir()
        return self

    def __exit__(self, *_exc):
        if self.dir is not None and not self.lim['keep']:
            shutil.rmtree(self.dir, ignore_errors=True)
        self._lock.close()
        return False

    def run(self, argv, env=None):
        """Start the program with no window and watch it to its end. Never raises for a failed job: the report
        says what happened."""
        lim, unit = self.lim, 'polari-job-%s' % self.id
        kernel_mib = int(lim['mem_mib'] * BACKSTOP) if self.scope else None
        cmd = []
        if self.scope:
            cmd += ['systemd-run', '--user', '--scope', '--quiet', '--collect', '--unit', unit,
                    '-p', 'MemoryMax=%dM' % kernel_mib, '-p', 'MemorySwapMax=0']
        cmd += ['nice', '-n', str(lim['nice'])]
        if shutil.which('ionice'):
            cmd += ['ionice', '-c', '3']
        cmd += [str(a) for a in argv]
        env = dict(os.environ if env is None else env, POLARI_JOB_DIR=str(self.dir), TZ='UTC', LC_ALL='C',
                   QT_QPA_PLATFORM='offscreen')
        t0, peak, held, stopped = time.time(), 0.0, False, ''
        before = kernel_stops() if self.scope else None
        with open(self.dir / 'tool.log', 'wb') as log:
            p = subprocess.Popen(cmd, cwd=str(self.dir), env=env, stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=subprocess.STDOUT, start_new_session=True)
            while p.poll() is None:
                rss = {pid: _rss_mib(pid) for pid in session_pids(p.pid)}
                total = sum(rss.values())
                if total > peak and rss:
                    peak = total
                    held = bool(self.scope) and _in_unit(max(rss, key=rss.get), unit)
                if total > lim['mem_mib']:
                    stopped = 'memory: the job reached %d MiB, above its cap of %d MiB' % (math.ceil(total), lim['mem_mib'])
                elif time.time() - t0 > lim['seconds']:
                    stopped = 'time: the job ran longer than its limit of %d s' % lim['seconds']
                if stopped:
                    _signal_all(p.pid, signal.SIGTERM)
                    try:
                        p.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        pass
                    _signal_all(p.pid, signal.SIGKILL)
                    p.wait()
                    break
                time.sleep(POLL_S)
            _signal_all(p.pid, signal.SIGKILL)            # nothing of the job outlives it
        after = kernel_stops() if before is not None else None
        if not stopped and p.returncode in (-9, 137) and after is not None and after > before:
            # the job grew faster than the watch reads
            stopped = 'memory: the kernel ended the job at its backstop of %d MiB (cap %d MiB)' % (kernel_mib, lim['mem_mib'])
            held = True
        elif not stopped and p.returncode in (-9, 137):
            stopped = 'ended by signal 9, not by this worker (another process, or the kernel short of memory)'
        tail = (self.dir / 'tool.log').read_bytes()[-1200:].decode('utf-8', 'replace')
        return dict(ok=p.returncode == 0 and not stopped, exit=p.returncode, seconds=round(time.time() - t0, 2),
                    peak_mib=int(round(peak)), stopped=stopped, nice=lim['nice'],
                    cap=dict(watched_mib=lim['mem_mib'], kernel_mib=kernel_mib if held else None,
                             held_by='the kernel and the watch' if held else 'the watch'),
                    log_tail=tail)
