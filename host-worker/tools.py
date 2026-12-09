"""
host-worker / tools — which programs of this device the worker may start, and their versions.

The worker has no Polari instance to ask, so it reads the two things a device states without one: the knob
POLARI_<TOOL> (the store entry sets it from the device's NodeInstalledTool row, iwd-7d), then the PATH under the
program names below (the same names the mechanical app's manifest gives). The version is the one the program
itself prints, read once.
"""
import os
import re
import shutil
import subprocess

NAMES = {'freecad': ['freecadcmd', 'freecad.cmd', 'FreeCADCmd'], 'blender': ['blender']}
VERSION_ARGS = {'freecad': ['--version'], 'blender': ['-b', '--version']}
_SEEN = {}


def is_program(path):
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def knob_name(tool):
    return 'POLARI_' + re.sub(r'[^A-Z0-9]', '_', tool.upper())


def find(tool, env=None, which=shutil.which):
    """{tool, program, found_by, version} or None. A knob that names no program is said as not found, never
    replaced by another install."""
    env = os.environ if env is None else env
    named = os.path.expanduser(str(env.get(knob_name(tool)) or '').strip())
    if named:
        hit = (named, 'knob') if is_program(named) else None
    else:
        on_path = next((p for p in map(which, NAMES.get(tool, [tool])) if p), None)
        hit = (on_path, 'path') if on_path else None
    if hit is None:
        return None
    if hit[0] not in _SEEN:
        _SEEN[hit[0]] = version_of(tool, hit[0])
    return dict(tool=tool, program=hit[0], found_by=hit[1], version=_SEEN[hit[0]])


def version_of(tool, program):
    """The version the program prints ('' when it prints none in time)."""
    try:
        out = subprocess.run([program] + VERSION_ARGS.get(tool, ['--version']), capture_output=True, text=True,
                             timeout=60, stdin=subprocess.DEVNULL, env=dict(os.environ, QT_QPA_PLATFORM='offscreen'))
    except (OSError, subprocess.SubprocessError):
        return ''
    m = re.search(r'(\d+\.\d+(?:\.\d+)?)', (out.stdout or '') + (out.stderr or ''))
    return m.group(1) if m else ''
