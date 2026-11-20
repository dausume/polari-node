"""Run with python generation_selftest.py; native checks require FreeCAD imports."""
import base64
import copy
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from falcon import testing
import cad_service as worker

FIXTURES=json.loads(Path(__file__).with_name('generation_fixtures.json').read_text())


class GenerationTests(unittest.TestCase):
    def setUp(self):self.client=testing.TestClient(worker.app)

    def test_capability_and_missing_native(self):
        with patch.object(worker,'_FREECAD',False):
            cap=self.client.simulate_get('/capability').json
            self.assertFalse(cap['nativeGeneration']['available'])
            r=self.client.simulate_post('/cad/generate',json=FIXTURES[0]['plan'])
            self.assertEqual(r.status_code,503)

    def test_invalid_plans_refused(self):
        original=FIXTURES[0]['plan'];cases=[]
        for change in [dict(units='mm'),dict(schema='other'),dict(root='absent'),dict(geometry_revision='0'*64),dict(path='/tmp/injected')]:
            p=copy.deepcopy(original);p.update(change);cases.append(p)
        for value in [float('nan'),False,-1,1001]:
            p=copy.deepcopy(original);p['nodes'][0]['parameters']['radius']=value;cases.append(p)
        p=copy.deepcopy(original);p['nodes'][0]['kind']='python';cases.append(p)
        p=copy.deepcopy(original);p['nodes'][1]['id']=p['nodes'][0]['id'];cases.append(p)
        p=copy.deepcopy(original);p['nodes'][-1]['children']*=2;cases.append(p)
        p=copy.deepcopy(original);p['nodes'][-1]['op']='exec';cases.append(p)
        p=copy.deepcopy(original);p['nodes']*=20;cases.append(p)
        p=copy.deepcopy(original);p['nodes'][0]['parameters']['axis']='x';cases.append(p)
        for p in cases:
            with self.subTest(plan=p):
                r=self.client.simulate_post('/cad/generate',body=json.dumps(p),headers={'Content-Type':'application/json'})
                self.assertEqual(r.status_code,400)
        r=self.client.simulate_post('/cad/generate',body='x'*65537)
        self.assertEqual(r.status_code,400)

    @unittest.skipUnless(worker._FREECAD,'Native FreeCAD unavailable')
    def test_native_generation_four_families(self):
        documents=set(worker.FreeCAD.listDocuments())
        for fixture in FIXTURES:
            plan=fixture['plan']
            with self.subTest(family=plan['recipe']['family']):
                r=self.client.simulate_post('/cad/generate',json=plan)
                self.assertEqual(r.status_code,200,r.text)
                result=r.json;self.assertTrue(result['ok']);self.assertEqual(result['verification']['status'],'roundtrip-passed')
                self.assertFalse(result['verification']['source_equivalence_checked'])
                raw=base64.b64decode(result['contentBase64'],validate=True)
                self.assertEqual(hashlib.sha256(raw).hexdigest(),result['sha256'])
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:self.assertIn('Document.xml',archive.namelist())
                with tempfile.TemporaryDirectory() as temp:
                    path=Path(temp)/'download.FCStd';path.write_bytes(raw)
                    doc=worker.FreeCAD.openDocument(str(path));doc.recompute()
                    try:
                        solids=[o for o in doc.Objects if hasattr(o,'GeometryRevision')]
                        self.assertEqual(len(solids),1);obj=solids[0]
                        self.assertAlmostEqual(obj.Shape.Volume,fixture['volume_mm3'],places=6)
                        self.assertEqual(obj.GeometryRevision,plan['geometry_revision'])
                        self.assertEqual(json.loads(obj.GenerationPlan),plan)
                    finally:worker.FreeCAD.closeDocument(doc.Name)
                self.assertEqual(set(worker.FreeCAD.listDocuments()),documents)

    @unittest.skipUnless(worker._FREECAD,'Native FreeCAD unavailable')
    def test_empty_result_refused(self):
        p=copy.deepcopy(FIXTURES[0]['plan'])
        p['nodes'][1]['parameters']=copy.deepcopy(p['nodes'][0]['parameters'])
        r=self.client.simulate_post('/cad/generate',json=p)
        self.assertEqual(r.status_code,400);self.assertFalse(r.json['ok'])


if __name__=='__main__':unittest.main()
