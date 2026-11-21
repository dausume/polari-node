"""Run with framework on PYTHONPATH; source test needs POLARI_RAIL_SOURCE."""
import base64,copy,hashlib,json,os,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import falcon
from falcon import testing
import cad_service as worker
from mech.custom.parametric_parts import family_schemas,compile_recipe,revision
from mech.custom.cad_generation import generation_plan
from mech.parametric_api import ParametricPartsAPI
from mech.custom.families.analytic_profile import compare


class RailTests(unittest.TestCase):
    def setUp(self):
        self.recipe=next(f['default'] for f in family_schemas() if f['id']=='voron-mgn7-rail')
        self.worker=testing.TestClient(worker.app)
        app=falcon.App();ParametricPartsAPI(polServer=SimpleNamespace(falconServer=app))
        self.backend=testing.TestClient(app)

    def remote(self,path,payload,**kwargs):return self.worker.simulate_post(path,json=payload).json

    def test_shared_adapters_and_rows(self):
        from mech.custom.families import analytic_profile,source_features,voron_profiles
        from profile_adapters import analytic_profile as a,source_features as s,voron_profiles as v
        for original,packaged in [(analytic_profile,a),(source_features,s),(voron_profiles,v)]:
            self.assertEqual(Path(original.__file__).read_bytes(),Path(packaged.__file__).read_bytes())
        parameters=source_features.DEFAULTS['mgn7-rail-mount-pattern']
        full=source_features.build('mgn7-rail-mount-pattern',parameters)
        native=source_features.build('mgn7-rail-mount-pattern',parameters,emit_equations=False)
        self.assertEqual(full['math_bundle']['rows']['MathShapeDefinition'],native['math_bundle']['rows']['MathShapeDefinition'])
        self.assertNotIn('MatrixEquationDefinition',native['math_bundle']['rows'])

    def test_pattern_validation_identity_and_limits(self):
        baseline=generation_plan(self.recipe);self.assertEqual(worker._validate_generation(baseline),baseline)
        for changes in [dict(hole_count=0),dict(hole_count=33),dict(hole_count=2.5),dict(hole_count=True),dict(length_mm=142),dict(first_hole_mm=2.3),dict(pitch_mm=4.6),dict(length_mm=float('nan')),dict(length_mm=501)]:
            r=copy.deepcopy(self.recipe);r['parameters'].update(changes)
            with self.subTest(changes=changes),self.assertRaises(ValueError):generation_plan(r)
        for key in ['length_mm','first_hole_mm','pitch_mm']:
            r=copy.deepcopy(self.recipe);r['parameters'][key]+=1
            if key=='pitch_mm':r['parameters']['length_mm']=180
            plan=generation_plan(r)
            self.assertNotEqual(plan['geometry_revision'],baseline['geometry_revision'])
            self.assertEqual([x['id'] for x in plan['interfaces']],[x['id'] for x in baseline['interfaces']])
        changed=copy.deepcopy(baseline);changed['rail_definition']['analytic_profile']['extrusion']['length_mm']=200
        self.assertEqual(self.worker.simulate_post('/cad/generate',json=changed).status_code,400)
        changed=copy.deepcopy(baseline);changed['rail_definition']['cut_parameters']['first_hole_mm']=6
        self.assertEqual(self.worker.simulate_post('/cad/preview',json=changed).status_code,400)
        changed=copy.deepcopy(baseline);changed['interfaces'][0]['id']='invented'
        self.assertEqual(self.worker.simulate_post('/cad/generate',json=changed).status_code,400)
        self.recipe['parameters'].update(length_mm=500,hole_count=32)
        self.assertLess(len(json.dumps(generation_plan(self.recipe)).encode()),65536)

    @unittest.skipUnless(worker._FREECAD,'FreeCAD required')
    def test_native_pattern_boundaries(self):
        for length,count in [(10,1),(500,32)]:
            r=copy.deepcopy(self.recipe);r['parameters'].update(length_mm=length,hole_count=count)
            plan=generation_plan(r)
            result=self.worker.simulate_post('/cad/generate',json=plan)
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(result.json['verification']['status'],'roundtrip-passed')
            mesh=self.worker.simulate_post('/cad/preview',json=plan)
            self.assertEqual(mesh.status_code,200,mesh.text)
            self.assertTrue(mesh.json['mesh']['triangles'])

    @unittest.skipUnless(worker._FREECAD,'FreeCAD required')
    @unittest.skipUnless(os.environ.get('POLARI_RAIL_SOURCE'),'Pinned rail STEP required')
    def test_native_workflow_source_edits_restore_and_negative_control(self):
        import Part
        source=Path(os.environ['POLARI_RAIL_SOURCE']);reference=Part.read(str(source))
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),compile_recipe(self.recipe)['rail_definition']['source']['sha256'])
        revisions=[]
        for changes in [{},dict(length_mm=180,first_hole_mm=7,pitch_mm=16),dict(first_hole_mm=6),{}]:
            r=copy.deepcopy(self.recipe);r['parameters'].update(changes)
            with patch.object(Part,'read',side_effect=AssertionError('Source must not be read during generation')),patch('mathshapes.cad_remote.remote_post',side_effect=self.remote):
                preview=self.backend.simulate_post('/api/mech/parametric/preview',json=dict(recipe=r))
                self.assertEqual(preview.status_code,200,preview.text);p=preview.json
                self.assertEqual(p['preview_kind'],'native-tessellation');self.assertTrue(p['mesh']['triangles'])
                self.assertAlmostEqual(max(x[2] for x in p['mesh']['points']),r['parameters']['length_mm']/10,places=8)
                response=self.backend.simulate_post('/api/mech/parametric/generate',json=dict(recipe=r))
                self.assertEqual(response.status_code,200,response.text)
            result=response.json;self.assertEqual(result['geometry_revision'],p['revision']);revisions.append(p['revision'])
            raw=base64.b64decode(result['contentBase64']);self.assertEqual(hashlib.sha256(raw).hexdigest(),result['sha256'])
            with tempfile.TemporaryDirectory() as tmp:
                path=Path(tmp)/'rail.FCStd';path.write_bytes(raw);doc=worker.FreeCAD.openDocument(str(path))
                try:
                    obj=next(o for o in doc.Objects if hasattr(o,'GeometryRevision'))
                    report=compare(reference,obj.Shape)
                    self.assertEqual(report['equivalent'],not changes,report)
                    if changes==dict(first_hole_mm=6):
                        self.assertLess(report['volume_delta_mm3'],1e-6)
                        self.assertGreater(report['reference_minus_candidate_mm3'],1)
                    self.assertEqual(json.loads(obj.InterfacesJSON),p['interfaces'])
                finally:worker.FreeCAD.closeDocument(doc.Name)
        self.assertEqual(revisions[0],revisions[-1]);self.assertEqual(len(set(revisions)),3)

if __name__=='__main__':unittest.main()
