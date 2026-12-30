"""Measured source mounting features through existing MathShapes/FreeCAD kernels.

The rail math body is an explicit envelope; combining an independently extracted
analytic rail profile with these cuts is a separate native representation.
"""
import copy
import hashlib
import json
import math

VERSION='source-mounting-features-1'
SOURCES={
 'mgn7-rail-mount-pattern':dict(product_definition=2452827,path='chassis-20261118/rail-carrier-20261120/definitions/pd-2452827.step',sha256='22ba88453a817a02388738873b90535c2d980830cda74000aec0b6bf28c7b693'),
 'drag-chain-spacer':dict(product_definition=2453126,path='chassis-20261118/rail-carrier-20261120/definitions/pd-2453126.step',sha256='8d1d2d0bb9c363a44438a10da3723817f1da4491c2a2b77d8bef6ef28230cbc9'),
}
DEFAULTS={
 'mgn7-rail-mount-pattern':dict(units='mm',length_mm=150,width_mm=7,depth_mm=4.8,first_hole_mm=5,pitch_mm=15,hole_count=10,
    through_radius_mm=1.2,counterbore_radius_mm=2.1,shoulder_y_mm=.1,entry_chamfer_mm=.2),
 'drag-chain-spacer':dict(units='mm',thickness_mm=8,span_mm=15,height_mm=12,wing_mm=2,front_bevel_mm=.4,back_bevel_mm=1,end_bevel_mm=2,
    hole_y_mm=[3.5,11.5],hole_z_mm=6,bore_radius_mm=1.7,entry_chamfer_mm=.4),
}


def _j(value):return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False)


def definitions():
    result=[]
    for family,p in DEFAULTS.items():
        properties={}
        for key,value in p.items():
            if key=='units':properties[key]=dict(const='mm')
            elif key=='hole_count':properties[key]=dict(type='integer',minimum=1,maximum=32)
            elif key=='hole_y_mm':properties[key]=dict(type='array',minItems=1,maxItems=32,items=dict(type='number',minimum=.01,maximum=10000))
            else:properties[key]=dict(type='number',minimum=-10000 if key=='shoulder_y_mm' else .01,maximum=10000)
        result.append(dict(family_id=family,category_id='rails' if family.startswith('mgn7') else 'mounts',
            parameter_schema=dict(type='object',additionalProperties=False,required=list(p),properties=properties),
            default_parameters=copy.deepcopy(p),generator=dict(entrypoint=__name__+'.build',version=VERSION),native_generation_supported=False))
    return result


def normalize(family,parameters):
    if family not in DEFAULTS or not isinstance(parameters,dict) or set(parameters)!=set(DEFAULTS[family]):raise ValueError('Exact supported family parameters required')
    p=copy.deepcopy(parameters)
    if p['units']!='mm':raise ValueError('Explicit mm units required')
    for key,value in p.items():
        if key=='units':continue
        values=value if key=='hole_y_mm' else [value]
        if key=='hole_y_mm' and (not isinstance(value,list) or not 1<=len(value)<=32):raise ValueError('Bounded hole position list required')
        for v in values:
            if isinstance(v,bool) or not isinstance(v,(int,float)):raise ValueError('Numeric dimension required')
            try:n=float(v)
            except OverflowError as exc:raise ValueError('Dimension out of range') from exc
            if not math.isfinite(n) or not (-10000<=n<=10000 if key=='shoulder_y_mm' else .01<=n<=10000):raise ValueError('Dimension out of finite supported range')
        p[key]=[float(v) for v in values] if key=='hole_y_mm' else float(value)
    if family=='mgn7-rail-mount-pattern':
        if not p['hole_count'].is_integer() or not 1<=p['hole_count']<=32:raise ValueError('Integer hole count 1..32 required')
        p['hole_count']=int(p['hole_count']);r=p['counterbore_radius_mm']+p['entry_chamfer_mm']
        if p['through_radius_mm']>=p['counterbore_radius_mm']:raise ValueError('Counterbore must exceed through radius')
        if r>=p['width_mm']/2 or p['first_hole_mm']<=r or p['first_hole_mm']+(p['hole_count']-1)*p['pitch_mm']+r>=p['length_mm']:raise ValueError('Hole pattern outside rail envelope')
        if p['pitch_mm']<=2*r:raise ValueError('Hole entries overlap')
        if not -p['depth_mm']/2+p['entry_chamfer_mm']<p['shoulder_y_mm']<p['depth_mm']/2-p['entry_chamfer_mm']:raise ValueError('Shoulder outside depth')
    else:
        t,s,h=p['thickness_mm'],p['span_mm'],p['height_mm'];r=p['bore_radius_mm']+p['entry_chamfer_mm']
        if p['wing_mm']>=t or p['front_bevel_mm']+p['back_bevel_mm']>=t or 2*max(p['end_bevel_mm'],p['front_bevel_mm']+p['wing_mm'],p['back_bevel_mm'])>=h:raise ValueError('Bevels consume spacer')
        if 2*p['entry_chamfer_mm']>=t or not r<p['hole_z_mm']<h-r:raise ValueError('Bore outside spacer height/thickness')
        ys=sorted(p['hole_y_mm'])
        if ys[0]<=r or ys[-1]>=s-r or any(b-a<=2*r for a,b in zip(ys,ys[1:])):raise ValueError('Hole entries overlap or leave source center span')
    return p


def build(family_id,parameters,*,emit_equations=True):
    p=normalize(family_id,parameters);identity=hashlib.sha256(_j(dict(family=family_id,parameters=p,version=VERSION,source=SOURCES[family_id])).encode()).hexdigest()
    prefix='source-feature-'+identity;rows=[];cuts=[];features=[]
    def primitive(suffix,kind,params):
        name=prefix+'-'+suffix;rows.append(dict(name=name,family='primitive',primitive_kind=kind,parameters_json=_j(params),provenance_id=VERSION));return name
    def csg(suffix,op,children,bounds):
        name=prefix+'-'+suffix;rows.append(dict(name=name,family='csg',csg_json=_j(dict(op=op,shapes=children)),parameters_json='{}',bounds_json=_j(bounds),provenance_id=VERSION));return name
    def plane(suffix,n,d,bounds):
        matrix=[0.0]*16
        for axis in range(3):matrix[axis*4+3]=matrix[12+axis]=n[axis]/2
        matrix[15]=d/10
        name=prefix+'-'+suffix
        rows.append(dict(name=name,family='quadric',quadric_matrix_json=_j(matrix),parameters_json='{}',bounds_json=_j(bounds),provenance_id=VERSION))
        return name
    def bore(suffix,axis,center,lo,hi,r0,r1=None):
        # center and axial limits in mm; one public-to-MathShapes conversion.
        index={'x':0,'y':1,'z':2}[axis];center=list(center);center[index]=(lo+hi)/2
        params=dict(height=(hi-lo)/10,axis=axis,center=[v/10 for v in center])
        params.update(dict(radius=r0/10) if r1 is None else dict(base_radius=r0/10,top_radius=r1/10))
        return primitive(suffix,'cylinder' if r1 is None else 'frustum',params)
    if family_id=='mgn7-rail-mount-pattern':
        w,d,L=p['width_mm'],p['depth_mm'],p['length_mm'];e=p['entry_chamfer_mm'];r=p['through_radius_mm'];R=p['counterbore_radius_mm'];a=p['shoulder_y_mm']
        bounds=[[-w/20,w/20],[-d/20,d/20],[0,L/10]]
        blank=primitive('envelope','box',dict(size=[w/10,d/10,L/10],center=[0,0,L/20]))
        for i in range(p['hole_count']):
            key='mount-'+str(i+1).zfill(2);z=p['first_hole_mm']+i*p['pitch_mm'];center=[0,0,z]
            cuts.extend([bore(key+'-through','y',center,-d/2+e,a,r),bore(key+'-counterbore','y',center,a,d/2-e,R),
                         bore(key+'-front-entry','y',center,-d/2,-d/2+e,r+e,r),bore(key+'-back-entry','y',center,d/2-e,d/2,R,R+e)])
            features.append(dict(id=key,kind='counterbored-through-hole',origin_mm=[0,-d/2,z],axis=[0,1,0],through_radius_mm=r,counterbore_radius_mm=R,shoulder_y_mm=a))
        coverage=dict(kind='partial-envelope-and-feature-pattern',omitted=['rail side grooves and end-profile detail'],source_equivalence=False)
    else:
        t,s,h,w=p['thickness_mm'],p['span_mm'],p['height_mm'],p['wing_mm']
        bounds=[[-w/10,t/10],[-w/10,(s+w)/10],[0,h/10]]
        center=primitive('center-outline','box',dict(size=[t/10,s/10,h/10],center=[t/20,s/20,h/20]))
        front=primitive('front-wing-box','box',dict(size=[(t+w)/10,w/10,h/10],center=[(t-w)/20,-w/20,h/20]))
        rear=primitive('rear-wing-box','box',dict(size=[(t+w)/10,w/10,h/10],center=[(t-w)/20,(s+w/2)/10,h/20]))
        front=csg('front-wing','intersection',[front,plane('front-left',[-1,1,0],0,bounds),plane('front-right',[1,-1,0],-t,bounds)],bounds)
        rear=csg('rear-wing','intersection',[rear,plane('rear-left',[-1,-1,0],s,bounds),plane('rear-right',[1,1,0],-t-s,bounds)],bounds)
        blank=csg('outline','union',[center,front,rear],bounds)
        a,b,e=p['front_bevel_mm'],p['back_bevel_mm'],p['end_bevel_mm']
        # Signed plane n dot [x,y,z] + d <= 0, in mm. End slope is e/wing.
        slope=e/w
        planes=[([-1,0,-1],a),([-1,0,1],a-h),([1,0,-1],b-t),([1,0,1],b-t-h),
                ([0,-slope,-1],0),([0,-slope,1],-h),([0,slope,-1],-slope*s),([0,slope,1],-h-slope*s)]
        clips=[]
        for i,(n,d) in enumerate(planes):
            clips.append(plane('bevel-'+str(i),n,d,bounds))
        blank=csg('beveled-outline','intersection',[blank]+clips,bounds)
        r=p['bore_radius_mm'];ch=p['entry_chamfer_mm']
        for i,y in enumerate(p['hole_y_mm']):
            key='mount-'+str(i+1).zfill(2);center=[0,y,p['hole_z_mm']]
            cuts.extend([bore(key+'-through','x',center,ch,t-ch,r),bore(key+'-front-entry','x',center,0,ch,r+ch,r),bore(key+'-back-entry','x',center,t-ch,t,r,r+ch)])
            features.append(dict(id=key,kind='chamfered-through-hole',origin_mm=center,axis=[1,0,0],radius_mm=r,entry_chamfer_mm=ch))
        coverage=dict(kind='source-derived-whole-solid-candidate',omitted=[],source_equivalence=False,qualification='Default must be compared to pinned source; edited parameters are new designs.')
    result=csg('solid','difference',[blank]+cuts,bounds)
    if not emit_equations:
        # Native workers need the same CSG nodes, not the Matrix emitter runtime.
        return dict(schema='polari.native-source-features.v1',parameters=p,features=features,
            math_bundle=dict(rows=dict(MathShapeDefinition=rows),shape_ref=result,shape_units='cm',mm_per_shape_unit=10))
    from ..threads.metric_basic import manager_from_rows
    from mathshapes.custom.shape_equations import shape_equation_rows
    emitted=shape_equation_rows(manager_from_rows({'MathShapeDefinition':rows}),result)
    if not emitted.get('ok'):raise ValueError('Existing equation emitter refused: '+str(emitted))
    bundle_rows=dict(MathShapeDefinition=rows,MatrixDefinition=emitted['matrixRows'],MatrixEquationDefinition=emitted['equationRows'])
    return dict(schema='polari.family-math-definition.v1',family_id=family_id,category_id='rails' if family_id.startswith('mgn7') else 'mounts',
        generator=dict(entrypoint=__name__+'.build',version=VERSION),parameters=p,units='mm',coverage=coverage,source_refs=[copy.deepcopy(SOURCES[family_id])],
        math_bundle=dict(rows=bundle_rows,shape_ref=result,field_ref=emitted['equationRefs']['field'],shape_units='cm',mm_per_shape_unit=10),features=features,
        qualification=dict(native_geometry_equivalence=False,physical_qualification=False,fit_certified=False,not_a_signed_distance_field=True),
        native_reference=dict(route=__name__+'.native_shape',status='local existing FreeCAD kernel adapter; separate source comparison required'))


def native_shape(definition,*,rail_profile_recipe=None):
    """Interpret the emitted bounded CSG with existing native kernel operations."""
    import FreeCAD as A
    import Part
    objects={};rows=definition['math_bundle']['rows']['MathShapeDefinition']
    bounds=json.loads(rows[-1]['bounds_json']);extent=max(abs(v)*10 for pair in bounds for v in pair)*8+100
    for row in rows:
        name=row['name'];kind=row['family']
        if kind=='primitive':
            p=json.loads(row['parameters_json']);primitive=row['primitive_kind']
            if primitive=='box':
                size=[v*10 for v in p['size']];center=[v*10 for v in p['center']]
                if rail_profile_recipe is not None and name.endswith('-envelope'):
                    from .analytic_profile import shape,normalize as normalize_profile
                    profile=normalize_profile(rail_profile_recipe)
                    if profile['source']['sha256']!=SOURCES['mgn7-rail-mount-pattern']['sha256'] or profile['extrusion']['length_mm']!=definition['parameters']['length_mm']:
                        raise ValueError('Rail profile source and length must match feature definition')
                    solid=shape(profile)
                    if abs(solid.BoundBox.XLength-size[0])>1e-6 or abs(solid.BoundBox.YLength-size[1])>1e-6:
                        raise ValueError('Profile cross-section must match the rail feature envelope')
                else:solid=Part.makeBox(*size,A.Vector(*[center[i]-size[i]/2 for i in range(3)]))
            else:
                axis={'x':A.Vector(1,0,0),'y':A.Vector(0,1,0),'z':A.Vector(0,0,1)}[p['axis']]
                center=A.Vector(*[v*10 for v in p['center']]);start=center-axis*(p['height']*5)
                if primitive=='cylinder':solid=Part.makeCylinder(p['radius']*10,p['height']*10,start,axis)
                elif primitive=='frustum':solid=Part.makeCone(p['base_radius']*10,p['top_radius']*10,p['height']*10,start,axis)
                else:raise ValueError('Unsupported native primitive')
        elif kind=='quadric':
            q=json.loads(row['quadric_matrix_json']);n=A.Vector(2*q[3],2*q[7],2*q[11]);d=q[15]*10
            point=n*(-d/n.dot(n));unit=n/n.Length
            # A bounded native box implements the half-space only over this
            # declared part domain; its generous extent encloses that domain.
            solid=Part.makeBox(extent,extent,extent,A.Vector(-extent/2,-extent/2,-extent))
            solid.Placement=A.Placement(point,A.Rotation(A.Vector(0,0,1),unit)).multiply(solid.Placement)
        else:
            c=json.loads(row['csg_json']);parts=[objects[x] for x in c['shapes']];solid=parts[0]
            for other in parts[1:]:
                solid={'difference':solid.cut,'intersection':solid.common,'union':solid.fuse}[c['op']](other)
        objects[name]=solid
    result=objects[definition['math_bundle']['shape_ref']].removeSplitter()
    if not result.isValid() or len(result.Solids)!=1:raise ValueError('Native result is not one valid solid')
    return result
