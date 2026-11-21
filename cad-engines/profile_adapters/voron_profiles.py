"""Bounded source-specific deck/rail definitions using existing native adapters.

These are local generation contracts, not registered worker or HTTP operations.
The fixed profiles are versioned numeric recipes; no source CAD is opened during
compilation or generation. Parameter limits are computational design limits,
not vendor-approved dimensions or manufacturing tolerances.
"""
import copy
import hashlib
import json
import math
from pathlib import Path

from . import analytic_profile as profile
from . import source_features

SCHEMA = 'polari.voron-profile-part.v1'
VERSION = 'voron-profile-parts-1'
DATA = Path(__file__).with_name('profile_recipes')
FAMILIES = {
    'voron-deck-panel': dict(file='deck.json', sha256='d4f707427125820033edc0f816bb500f4ade827297209c4752074756f45572b3',
        pd=2453242, category='plates-panels', defaults=dict(thickness_mm=3),
        limits=dict(thickness_mm=(0.5, 12)), frame='Source XZ outline at Y=0; thickness along +Y.'),
    'voron-mgn7-rail': dict(file='rail-profile.json', sha256='bdb5d136503095419fdb2b0684221e0a82b8ba2574cf611b0f0e2260421e55d1',
        pd=2452827, category='linear-guides', defaults=dict(length_mm=150, first_hole_mm=5, pitch_mm=15, hole_count=10),
        limits=dict(length_mm=(10, 500), first_hole_mm=(2.31, 500), pitch_mm=(4.61, 500), hole_count=(1, 32)),
        frame='Source XY section centered on X/Y; starts at Z=0 and extends along +Z. Hole axes +Y.'),
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def default_recipe(family):
    if family not in FAMILIES:
        raise ValueError('Unsupported Voron profile family')
    return dict(schema=SCHEMA, generator_version=VERSION, family=family, units='mm',
                parameters=copy.deepcopy(FAMILIES[family]['defaults']))


def definitions():
    result = []
    for family, spec in FAMILIES.items():
        result.append(dict(family_id=family, category_id=spec['category'], product_definition=spec['pd'],
            default_recipe=default_recipe(family), frame=spec['frame'],
            parameter_schema=dict(type='object', additionalProperties=False, required=list(spec['limits']),
                properties={k: dict(type='integer' if k=='hole_count' else 'number', minimum=v[0], maximum=v[1])
                            for k,v in spec['limits'].items()}),
            constraints=['Profile and hole cross-section are fixed.',
                         'Rail entry radius is 2.3 mm; centers must clear both ends and adjacent entries.',
                         'Limits describe supported design exploration, not fit or physical qualification.'],
            local_native_generation_supported=True, interactive_worker_registered=False,
            preview_requirement='Tessellate the full native solid; rail Matrix envelope is not an exact preview.'))
    return result


def normalize(recipe):
    if not isinstance(recipe, dict) or set(recipe)!= {'schema','generator_version','family','units','parameters'}:
        raise ValueError('Exact Voron profile recipe fields required')
    if recipe['schema']!=SCHEMA or recipe['generator_version']!=VERSION or recipe['units']!='mm':
        raise ValueError('Unsupported schema, generator version or units')
    family=recipe['family']
    if not isinstance(family,str) or family not in FAMILIES:
        raise ValueError('Unsupported Voron profile family')
    spec=FAMILIES[family]; parameters=recipe['parameters']
    if not isinstance(parameters,dict) or set(parameters)!=set(spec['limits']):
        raise ValueError('Exact bounded parameters required')
    p={}
    for key,(lo,hi) in spec['limits'].items():
        value=parameters[key]
        if isinstance(value,bool) or not isinstance(value,(int,float)):
            raise ValueError(key+' must be numeric')
        try: value=float(value)
        except OverflowError as exc: raise ValueError(key+' out of range') from exc
        if not math.isfinite(value) or not lo<=value<=hi:
            raise ValueError(key+' outside supported finite range')
        if key=='hole_count':
            if not value.is_integer(): raise ValueError('Integer hole count required')
            value=int(value)
        p[key]=value
    if family=='voron-mgn7-rail':
        source_features.normalize('mgn7-rail-mount-pattern', rail_parameters(p))
    return dict(schema=SCHEMA,generator_version=VERSION,family=family,units='mm',parameters=p)


def rail_parameters(parameters):
    p=copy.deepcopy(source_features.DEFAULTS['mgn7-rail-mount-pattern'])
    p.update(parameters)
    return p


def compile_recipe(recipe):
    recipe=normalize(recipe); family=recipe['family']; spec=FAMILIES[family]; p=recipe['parameters']
    raw=(DATA/spec['file']).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=spec['sha256']:
        raise ValueError('Pinned profile recipe hash mismatch')
    base=profile.normalize(json.loads(raw))
    length=p['thickness_mm'] if family=='voron-deck-panel' else p['length_mm']
    analytic=profile.with_length(base,length)
    features=[]; cuts=None
    if family=='voron-mgn7-rail':
        cuts=rail_parameters(p)
        for i in range(p['hole_count']):
            features.append(dict(id=f'mount-{i+1:02}', kind='counterbored-through-hole',
                origin_mm=[0,-2.4,p['first_hole_mm']+i*p['pitch_mm']],axis=[0,1,0],
                through_radius_mm=1.2,counterbore_radius_mm=2.1,entry_chamfer_mm=0.2,shoulder_y_mm=0.1))
    dependencies=dict(adapter=VERSION, profile=profile.VERSION,
        features=source_features.VERSION if cuts else None, pinned_profile_sha256=spec['sha256'])
    # Include effective fixed dimensions and the full analytic recipe, not only
    # the editor inputs. Changes to any generating dependency change identity.
    identity=dict(recipe=recipe,dependencies=dependencies,profile=analytic,cut_parameters=cuts)
    revision=digest(identity)
    baseline=recipe==normalize(default_recipe(family))
    return dict(schema='polari.voron-profile-definition.v1', recipe=recipe,
        geometry_revision=revision, definition_sha256=digest(identity), dependencies=dependencies,
        source=dict(product_definition=spec['pd'],sha256=base['source']['sha256']),
        category_id=spec['category'], frame=spec['frame'], analytic_profile=analytic,
        cut_parameters=cuts, features=features,
        functions=dict(profile=profile.analytic_functions(analytic),
            rail_stations='z_i = first_hole_mm + i * pitch_mm; i = 0 .. hole_count-1' if cuts else None,
            solid='Extrude fixed profile along its source axis, then subtract each bore/counterbore/entry chamfer.' if cuts else 'Extrude fixed profile along +Y by thickness_mm.'),
        qualification=dict(matches_baseline_parameters=baseline, source_equivalence=False,
            status='baseline-awaiting-revision-bound-comparison' if baseline else 'edited-design-unqualified',
            scope='nominal-solid-only', semantic_interfaces_checked=False, physical_qualification=False))


def native_shape(recipe):
    compiled=compile_recipe(recipe)
    if compiled['cut_parameters'] is None:
        return profile.shape(compiled['analytic_profile'])
    definition=source_features.build('mgn7-rail-mount-pattern', compiled['cut_parameters'],emit_equations=False)
    return source_features.native_shape(definition,rail_profile_recipe=compiled['analytic_profile'])


def build(doc,recipe):
    """A native snapshot; regenerate from recipe for edits, no proxy on reopen."""
    compiled=compile_recipe(recipe)
    shape=native_shape(recipe)
    result=doc.addObject('Part::Feature','VoronProfilePart')
    result.Label=compiled['recipe']['family']; result.Shape=shape
    for key,value in [('RecipeJSON',canonical(compiled['recipe'])),
                      ('GeometryRevision',compiled['geometry_revision']),
                      ('DefinitionSHA256',compiled['definition_sha256']),
                      ('SourceSHA256',compiled['source']['sha256']),
                      ('FeaturesJSON',canonical(compiled['features']))]:
        result.addProperty('App::PropertyString',key,'Polari');setattr(result,key,value);result.setEditorMode(key,1)
    doc.recompute()
    return result


def compare_source(recipe, source_path):
    """Explicit validation step: source read allowed here, never in generation.

    Always generate the candidate internally so supplied geometry cannot be
    mislabeled with another recipe's revision. Source hash checked before load.
    """
    import Part
    compiled=compile_recipe(recipe); path=Path(source_path)
    if hashlib.sha256(path.read_bytes()).hexdigest()!=compiled['source']['sha256']:
        raise ValueError('Pinned source hash mismatch')
    report=profile.compare(Part.read(str(path)),native_shape(recipe))
    report.update(geometry_revision=compiled['geometry_revision'], definition_sha256=compiled['definition_sha256'],
        source_sha256=compiled['source']['sha256'], generator_dependencies=compiled['dependencies'])
    return report
