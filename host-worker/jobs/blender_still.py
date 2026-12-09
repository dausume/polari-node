"""
host-worker job, run INSIDE Blender in the background (`blender -b`, no window): one still picture of one mesh.

  blender -b --factory-startup --python blender_still.py -- <job folder>
  job.json    {"meshPoints": [[x, y, z], ...], "triangles": [[i, j, k], ...], "size": [w, h], "samples": n}
  result.json {"ok": true, "output": "still.png", "version": "..."}        still.png beside it

Cycles on the CPU: it needs no display and no graphics card, so the picture is the same on every device.
"""
import json
import math
import os
import sys
import traceback

JOB = sys.argv[sys.argv.index('--') + 1] if '--' in sys.argv else (os.environ.get('POLARI_JOB_DIR') or os.getcwd())


def still(job):
    import bpy
    from mathutils import Vector
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    mesh = bpy.data.meshes.new('part')
    mesh.from_pydata([tuple(p) for p in job['meshPoints']], [], [tuple(f) for f in job['triangles']])
    mesh.update()
    obj = bpy.data.objects.new('part', mesh)
    scene.collection.objects.link(obj)
    pts = [Vector(p) for p in job['meshPoints']]
    lo = Vector([min(p[i] for p in pts) for i in range(3)])
    hi = Vector([max(p[i] for p in pts) for i in range(3)])
    mid, radius = (lo + hi) / 2, max((hi - lo).length / 2, 1e-6)
    cam_data = bpy.data.cameras.new('cam')
    cam = bpy.data.objects.new('cam', cam_data)
    scene.collection.objects.link(cam)
    scene.camera = cam
    look = Vector((1.0, -1.25, 0.8)).normalized()
    dist = radius / math.sin(min(cam_data.angle_x, cam_data.angle_y) / 2) * 1.15
    cam.location = mid + look * dist
    cam.rotation_euler = (-look).to_track_quat('-Z', 'Y').to_euler()
    cam_data.clip_start, cam_data.clip_end = dist / 100, dist * 10
    sun = bpy.data.objects.new('sun', bpy.data.lights.new('sun', 'SUN'))
    sun.data.energy = 3.0
    sun.rotation_euler = (Vector((-0.4, 0.5, -1.0))).to_track_quat('-Z', 'Y').to_euler()
    scene.collection.objects.link(sun)
    world = bpy.data.worlds.new('world')
    world.use_nodes = True
    world.node_tree.nodes['Background'].inputs[0].default_value = (0.75, 0.75, 0.75, 1.0)
    scene.world = world
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = int(job['samples'])
    scene.cycles.use_denoising = False          # a distribution's Blender may be built without the denoiser
    scene.render.resolution_x, scene.render.resolution_y = int(job['size'][0]), int(job['size'][1])
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'PNG'
    scene.render.filepath = os.path.join(JOB, 'still.png')
    bpy.ops.render.render(write_still=True)
    return dict(ok=os.path.exists(scene.render.filepath), output='still.png', version=bpy.app.version_string)


def main():
    try:
        with open(os.path.join(JOB, 'job.json')) as fh:
            res = still(json.load(fh))
    except BaseException as exc:                # noqa: BLE001 - the answer says what went wrong
        res = dict(ok=False, error='%s: %s' % (type(exc).__name__, exc), trace=traceback.format_exc()[-1500:])
    with open(os.path.join(JOB, 'result.json'), 'w') as fh:
        json.dump(res, fh)


main()
