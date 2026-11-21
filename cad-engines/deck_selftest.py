"""Integration acceptance: run with framework/modules and CAD worker on sys.path."""
import base64,copy,hashlib,json,os,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import falcon
from falcon import testing
import cad_service as worker
from mech.custom.parametric_parts import family_schemas,compile_recipe,revision
from mech.custom.cad_generation import generation_plan,native_preview
from mech.parametric_api import ParametricPartsAPI
from mech.custom.families.analytic_profile import compare


class DeckTests(unittest.TestCase):
    def setUp(self):
        self.recipe=next(f['default'] for f in family_schemas() if f['id']=='voron-deck-panel')
        self.worker=testing.TestClient(worker.app)
        app=falcon.App();ParametricPartsAPI(polServer=SimpleNamespace(falconServer=app))
        self.backend=testing.TestClient(app)

    def remote(self,path,payload,**kwargs):
        return self.worker.simulate_post(path,json=payload).json

    def test_worker_validation(self):
        plan=generation_plan(self.recipe)
        self.assertEqual(worker._validate_generation(plan),plan)
        changes=[dict(units='cm'),dict(geometry_revision='0'*64),dict(generator='other'),dict(path='/tmp/source')]
        for change in changes:
            bad=copy.deepcopy(plan);bad.update(change)
            self.assertEqual(self.worker.simulate_post('/cad/generate',json=bad).status_code,400)
        for value in [True,'3',0,13,None]:
            r=copy.deepcopy(self.recipe);r['parameters']['thickness_mm']=value
            self.assertEqual(self.backend.simulate_post('/api/mech/parametric/preview',json=dict(recipe=r)).status_code,400)
        bad=copy.deepcopy(plan);bad['analytic_profile']['loops'][0]['curves'][0]['start_mm'][0]+=1
        self.assertEqual(self.worker.simulate_post('/cad/preview',json=bad).status_code,400)
        with patch.object(worker,'_FREECAD',False),patch('mathshapes.cad_remote.remote_post',side_effect=self.remote):
            r=self.backend.simulate_post('/api/mech/parametric/preview',json=dict(recipe=self.recipe))
            self.assertFalse(r.json['ok']);self.assertIn('unavailable',r.json['error'])

    def test_preview_rejects_wrong_revision_mesh_and_plan(self):
        plan=generation_plan(self.recipe)
        reply=dict(ok=True,geometry_revision=plan['geometry_revision'],plan_sha256=hashlib.sha256(worker._canonical(plan).encode()).hexdigest(),shape_units='cm',mesh=dict(points=[[0,0,0],[1,0,0],[0,1,0]],triangles=[[0,1,2]]))
        for change in [dict(geometry_revision='0'*64),dict(plan_sha256='0'*64),dict(shape_units='mm'),dict(mesh=dict(points=[[0,0,0]]*3,triangles=[[0,1,4]]))]:
            bad=copy.deepcopy(reply);bad.update(change)
            with patch('mathshapes.cad_remote.remote_post',return_value=bad),self.assertRaises(ValueError):native_preview(self.recipe)

    @unittest.skipUnless(worker._FREECAD,'FreeCAD required')
    @unittest.skipUnless(os.environ.get('POLARI_DECK_SOURCE'),'Pinned deck source not configured')
    def test_backend_worker_preview_download_and_source(self):
        import Part
        source=Path(os.environ['POLARI_DECK_SOURCE'])
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(),compile_recipe(self.recipe)['analytic_profile']['source']['sha256'])
        reference=Part.read(str(source));revisions=[];hashes=[]
        for thickness in [3,6,3]:
            self.recipe['parameters']['thickness_mm']=thickness
            # Neither the backend nor worker can open source CAD to regenerate.
            with patch.object(Part,'read',side_effect=AssertionError('Source read during generation')),patch('mathshapes.cad_remote.remote_post',side_effect=self.remote):
                preview=self.backend.simulate_post('/api/mech/parametric/preview',json=dict(recipe=self.recipe))
                self.assertEqual(preview.status_code,200,preview.text)
                p=preview.json;self.assertEqual(p['preview_kind'],'native-tessellation')
                self.assertTrue(p['mesh']['triangles']);self.assertEqual(p['shape_units'],'cm')
                self.assertAlmostEqual(max(v[1] for v in p['mesh']['points']),thickness/10,places=8)
                response=self.backend.simulate_post('/api/mech/parametric/generate',json=dict(recipe=self.recipe))
                self.assertEqual(response.status_code,200,response.text)
            result=response.json;self.assertEqual(result['geometry_revision'],p['revision'])
            self.assertEqual(result['geometry_revision'],revision(self.recipe));revisions.append(p['revision']);hashes.append(result['sha256'])
            with tempfile.TemporaryDirectory() as tmp:
                path=Path(tmp)/'download.FCStd';path.write_bytes(base64.b64decode(result['contentBase64']))
                doc=worker.FreeCAD.openDocument(str(path))
                try:
                    obj=next(o for o in doc.Objects if hasattr(o,'GeometryRevision'))
                    self.assertEqual(obj.GeometryRevision,p['revision'])
                    self.assertEqual(compare(reference,obj.Shape)['equivalent'],thickness==3)
                    self.assertAlmostEqual(obj.Shape.Volume,reference.Volume*thickness/3,places=6)
                finally:worker.FreeCAD.closeDocument(doc.Name)
        self.assertEqual(revisions[0],revisions[2]);self.assertNotEqual(revisions[0],revisions[1]);self.assertNotEqual(hashes[0],hashes[1])

if __name__=='__main__':unittest.main()
