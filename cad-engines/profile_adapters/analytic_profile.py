"""Source-pinned analytic profile extrusion through FreeCAD's existing kernel.

The compact representation contains mathematical line/circular-arc functions,
not BRep bytes. Regeneration never opens the source CAD. This preserves an
extruded solid, not its original design history or manufacturing qualification.
"""
import copy
import hashlib
import json
import math
from pathlib import Path
import re

SCHEMA = 'polari.analytic-profile-extrusion.v1'
VERSION = 'analytic-profile-extrusion-1'
TOLERANCE_MM = 1e-7
LIMIT = 1e6


def _number(value, label, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(label+' must be numeric')
    try: value = float(value)
    except OverflowError as exc: raise ValueError(label+' out of range') from exc
    if not math.isfinite(value) or abs(value)>LIMIT or (positive and value<0.01):
        raise ValueError(label+' outside finite supported range')
    return 0.0 if value==0 else value


def _vector(value, label, unit=False):
    if not isinstance(value,list) or len(value)!=3: raise ValueError(label+' must be a 3-vector')
    result=[_number(v,label) for v in value]
    if unit and abs(math.hypot(*result)-1)>1e-10: raise ValueError(label+' must be a unit vector')
    return result


def _keys(value, keys, label):
    if not isinstance(value,dict) or set(value)!=set(keys): raise ValueError('Invalid '+label+' fields')


def _dot(a,b): return sum(x*y for x,y in zip(a,b))
def _sub(a,b): return [x-y for x,y in zip(a,b)]
def _distance(a,b): return math.hypot(*_sub(a,b))


def curve_point(curve, t):
    """Evaluate the declared analytic curve, not an implicit distance field."""
    if curve['kind']=='line':
        return [a+t*(b-a) for a,b in zip(curve['start_mm'],curve['end_mm'])]
    return [c+curve['radius_mm']*(u*math.cos(t)+v*math.sin(t))
            for c,u,v in zip(curve['center_mm'],curve['u'],curve['v'])]


def _endpoints(curve):
    if curve['kind']=='line': return curve['start_mm'],curve['end_mm']
    return curve_point(curve,curve['start_rad']),curve_point(curve,curve['end_rad'])


def normalize(recipe):
    _keys(recipe,['schema','generator_version','family_id','name','units','source','plane','loops','extrusion'],'recipe')
    if recipe['schema']!=SCHEMA or recipe['generator_version']!=VERSION or recipe['family_id']!='analytic-profile-extrusion' or recipe['units']!='mm':
        raise ValueError('Unsupported analytic profile schema/version/units')
    if not isinstance(recipe['name'],str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,79}',recipe['name']):
        raise ValueError('Stable profile name required')
    _keys(recipe['source'],['ref','sha256','face_index'],'source')
    source=recipe['source']
    if not isinstance(source['ref'],str) or not source['ref'] or not isinstance(source['sha256'],str) or not re.fullmatch('[a-f0-9]{64}',source['sha256']):
        raise ValueError('Explicit source reference and SHA256 required')
    if isinstance(source['face_index'],bool) or not isinstance(source['face_index'],int) or not 0<=source['face_index']<100000:
        raise ValueError('Zero-based source face index required')
    _keys(recipe['plane'],['origin_mm','normal'],'plane')
    origin=_vector(recipe['plane']['origin_mm'],'plane origin'); normal=_vector(recipe['plane']['normal'],'plane normal',True)
    _keys(recipe['extrusion'],['direction','length_mm'],'extrusion')
    direction=_vector(recipe['extrusion']['direction'],'extrusion direction',True)
    length=_number(recipe['extrusion']['length_mm'],'extrusion length',True)
    if abs(abs(_dot(direction,normal))-1)>1e-10: raise ValueError('Only extrusion normal to the profile is supported')
    raw=recipe['loops']
    if not isinstance(raw,list) or not 1<=len(raw)<=64: raise ValueError('One outer loop and at most 63 hole loops required')
    loops=[]; count=0
    def coplanar(p):
        if abs(_dot(_sub(p,origin),normal))>TOLERANCE_MM: raise ValueError('Curve outside declared profile plane')
    for i,loop in enumerate(raw):
        _keys(loop,['role','curves'],'loop')
        if loop['role']!=('outer' if i==0 else 'hole'): raise ValueError('Outer loop must be first; subsequent loops are holes')
        if not isinstance(loop['curves'],list) or not loop['curves']: raise ValueError('Empty profile loop')
        curves=[]
        for c in loop['curves']:
            count+=1
            if count>1024: raise ValueError('Profile exceeds 1024 curves')
            if not isinstance(c,dict): raise ValueError('Curve object required')
            if c.get('kind')=='line':
                _keys(c,['kind','start_mm','end_mm'],'line')
                a=_vector(c['start_mm'],'line start'); b=_vector(c['end_mm'],'line end')
                if _distance(a,b)<=TOLERANCE_MM: raise ValueError('Zero length line')
                coplanar(a);coplanar(b)
                curves.append(dict(kind='line',start_mm=a,end_mm=b))
            elif c.get('kind')=='circle-arc':
                _keys(c,['kind','center_mm','radius_mm','u','v','start_rad','end_rad'],'circle arc')
                center=_vector(c['center_mm'],'circle center');u=_vector(c['u'],'circle u',True);v=_vector(c['v'],'circle v',True)
                radius=_number(c['radius_mm'],'circle radius',True);a=_number(c['start_rad'],'arc start');b=_number(c['end_rad'],'arc end')
                if abs(_dot(u,v))>1e-10 or abs(_dot(u,normal))>1e-10 or abs(_dot(v,normal))>1e-10:
                    raise ValueError('Circle basis must be orthonormal and in the profile plane')
                if not 1e-10<abs(b-a)<=2*math.pi+1e-10: raise ValueError('Arc sweep must be nonzero and no more than one turn')
                coplanar(center)
                curves.append(dict(kind='circle-arc',center_mm=center,radius_mm=radius,u=u,v=v,start_rad=a,end_rad=b))
            else: raise ValueError('Only analytic lines and circular arcs are supported')
        for j,c in enumerate(curves):
            if _distance(_endpoints(c)[1],_endpoints(curves[(j+1)%len(curves)])[0])>TOLERANCE_MM:
                raise ValueError('Profile loop is not ordered and closed')
        loops.append(dict(role=loop['role'],curves=curves))
    return dict(schema=SCHEMA,generator_version=VERSION,family_id='analytic-profile-extrusion',name=recipe['name'],units='mm',
                source=copy.deepcopy(source),plane=dict(origin_mm=origin,normal=normal),loops=loops,extrusion=dict(direction=direction,length_mm=length))


def revision(recipe):
    return hashlib.sha256(json.dumps(normalize(recipe),sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def with_length(recipe, length_mm):
    result=copy.deepcopy(recipe);result['extrusion']['length_mm']=length_mm
    return normalize(result)


def analytic_functions(recipe):
    """Plain parameter-function descriptors; NOT registered MatrixEquation rows.

    Expressions are explanatory constants, never evaluated as user-supplied code.
    A circle's parameters are radians; a line uses t in [0,1]. Units are mm.
    """
    recipe=normalize(recipe)
    functions=[]
    for i,loop in enumerate(recipe['loops']):
        for j,c in enumerate(loop['curves']):
            if c['kind']=='line':
                f=dict(expression='p(t) = start + t * (end - start)',t_domain=[0,1],parameters=copy.deepcopy(c))
            else:
                f=dict(expression='p(t) = center + radius * (u*cos(t) + v*sin(t))',t_domain=[c['start_rad'],c['end_rad']],parameters=copy.deepcopy(c))
            functions.append(dict(id=f'loop-{i}-curve-{j}',**f))
    return dict(units='mm',curves=functions,solid='profile swept by s*direction for 0 <= s <= length_mm',
                extrusion=recipe['extrusion'],matrix_equation_rows_registered=False)


def extract(source_path, face_index, extrusion_vector_mm, *, name):
    """Read a planar analytic face once; retain its exact numerical curve data."""
    import Part
    path=Path(source_path);source_hash=hashlib.sha256(path.read_bytes()).hexdigest()
    shape=Part.read(str(path))
    if isinstance(face_index,bool) or not isinstance(face_index,int) or not 0<=face_index<len(shape.Faces):
        raise ValueError('Invalid source face index')
    face=shape.Faces[face_index]
    if type(face.Surface).__name__!='Plane': raise ValueError('Planar source face required')
    vector=_vector(extrusion_vector_mm,'extrusion vector');length=math.hypot(*vector)
    if length<0.01: raise ValueError('Positive extrusion length required')
    normal=list(face.normalAt(0,0));origin=list(face.Vertexes[0].Point)
    wires=[face.OuterWire]+[w for w in face.Wires if not w.isSame(face.OuterWire)]
    loops=[]
    for i,wire in enumerate(wires):
        curves=[]
        for e in wire.OrderedEdges:
            a,b=e.FirstParameter,e.LastParameter
            if e.Orientation=='Reversed':a,b=b,a
            c=e.Curve
            if type(c).__name__=='Line':
                curves.append(dict(kind='line',start_mm=list(e.valueAt(a)),end_mm=list(e.valueAt(b))))
            elif type(c).__name__=='Circle':
                curves.append(dict(kind='circle-arc',center_mm=list(c.Center),radius_mm=c.Radius,u=list(c.XAxis),v=list(c.YAxis),start_rad=a,end_rad=b))
            else: raise ValueError('Unsupported source curve: '+type(c).__name__)
        loops.append(dict(role='outer' if i==0 else 'hole',curves=curves))
    return normalize(dict(schema=SCHEMA,generator_version=VERSION,family_id='analytic-profile-extrusion',name=name,units='mm',
        source=dict(ref=str(path),sha256=source_hash,face_index=face_index),plane=dict(origin_mm=origin,normal=normal),
        loops=loops,extrusion=dict(direction=[x/length for x in vector],length_mm=length)))


def profile_face(recipe):
    import FreeCAD as A
    import Part
    recipe=normalize(recipe);faces=[];wires=[]
    def vector(p):return A.Vector(*p)
    for loop in recipe['loops']:
        edges=[]
        for c in loop['curves']:
            if c['kind']=='line':
                edges.append(Part.makeLine(vector(c['start_mm']),vector(c['end_mm'])))
            elif abs(abs(c['end_rad']-c['start_rad'])-2*math.pi)<=1e-10:
                normal=vector(c['u']).cross(vector(c['v']))
                edge=Part.makeCircle(c['radius_mm'],vector(c['center_mm']),normal)
                if c['end_rad']<c['start_rad']:edge.reverse()
                edges.append(edge)
            else:
                a,b=c['start_rad'],c['end_rad']
                edges.append(Part.Arc(vector(curve_point(c,a)),vector(curve_point(c,(a+b)/2)),vector(curve_point(c,b))).toShape())
        wire=Part.Wire(edges)
        if not wire.isClosed() or not wire.isValid():raise ValueError('Invalid closed analytic wire')
        face=Part.Face(wire)
        if not face.isValid() or face.Area<=0:raise ValueError('Invalid planar profile face')
        wires.append(wire);faces.append(face)
    outer=faces[0];result=outer
    for i,hole in enumerate(faces[1:],1):
        if abs(outer.common(hole).Area-hole.Area)>1e-7 or wires[0].distToShape(wires[i])[0]<=TOLERANCE_MM:
            raise ValueError('Hole must lie strictly inside outer profile')
        for j,previous in enumerate(faces[1:i],1):
            if previous.common(hole).Area>1e-7 or wires[j].distToShape(wires[i])[0]<=TOLERANCE_MM:
                raise ValueError('Profile holes cannot overlap or touch')
        result=result.cut(hole)
    if not result.isValid() or len(result.Faces)!=1 or result.Area<=0:raise ValueError('Profile did not produce one valid face')
    return result.Faces[0]


def shape(recipe):
    import FreeCAD as A
    recipe=normalize(recipe)
    extrusion=recipe['extrusion']
    result=profile_face(recipe).extrude(A.Vector(*[v*extrusion['length_mm'] for v in extrusion['direction']]))
    if not result.isValid() or len(result.Solids)!=1 or result.Volume<=0:raise ValueError('Extrusion did not produce one valid solid')
    return result


def build(doc,recipe):
    """Native Part::Extrusion over analytic edges; no Python proxy on reopen."""
    import FreeCAD as A
    recipe=normalize(recipe);face=profile_face(recipe)
    profile=doc.addObject('Part::Feature','AnalyticProfile');profile.Shape=face
    profile.Label=recipe['name']+' profile'
    result=doc.addObject('Part::Extrusion','AnalyticExtrusion');result.Base=profile
    result.Dir=A.Vector(*recipe['extrusion']['direction']);result.LengthFwd=recipe['extrusion']['length_mm'];result.Solid=True
    result.Label=recipe['name']
    for key,value in [('AnalyticRecipe',json.dumps(recipe,sort_keys=True,allow_nan=False)),('GeometryRevision',revision(recipe)),
                      ('SourceSHA256',recipe['source']['sha256'])]:
        result.addProperty('App::PropertyString',key,'Polari');setattr(result,key,value);result.setEditorMode(key,1)
    doc.recompute()
    if not result.Shape.isValid() or len(result.Shape.Solids)!=1 or result.Shape.Volume<=0:raise ValueError('Invalid native profile extrusion')
    return result


def compare(reference,candidate,*,length_tolerance_mm=1e-6,volume_tolerance_mm3=1e-6):
    """Numerical solid comparison only; no inferred semantic interfaces/history."""
    for value in [length_tolerance_mm,volume_tolerance_mm3]:
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<=0:
            raise ValueError('Finite positive tolerances required')
    report=dict(equivalent=False,scope='nominal-solid-only',length_tolerance_mm=length_tolerance_mm,
                volume_tolerance_mm3=volume_tolerance_mm3,semantic_interfaces_checked=False,physical_qualification=False)
    try:
        report['valid_single_solids']=all(s.isValid() and len(s.Solids)==1 and s.Volume>0 for s in (reference,candidate))
        if not report['valid_single_solids']:return report
        report['bounds_max_delta_mm']=max(abs(getattr(reference.BoundBox,k)-getattr(candidate.BoundBox,k)) for k in ['XMin','XMax','YMin','YMax','ZMin','ZMax'])
        report['volume_delta_mm3']=abs(reference.Volume-candidate.Volume)
        report['reference_minus_candidate_mm3']=reference.cut(candidate).Volume
        report['candidate_minus_reference_mm3']=candidate.cut(reference).Volume
        residuals=[report[k] for k in ['volume_delta_mm3','reference_minus_candidate_mm3','candidate_minus_reference_mm3']]
        report['equivalent']=bool(report['bounds_max_delta_mm']<=length_tolerance_mm and all(math.isfinite(v) and 0<=v<=volume_tolerance_mm3 for v in residuals))
    except Exception as exc:report['error']=str(exc)
    return report
