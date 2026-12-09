"""
host-worker job, run INSIDE FreeCAD's command-line program (no window): read job.json in the job folder, write
result.json there. The answers have the shapes of the cad-engines worker (cad_service.py), so a caller does not
care which of the two a device offers.

  {"op": "import", "input": "in.step", "format": "step"}           -> volume, bbox, centroid, meshPoints, triangles
  {"op": "export", "format": "step", "meshPoints": [...], "triangles": [...]}   -> writes out.<format>
"""
import json
import os
import traceback

JOB = os.environ.get('POLARI_JOB_DIR') or os.getcwd()


def _centre(shape):
    try:
        c = shape.CenterOfMass
    except AttributeError:                      # a STEP or IGES file reads as a Compound
        c = getattr(shape, 'CenterOfGravity', None) or shape.BoundBox.Center
    return [float(c.x), float(c.y), float(c.z)]


def op_import(job):
    import FreeCAD
    import Part
    path, fmt, params = os.path.join(JOB, job['input']), job['format'], {}
    if fmt == 'fcstd':
        doc = FreeCAD.openDocument(path)
        shapes = [o.Shape for o in doc.Objects if hasattr(o, 'Shape')]
        shape = shapes[0].copy() if shapes else Part.Shape()
        params = {'freecadObjects': [o.Name for o in doc.Objects]}
        FreeCAD.closeDocument(doc.Name)
    else:
        shape = Part.Shape()
        shape.read(path)
    pts, faces = shape.tessellate(float(job.get('tolerance') or 0.1))
    bb = shape.BoundBox
    return dict(ok=True, importer='freecad', volume=float(shape.Volume),
                bbox=[[bb.XMin, bb.XMax], [bb.YMin, bb.YMax], [bb.ZMin, bb.ZMax]], centroid=_centre(shape),
                meshPoints=[[float(v.x), float(v.y), float(v.z)] for v in pts],
                triangles=[[int(i) for i in f] for f in faces], parametricParams=params)


def op_export(job):
    import FreeCAD
    import Mesh
    import Part
    fmt, pts = job['format'], job['meshPoints']
    m = Mesh.Mesh()
    for f in job['triangles']:
        m.addFacet(FreeCAD.Vector(*pts[f[0]]), FreeCAD.Vector(*pts[f[1]]), FreeCAD.Vector(*pts[f[2]]))
    shape = Part.Shape()
    shape.makeShapeFromMesh(m.Topology, 0.1)
    out = os.path.join(JOB, 'out.' + fmt)
    if fmt in ('step', 'stp'):
        shape.exportStep(out)
    elif fmt == 'iges':
        shape.exportIges(out)
    else:                                       # fcstd: a FreeCAD document holding the one shape
        doc = FreeCAD.newDocument('export')
        doc.addObject('Part::Feature', 'Shape').Shape = shape
        doc.recompute()
        doc.saveAs(out)
        FreeCAD.closeDocument(doc.Name)
    return dict(ok=True, format=fmt, output='out.' + fmt)


def main():
    try:
        with open(os.path.join(JOB, 'job.json')) as fh:
            job = json.load(fh)
        import FreeCAD
        res = {'import': op_import, 'export': op_export}[job['op']](job)
        res['version'] = '.'.join(str(x) for x in FreeCAD.Version()[:3])
    except BaseException as exc:                # noqa: BLE001 - the answer says what went wrong
        res = dict(ok=False, error='%s: %s' % (type(exc).__name__, exc), trace=traceback.format_exc()[-1500:])
    with open(os.path.join(JOB, 'result.json'), 'w') as fh:
        json.dump(res, fh)


main()
