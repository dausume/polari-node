"""Keep-alive of /recommend: a solve longer than WORKER_KEEPALIVE_S answers as spaces then the JSON; a short one as before.
Run: WORKER_KEEPALIVE_S=0.05 python3 test_keepalive.py   (BayBE itself is not needed: solve is replaced)"""
import json
import os
import sys
import time

os.environ.setdefault('WORKER_KEEPALIVE_S', '0.05')
import baybe_engines_service as S  # noqa: E402
from falcon import testing  # noqa: E402

res = []


def check(label, cond, detail=''):
    res.append(bool(cond))
    print(('PASS' if cond else 'FAIL') + ': ' + label + ('' if cond else '  [%s]' % (detail,)))


P = {'parameters': [{'name': 'x'}], 'targets': [{'name': 'y'}], 'objective': 'single', 'candidates': [{}], 'measurements': [],
     'batch_size': 1}
c = testing.TestClient(S.app)

S.solve = lambda p: {'ok': True, 'recommendations': [1]}
r = c.simulate_post('/recommend', json=P)
check('a short solve answers plain JSON, no leading space', r.status_code == 200 and r.text.startswith('{')
      and r.json['recommendations'] == [1], r.text[:80])


def slow(p):
    time.sleep(0.3)
    return {'ok': True, 'recommendations': [2]}


S.solve = slow
r = c.simulate_post('/recommend', json=P)
check('a long solve answers 200 as spaces, then the same JSON (it still parses)',
      r.status_code == 200 and r.text.startswith(' ') and json.loads(r.text)['recommendations'] == [2]
      and 'cost' in json.loads(r.text), r.text[:80])


def bad(p):
    time.sleep(0.3)
    raise ValueError('nope')


S.solve = bad
r = c.simulate_post('/recommend', json=P)
m = json.loads(r.text)
check('a failure met after the stream began is said in the body: ok false, error, status 422',
      r.status_code == 200 and m['ok'] is False and m['status'] == 422 and 'nope' in m['error'], r.text[:120])
S.solve = lambda p: (_ for _ in ()).throw(ValueError('fast'))
r = c.simulate_post('/recommend', json=P)
check('a fast failure keeps its HTTP status', r.status_code == 422 and r.json['ok'] is False)
check('no knob of this worker starts with BAYBE_', not [k for k in open(S.__file__).read().split("'") if k.startswith('BAYBE_')])
print('%d/%d checks passed' % (sum(res), len(res)))
sys.exit(0 if all(res) else 1)
