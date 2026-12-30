"""
cad-engines — the CAD import/export worker (its own module).

The prf-backend base image is Alpine/musl; trimesh rides there, but
FreeCAD (OpenCASCADE, a large C++ stack) and STEP toolkits do not. This
Debian worker mirrors msci-engines: the backend's mathshapes/cad_remote
delegates over HTTP when a format needs a library the Alpine image lacks
(CAD_ENGINES_URL knob).

Contract (same honesty rule as the msci worker — capability() never
lies about what is installed):

  GET  /capability                 which importers/exporters are live.
  POST /cad/import   {filename, format, contentBase64}
                     -> {ok, volume, bbox, centroid, meshPoints,
                         triangles, parametricParams}
  POST /cad/generate {schema,units,nodes,root,recipe,generator,geometry_revision,interfaces}
                     -> native FCStd + digest + scoped save/reopen verification
  POST /cad/export   {format, meshPoints, triangles}
                     -> {ok, format, filename, contentType, contentBase64}
  POST /mech/assembly-build {specs, build_code_sha}     (mj-3, FreeCAD + the framework's assembly_worker baked in)
                     -> {ok, results{key: props, stl_b64, brep_b64, sha256s}, freecad_version, build_code_sha}

Baseline (always): trimesh imports STL/OBJ/PLY/GLTF/GLB and exports
STL/OBJ/GLB/three.js-JSON. FreeCAD (build-arg WITH_FREECAD=1) adds FCStd
import + STEP/FCStd export; it also covers STEP import.
"""

import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import math
import re
import threading

import falcon

# ---- optional heavy libs, probed once (honest capability) ----
try:
    import trimesh
    _TRIMESH = True
except Exception:
    _TRIMESH = False

try:
    import FreeCAD  # noqa: F401
    import Part     # noqa: F401
    import Mesh as FreeCADMesh  # noqa: F401
    _FREECAD = True
except Exception:
    _FREECAD = False


_FREECAD_LOCK = threading.RLock()


_TRIMESH_IMPORT = ('stl', 'obj', 'ply', 'gltf', 'glb', 'off')
_TRIMESH_EXPORT = ('stl', 'obj', 'glb', 'gltf', 'three-json', 'ply')
_FREECAD_IMPORT = ('fcstd', 'step', 'stp', 'iges', 'igs')
_FREECAD_EXPORT = ('step', 'stp', 'fcstd', 'iges')


def _centre(shape):
    """A STEP or IGES file reads as a Compound, which has no CenterOfMass
    (only a Solid has): fall back to the centre of gravity, then the box."""
    try:
        c = shape.CenterOfMass
    except AttributeError:
        c = getattr(shape, 'CenterOfGravity', None) or shape.BoundBox.Center
    return [float(c.x), float(c.y), float(c.z)]


def _capability():
    importers = list(_TRIMESH_IMPORT) if _TRIMESH else []
    exporters = list(_TRIMESH_EXPORT) if _TRIMESH else []
    if _FREECAD:
        importers += list(_FREECAD_IMPORT)
        exporters += list(_FREECAD_EXPORT)
    return {
        'ok': True, 'service': 'cad-engines',
        'trimesh': _TRIMESH, 'freecad': _FREECAD,
        'importFormats': importers, 'exportFormats': exporters,
        'mechAssemblyBuild': _mech_capability(),
        'nativeGeneration': {'available': _FREECAD, 'schema': 'polari.native-cad-plan.v1', 'profileSchema': 'polari.native-profile-plan.v1', 'profilePreview': _FREECAD, 'railSchema': 'polari.native-rail-plan.v1',
                             'formats': ['fcstd'] if _FREECAD else []},
        'note': 'trimesh is the always-on baseline; FreeCAD (WITH_FREECAD='
                '1) adds FCStd + STEP.',
        # res-2: declared resource footprint (labeled; res-3 measures).
        # trimesh import/export is strictly single-threaded — this
        # worker gains NOTHING from a big-compute node.
        'resources': {
            'minThreads': 1,
            'threadCeiling': 1,
            'cpuBenefit': 'none',
            'ramMb': 300,    # trimesh resident baseline
            'imageMb': 688,  # prf-cad-engines:staging on-disk size
            'fidelity': 'declared',
        },
    }


def _ext(fmt, filename):
    fmt = (fmt or '').lower().lstrip('.')
    if fmt:
        return fmt
    return (filename or '').lower().rsplit('.', 1)[-1]


class CapabilityResource:
    def on_get(self, req, resp):
        resp.media = _capability()


class ImportResource:
    def on_post(self, req, resp):
        body = req.media or {}
        fmt = _ext(body.get('format'), body.get('filename'))
        raw = body.get('contentBase64', '')
        try:
            data = base64.b64decode(raw)
        except Exception:
            resp.status = falcon.HTTP_400
            resp.media = {'ok': False, 'error': 'contentBase64 invalid'}
            return
        if fmt in _TRIMESH_IMPORT and _TRIMESH:
            resp.media = self._trimesh_import(data, fmt)
            return
        if fmt in _FREECAD_IMPORT and _FREECAD:
            with _FREECAD_LOCK:
                resp.media = self._freecad_import(data, fmt)
            return
        resp.status = falcon.HTTP_400
        resp.media = {'ok': False,
                      'error': f"no importer for '{fmt}' on this worker",
                      'capability': _capability()}

    def _trimesh_import(self, data, fmt):
        try:
            mesh = trimesh.load(io.BytesIO(data), file_type=fmt, force='mesh')
            b = mesh.bounds  # [[minx,miny,minz],[maxx,maxy,maxz]]
            return {
                'ok': True, 'importer': 'trimesh',
                'volume': float(abs(mesh.volume)),
                'bbox': [[float(b[0][i]), float(b[1][i])] for i in range(3)],
                'centroid': [float(c) for c in mesh.centroid],
                'meshPoints': [[float(v) for v in p]
                               for p in mesh.vertices.tolist()],
                'triangles': [[int(i) for i in f]
                              for f in mesh.faces.tolist()],
                'parametricParams': {},
            }
        except Exception as e:
            return {'ok': False, 'error': f'trimesh import failed: {e}'}

    def _freecad_import(self, data, fmt):
        import tempfile
        import os
        try:
            with tempfile.NamedTemporaryFile(suffix=f'.{fmt}',
                                             delete=False) as fh:
                fh.write(data)
                path = fh.name
            shape = Part.Shape()
            if fmt in ('fcstd',):
                doc = FreeCAD.openDocument(path)
                shapes = [o.Shape for o in doc.Objects
                          if hasattr(o, 'Shape')]
                shape = shapes[0].copy() if shapes else Part.Shape()
                params = {'freecadObjects': [o.Name for o in doc.Objects]}
                FreeCAD.closeDocument(doc.Name)
            else:
                shape.read(path)
                params = {}
            os.unlink(path)
            mesh_data = shape.tessellate(0.1)
            verts = [[float(v.x), float(v.y), float(v.z)]
                     for v in mesh_data[0]]
            faces = [[int(i) for i in f] for f in mesh_data[1]]
            bb = shape.BoundBox
            return {
                'ok': True, 'importer': 'freecad',
                'volume': float(shape.Volume),
                'bbox': [[bb.XMin, bb.XMax], [bb.YMin, bb.YMax],
                         [bb.ZMin, bb.ZMax]],
                'centroid': _centre(shape),
                'meshPoints': verts, 'triangles': faces,
                'parametricParams': params,
            }
        except Exception as e:
            return {'ok': False, 'error': f'freecad import failed: {e}'}


class ExportResource:
    def on_post(self, req, resp):
        body = req.media or {}
        fmt = (body.get('format') or 'glb').lower().lstrip('.')
        points = body.get('meshPoints') or []
        faces = body.get('triangles') or []
        if not points:
            resp.status = falcon.HTTP_400
            resp.media = {'ok': False, 'error': 'meshPoints required'}
            return
        if fmt == 'three-json':
            resp.media = self._three_json(points, faces)
            return
        if fmt in _TRIMESH_EXPORT and _TRIMESH:
            resp.media = self._trimesh_export(points, faces, fmt)
            return
        if fmt in _FREECAD_EXPORT and _FREECAD:
            with _FREECAD_LOCK:
                resp.media = self._freecad_export(points, faces, fmt)
            return
        resp.status = falcon.HTTP_400
        resp.media = {'ok': False,
                      'error': f"no exporter for '{fmt}' on this worker",
                      'capability': _capability()}

    def _trimesh_export(self, points, faces, fmt):
        try:
            mesh = trimesh.Trimesh(vertices=points, faces=faces or None)
            exported = mesh.export(file_type=fmt)
            if isinstance(exported, str):
                exported = exported.encode()
            return {'ok': True, 'format': fmt,
                    'filename': f'shape.{fmt}',
                    'contentType': 'model/gltf-binary' if fmt == 'glb'
                    else 'application/octet-stream',
                    'contentBase64': base64.b64encode(exported).decode()}
        except Exception as e:
            return {'ok': False, 'error': f'trimesh export failed: {e}'}

    def _three_json(self, points, faces):
        # A minimal three.js BufferGeometry JSON (position + index).
        flat_pos = [c for p in points for c in p]
        flat_idx = [i for f in faces for i in f]
        geometry = {
            'metadata': {'version': 4.5, 'type': 'BufferGeometry',
                         'generator': 'cad-engines'},
            'type': 'BufferGeometry',
            'data': {'attributes': {'position': {
                'itemSize': 3, 'type': 'Float32Array',
                'array': flat_pos, 'normalized': False}}},
        }
        if flat_idx:
            geometry['data']['index'] = {'type': 'Uint32Array',
                                         'array': flat_idx}
        payload = json.dumps(geometry).encode()
        return {'ok': True, 'format': 'three-json',
                'filename': 'shape.three.json',
                'contentType': 'application/json',
                'contentBase64': base64.b64encode(payload).decode()}

    def _freecad_export(self, points, faces, fmt):
        import tempfile
        import os
        try:
            m = FreeCADMesh.Mesh()
            for f in faces:
                m.addFacet(FreeCAD.Vector(*points[f[0]]),
                           FreeCAD.Vector(*points[f[1]]),
                           FreeCAD.Vector(*points[f[2]]))
            shape = Part.Shape()
            shape.makeShapeFromMesh(m.Topology, 0.1)
            with tempfile.NamedTemporaryFile(suffix=f'.{fmt}',
                                             delete=False) as fh:
                path = fh.name
            if fmt in ('step', 'stp'):
                shape.exportStep(path)
            elif fmt == 'iges':
                shape.exportIges(path)
            else:  # fcstd: a real FreeCAD document holding the one shape
                doc = FreeCAD.newDocument('export')
                doc.addObject('Part::Feature', 'Shape').Shape = shape
                doc.recompute()
                doc.saveAs(path)
                FreeCAD.closeDocument(doc.Name)
            with open(path, 'rb') as fh:
                data = fh.read()
            os.unlink(path)
            return {'ok': True, 'format': fmt, 'filename': f'shape.{fmt}',
                    'contentType': 'application/octet-stream',
                    'contentBase64': base64.b64encode(data).decode()}
        except Exception as e:
            return {'ok': False, 'error': f'freecad export failed: {e}'}


# Compact generation deliberately accepts a shallow declarative plan, not Python,
# files, expressions, imported document references or family-specific formulas.
_GENERATION_MAX_BYTES = 65536
_GENERATION_MAX_ARTIFACT = 16 * 1024 * 1024


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _validate_profile_plan(body):
    from pathlib import Path
    from profile_adapters import analytic_profile as profile
    fields={'schema','units','analytic_profile','recipe','generator','geometry_revision','interfaces'}
    if not isinstance(body,dict) or set(body)!=fields or body['units']!='mm' or body['generator']!='compact-voron-deck-1':
        raise ValueError('Unsupported native profile plan')
    recipe=body['recipe']
    if not isinstance(recipe,dict) or set(recipe)!={'schema','family','units','parameters','features'} or recipe['schema']!='polari.compact-part.v1' or recipe['family']!='voron-deck-panel' or recipe['units']!='mm' or recipe['features']!=[]:
        raise ValueError('Only the bounded deck recipe is supported')
    p=recipe['parameters']
    if not isinstance(p,dict) or set(p)!={'thickness_mm'}:raise ValueError('Deck thickness required')
    t=p['thickness_mm']
    if isinstance(t,bool) or not isinstance(t,(int,float)) or not .5<=t<=12:raise ValueError('Deck thickness outside 0.5 to 12 mm')
    raw=(Path(__file__).with_name('profile_adapters')/'profile_recipes'/'deck.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!='d4f707427125820033edc0f816bb500f4ade827297209c4752074756f45572b3':
        raise ValueError('Pinned worker profile mismatch')
    expected=profile.with_length(json.loads(raw),t)
    if profile.normalize(body['analytic_profile'])!=expected:raise ValueError('Only the pinned deck profile is supported')
    interfaces=[dict(id='bottom',kind='plane',origin_mm=[0,0,0],axis=[0,-1,0]),dict(id='top',kind='plane',origin_mm=[0,t,0],axis=[0,1,0])]
    if body['interfaces']!=interfaces:raise ValueError('Deck datum metadata mismatch')
    digest=hashlib.sha256(_canonical(dict(generator=body['generator'],recipe=recipe,analytic_profile=body['analytic_profile'])).encode()).hexdigest()
    if body['geometry_revision']!=digest:raise ValueError('Profile geometry revision mismatch')
    return body


def _validate_rail_plan(body):
    from profile_adapters import voron_profiles
    fields={'schema','units','rail_definition','recipe','generator','geometry_revision','interfaces'}
    if set(body)!=fields or body['units']!='mm' or body['generator']!='compact-voron-rail-1':
        raise ValueError('Unsupported native rail plan')
    r=body['recipe']
    if not isinstance(r,dict) or set(r)!={'schema','family','units','parameters','features'} or r['schema']!='polari.compact-part.v1' or r['family']!='voron-mgn7-rail' or r['units']!='mm' or r['features']!=[]:
        raise ValueError('Only the bounded rail recipe is supported')
    recipe=voron_profiles.default_recipe('voron-mgn7-rail');recipe['parameters']=r['parameters']
    expected=voron_profiles.compile_recipe(recipe)
    if body['rail_definition']!=expected or body['interfaces']!=expected['features']:
        raise ValueError('Rail profile, cut pattern and feature identities must match the recipe')
    digest=hashlib.sha256(_canonical(dict(generator=body['generator'],recipe=r,rail_definition=expected)).encode()).hexdigest()
    if body['geometry_revision']!=digest:raise ValueError('Rail geometry revision mismatch')
    return body


def _profile_solid(body):
    if body['schema']=='polari.native-rail-plan.v1':
        from profile_adapters.voron_profiles import native_shape
        return native_shape(body['rail_definition']['recipe'])
    from profile_adapters import analytic_profile as profile
    return profile.shape(body['analytic_profile'])


def _validate_generation(body):
    if isinstance(body,dict) and body.get('schema')=='polari.native-rail-plan.v1':
        return _validate_rail_plan(body)
    if isinstance(body,dict) and body.get('schema')=='polari.native-profile-plan.v1':
        return _validate_profile_plan(body)
    def keys(obj, fields):
        if not isinstance(obj, dict) or set(obj) != set(fields):
            raise ValueError('Generation plan has missing or unsupported fields')
    def number(v, positive=False):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v)>1000 or (positive and v<.001):
            raise ValueError('Plan geometry outside finite supported cm range')
    def vec(v, positive=False):
        if not isinstance(v,list) or len(v)!=3:raise ValueError('Three-component vector required')
        for n in v:number(n,positive)
    keys(body,['schema','units','nodes','root','recipe','generator','geometry_revision','interfaces'])
    if body['schema']!='polari.native-cad-plan.v1' or body['units']!='cm':
        raise ValueError('Supported plan schema and cm units required')
    if not isinstance(body['generator'],str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,79}',body['generator']):
        raise ValueError('Invalid generator identity')
    if not isinstance(body['recipe'],dict) or not isinstance(body['interfaces'],list) or not 2<=len(body['interfaces'])<=34:
        raise ValueError('Recipe and bounded interface metadata required')
    digest=hashlib.sha256(_canonical(dict(generator=body['generator'],recipe=body['recipe'])).encode()).hexdigest()
    if body['geometry_revision']!=digest:raise ValueError('Geometry revision does not match recipe metadata')
    nodes=body['nodes']
    if not isinstance(nodes,list) or not 2<=len(nodes)<=34:raise ValueError('Plan requires 2 to 34 nodes')
    seen=set()
    for i,node in enumerate(nodes):
        if not isinstance(node,dict):raise ValueError('Invalid node')
        identity=node.get('id')
        if not isinstance(identity,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,159}',identity) or identity in seen:
            raise ValueError('Unique bounded node IDs required')
        kind=node.get('kind')
        if i==len(nodes)-1:
            keys(node,['id','kind','op','children'])
            if kind!='csg' or node['op'] not in ('union','difference','intersection'):
                raise ValueError('Only final shallow CSG node supported')
            children=node['children']
            if not isinstance(children,list) or not children or any(not isinstance(v,str) for v in children) or len(children)!=len(set(children)) or set(children)!=seen:
                raise ValueError('Root must reference every primitive exactly once')
            if node['op'] in ('difference','intersection') and len(children)<2:
                raise ValueError('Boolean operation needs two or more primitives')
            if body['root']!=identity:raise ValueError('Root must be final node')
        else:
            keys(node,['id','kind','parameters']);p=node['parameters']
            if kind=='box':
                keys(p,['size','center']);vec(p['size'],True);vec(p['center'])
            elif kind=='cylinder':
                keys(p,['radius','height','axis','center'])
                # Radius is half a supported >=0.01 mm diameter.
                number(p['radius']);number(p['height'],True);vec(p['center'])
                if p['radius']<.0005 or p['axis']!='z':raise ValueError('Positive radius and local Z cylinder required')
            else:raise ValueError('Only box and cylinder primitives supported')
        seen.add(identity)
    return body


def _generate_native(body):
    """Called only under the process-local FreeCAD lock; no client paths used."""
    import tempfile
    from pathlib import Path
    doc=None;reopened=None
    with tempfile.TemporaryDirectory(prefix='polari-cad-') as directory:
        try:
            doc=FreeCAD.newDocument('CompactGeneration')
            objects={}
            # Scale exactly once here: declarative shape coordinates are cm,
            # native FreeCAD geometry and recorded semantic interfaces are mm.
            scale=10.0
            if body['schema'] in ('polari.native-profile-plan.v1','polari.native-rail-plan.v1'):
                from profile_adapters import analytic_profile as profile
                obj=doc.addObject('Part::Feature','NativeProfile')
                obj.Shape=_profile_solid(body)
                objects['profile']=obj
            for node in body.get('nodes',[]):
                kind=node['kind']
                if kind in ('box','cylinder'):
                    p=node['parameters'];center=[v*scale for v in p['center']]
                    obj=doc.addObject('Part::Box' if kind=='box' else 'Part::Cylinder','Primitive')
                    if kind=='box':
                        size=[v*scale for v in p['size']]
                        obj.Length,obj.Width,obj.Height=size
                        obj.Placement.Base=FreeCAD.Vector(*[center[i]-size[i]/2 for i in range(3)])
                    else:
                        obj.Radius=p['radius']*scale;obj.Height=p['height']*scale
                        obj.Placement.Base=FreeCAD.Vector(center[0],center[1],center[2]-obj.Height.Value/2)
                    obj.Label=node['id'];objects[node['id']]=obj
                else:
                    children=[objects[k] for k in node['children']]
                    result=children[0]
                    for tool in children[1:]:
                        operation={'union':'Part::Fuse','difference':'Part::Cut','intersection':'Part::Common'}[node['op']]
                        obj=doc.addObject(operation,'Boolean');obj.Base=result;obj.Tool=tool;obj.Refine=True
                        result=obj
                    objects[node['id']]=result
            result=objects[body.get('root','profile')];result.Label='Generated compact solid'
            metadata={'CompactRecipe':_canonical(body['recipe']),'GeometryRevision':body['geometry_revision'],
                      'InterfacesJSON':_canonical(body['interfaces']),'GenerationPlan':_canonical(body)}
            for key,value in metadata.items():
                result.addProperty('App::PropertyString',key,'Polari');setattr(result,key,value);result.setEditorMode(key,1)
            doc.recompute()
            if not result.Shape.isValid() or len(result.Shape.Solids)!=1 or result.Shape.Volume<=0:
                raise ValueError('Plan did not produce one valid positive-volume solid')
            reference=result.Shape.copy();object_name=result.Name
            path=Path(directory)/'generated.FCStd'
            doc.saveAs(str(path));FreeCAD.closeDocument(doc.Name);doc=None
            reopened=FreeCAD.openDocument(str(path));reopened.recompute();candidate=reopened.getObject(object_name)
            if candidate is None or not candidate.Shape.isValid() or len(candidate.Shape.Solids)!=1:
                raise ValueError('Native round trip did not preserve a valid solid')
            shape=candidate.Shape
            if any(getattr(candidate,k)!=v for k,v in metadata.items()):raise ValueError('Native metadata round trip mismatch')
            bounds=max(abs(getattr(reference.BoundBox,k)-getattr(shape.BoundBox,k)) for k in ['XMin','XMax','YMin','YMax','ZMin','ZMax'])
            residuals=dict(volume_delta_mm3=abs(reference.Volume-shape.Volume),
                           generated_minus_reopened_mm3=reference.cut(shape).Volume,
                           reopened_minus_generated_mm3=shape.cut(reference).Volume)
            if not math.isfinite(bounds) or bounds>1e-6 or any(not math.isfinite(v) or not 0<=v<=1e-6 for v in residuals.values()):
                raise ValueError('Native round-trip geometry mismatch')
            data=path.read_bytes()
            if len(data)>_GENERATION_MAX_ARTIFACT:raise ValueError('Native artifact exceeds supported size')
            return dict(ok=True,format='fcstd',filename='compact-'+body['geometry_revision']+'.FCStd',
                        contentType='application/octet-stream',contentBase64=base64.b64encode(data).decode(),
                        sha256=hashlib.sha256(data).hexdigest(),geometry_revision=body['geometry_revision'],
                        plan_sha256=hashlib.sha256(_canonical(body).encode()).hexdigest(),engine=dict(name='FreeCAD',version=FreeCAD.Version()),
                        verification=dict(status='roundtrip-passed',scope='generated native FCStd save/reopen only',
                            source_equivalence_checked=False,physical_qualification=False,bounds_max_delta_mm=bounds,
                            length_tolerance_mm=1e-6,volume_tolerance_mm3=1e-6,**residuals))
        finally:
            if doc is not None:FreeCAD.closeDocument(doc.Name)
            if reopened is not None:FreeCAD.closeDocument(reopened.Name)


class GenerateResource:
    def on_post(self, req, resp):
        try:
            raw=req.bounded_stream.read(_GENERATION_MAX_BYTES+1)
            if len(raw)>_GENERATION_MAX_BYTES:raise ValueError('Generation plan exceeds 64 KiB')
            body=_validate_generation(json.loads(raw))
        except (ValueError,TypeError,KeyError,OverflowError,RecursionError) as exc:
            resp.status=falcon.HTTP_400;resp.media=dict(ok=False,error=str(exc));return
        if not _FREECAD:
            resp.status=falcon.HTTP_503;resp.media=dict(ok=False,error='Native FreeCAD generation unavailable on this worker',capability=_capability());return
        try:
            with _FREECAD_LOCK:
                resp.media=_generate_native(body)
        except Exception as exc:
            resp.status=falcon.HTTP_400;resp.media=dict(ok=False,error='Native generation failed: '+str(exc))


class NativePreviewResource:
    def on_post(self,req,resp):
        try:
            raw=req.bounded_stream.read(_GENERATION_MAX_BYTES+1)
            if len(raw)>_GENERATION_MAX_BYTES:raise ValueError('Preview plan exceeds 64 KiB')
            body=_validate_generation(json.loads(raw))
            if body['schema'] not in ('polari.native-profile-plan.v1','polari.native-rail-plan.v1'):raise ValueError('Native preview requires a supported profile plan')
        except (ValueError,TypeError,KeyError,OverflowError,RecursionError) as exc:
            resp.status=falcon.HTTP_400;resp.media=dict(ok=False,error=str(exc));return
        if not _FREECAD:
            resp.status=falcon.HTTP_503;resp.media=dict(ok=False,error='Native FreeCAD preview unavailable');return
        try:
            from profile_adapters import analytic_profile as profile
            with _FREECAD_LOCK:
                solid=_profile_solid(body)
                points,triangles=solid.tessellate(0.1)
                if len(points)>200000 or len(triangles)>400000:raise ValueError('Native preview mesh exceeds limits')
                resp.media=dict(ok=True,geometry_revision=body['geometry_revision'],
                    plan_sha256=hashlib.sha256(_canonical(body).encode()).hexdigest(),shape_units='cm',
                    mesh=dict(points=[[p.x/10,p.y/10,p.z/10] for p in points],triangles=[list(t) for t in triangles]))
        except Exception as exc:
            resp.status=falcon.HTTP_400;resp.media=dict(ok=False,error='Native preview failed: '+str(exc))


class SystemInfoResource:
    """Host specs for the node this worker runs on (res-1 remote
    inventory pull) — mirrors msci-engines' /system-info. stdlib-only,
    same response shape as the backend's endpoint."""

    def on_get(self, req, resp):
        import os
        import platform
        import shutil
        mem = {}
        try:
            with open('/proc/meminfo') as f:
                for line in f:
                    parts = line.split()
                    if parts and parts[0].rstrip(':') in (
                            'MemTotal', 'MemAvailable'):
                        mem[parts[0].rstrip(':')] = int(parts[1]) * 1024
        except (OSError, ValueError, IndexError):
            pass
        total = mem.get('MemTotal', 0)
        avail = mem.get('MemAvailable', 0)
        cg_limit = 0
        for path in ('/sys/fs/cgroup/memory.max',
                     '/sys/fs/cgroup/memory/memory.limit_in_bytes'):
            try:
                with open(path) as f:
                    raw = f.read().strip()
                if raw != 'max':
                    limit = int(raw)
                    cg_limit = 0 if limit >= (1 << 60) else limit
                break
            except (OSError, ValueError):
                continue
        try:
            usage = shutil.disk_usage('/')
            disk = {'totalBytes': usage.total, 'freeBytes': usage.free}
        except OSError:
            disk = {'totalBytes': 0, 'freeBytes': 0}
        process = {}
        try:
            with open('/proc/self/status') as f:
                for line in f:
                    if line.startswith(('VmRSS', 'VmHWM')):
                        key = 'residentMb' if line.startswith(
                            'VmRSS') else 'peakMb'
                        process[key] = round(
                            int(line.split()[1]) / 1024.0, 1)
        except (OSError, ValueError, IndexError):
            pass
        resp.media = [{'system-info': {
            'platform': {
                'systemType': platform.system(),
                'networkName': os.environ.get(
                    'HOSTNAME', platform.node()),
                'arch': platform.machine(),
                'isContainerized': True,
                'service': 'cad-engines',
            },
            'cpu': {
                'numLogicalCPUs': os.cpu_count() or 0,
                'numPhysicalCPUs': 0,
                'currentUsagePercent': 0,
            },
            'memory': {
                'total': total,
                'available': avail,
                'percentUsed': round(
                    (total - avail) * 100.0 / total, 1)
                if total else 0,
                'cgroupLimitBytes': cg_limit,
            },
            'disk': disk,
            'process': process,
        }}]


# ---- mj-3: mech's B-rep build on the isle (Dustin 2026-12-21: "The freecad should be pointing to the freecad engine
# on the isle or freecad app bound to the isle, because this is meant to be isle functionality done via polari") ----
#: the framework's own code, baked into the image (or mounted) from the rf-node's polari-framework: the build runs the
#: SAME assembly_worker.py the framework runs locally, so the caller checks its sha256 (CONTRACT, like baybe_solve)
FRAMEWORK = os.environ.get('POLARI_FRAMEWORK_DIR', '/srv/framework')
MECH_WORKER = os.path.join(FRAMEWORK, 'modules', 'mech', 'custom', 'freecad', 'assembly_worker.py')
MECH_CACHE = os.environ.get('MECH_BUILD_CACHE', '/tmp/mech-build-cache')
MECH_MAX_SPECS = int(os.environ.get('WORKER_MAX_SPECS', '400'))
KEEPALIVE_S = float(os.environ.get('WORKER_KEEPALIVE_S', '20'))
_MECH_LOCK = threading.Lock()


def _sha_file(path):
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


def _mech_capability():
    if not (_FREECAD and os.path.exists(MECH_WORKER)):
        return {'available': False, 'why': 'FreeCAD %s; framework worker %s' % (
            'present' if _FREECAD else 'absent', 'present' if os.path.exists(MECH_WORKER) else 'absent')}
    sha_path = os.path.join(FRAMEWORK, 'FRAMEWORK_SHA')
    mods = os.path.join(FRAMEWORK, 'modules')
    if mods not in sys.path:
        sys.path.insert(0, mods)
    from mech.custom.freecad.build_code import build_code_sha
    return {'available': True, 'build_code_sha': build_code_sha(mods), 'worker_sha256': _sha_file(MECH_WORKER),
            'framework_sha': open(sha_path).read().strip() if os.path.exists(sha_path) else 'not recorded'}


def _mech_build(specs):
    """One build through the framework's assembly_worker (its own process, the same interpreter) -> (status, media)."""
    req = {'op': 'build', 'id': 1, 'specs': specs, 'cache_dir': MECH_CACHE}
    with _MECH_LOCK:                                  # one FreeCAD build at a time per worker process
        p = subprocess.run([sys.executable, '-u', MECH_WORKER, '--server'], cwd='/tmp', capture_output=True,
                           input=(json.dumps(req) + '\n' + json.dumps({'op': 'version', 'id': 2}) + '\n'
                                  + json.dumps({'op': 'shutdown', 'id': 3}) + '\n').encode(), timeout=3600)
    msgs = {}
    for line in p.stdout.decode('utf-8', 'replace').splitlines():
        if line.startswith('@@ASM '):
            m = json.loads(line[6:])
            msgs[m.get('id')] = m
    if 1 not in msgs or 'error' in msgs[1]:
        return falcon.HTTP_422, {'ok': False, 'error': 'the build failed: %s' % (
            msgs.get(1, {}).get('error') or p.stderr.decode('utf-8', 'replace')[-800:])}
    out = {}
    for key, r in msgs[1]['result'].items():
        if 'error' in r:
            out[key] = r
            continue
        r = dict(r)
        for ext in ('stl', 'brep'):
            data = open(r.pop(ext), 'rb').read()
            r[ext + '_b64'] = base64.b64encode(data).decode('ascii')
            r[ext + '_sha256'] = hashlib.sha256(data).hexdigest()
        out[key] = r
    return falcon.HTTP_200, {'ok': True, 'results': out, 'freecad_version': msgs.get(2, {}).get('result', {}).get(
        'version'), **_mech_capability()}


class MechAssemblyBuildResource:
    """POST {specs: {key: spec}, build_code_sha} -> per key the B-rep props (volume, centre of mass, inertia, area,
    box), the STL and BREP bytes (base64, with their sha256) and the tessellation. One fixed call, no code from the
    caller; the specs are data for the framework's own build_spec. A caller whose build code (build_code.BUILD_FILES)
    differs is refused (409); an unrelated framework change does not matter."""

    def on_post(self, req, resp):
        cap = _mech_capability()
        if not cap['available']:
            resp.status = falcon.HTTP_503
            resp.media = {'ok': False, 'error': 'mech assembly build is not available here: %s' % cap['why']}
            return
        body = req.media if isinstance(req.media, dict) else {}
        specs = body.get('specs')
        if not isinstance(specs, dict) or not specs:
            resp.status = falcon.HTTP_422
            resp.media = {'ok': False, 'error': 'specs {key: spec} is required'}
            return
        if len(specs) > MECH_MAX_SPECS:
            resp.status = falcon.HTTP_413
            resp.media = {'ok': False, 'error': 'at most WORKER_MAX_SPECS %d specs' % MECH_MAX_SPECS}
            return
        want = body.get('build_code_sha')
        if want != cap['build_code_sha']:             # the build's own files only (build_code.BUILD_FILES)
            resp.status = falcon.HTTP_409
            resp.media = {'ok': False, 'error': 'the caller\'s build code (%s) is not this engine\'s (%s): rebuild '
                                                'the image (sync-framework.sh) from a framework with the same build '
                                                'files' % (want, cap['build_code_sha'])}
            return
        done = {}
        job = threading.Thread(target=lambda: done.update(zip(('status', 'media'), _mech_build(specs))), daemon=True)
        job.start()
        job.join(KEEPALIVE_S if KEEPALIVE_S > 0 else None)
        if not job.is_alive():
            resp.status = done.get('status', falcon.HTTP_500)
            resp.media = done.get('media', {'ok': False, 'error': 'the build left no answer'})
            return
        resp.status = falcon.HTTP_200                 # still building: stream spaces, then the JSON (keep-alive)
        resp.content_type = falcon.MEDIA_JSON
        resp.set_header('X-Accel-Buffering', 'no')
        resp.stream = _alive(job, done)


def _alive(job, done):
    while True:
        job.join(KEEPALIVE_S)
        if not job.is_alive():
            break
        yield b' '
    media = dict(done.get('media', {'ok': False, 'error': 'the build left no answer'}))
    if not str(done.get('status', '')).startswith('200'):
        media['status'] = int(str(done.get('status', falcon.HTTP_500)).split()[0])
    yield json.dumps(media).encode()


app = falcon.App()
app.add_route('/capability', CapabilityResource())
app.add_route('/system-info', SystemInfoResource())
app.add_route('/cad/import', ImportResource())
app.add_route('/cad/export', ExportResource())
app.add_route('/mech/assembly-build', MechAssemblyBuildResource())
app.add_route('/cad/generate', GenerateResource())
app.add_route('/cad/preview', NativePreviewResource())
