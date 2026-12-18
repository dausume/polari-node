"""
@module experiment_optimization.custom.baybe_solve

The BayBE call itself, on plain JSON (arc exo, engine seam 2026-12-18). No Polari import: the SAME file is carried by
the worker (polari-rf-node/prf-baybe-engines/baybe_solve.py), so a campaign recommends the same way in this process
and on the isle. This copy is the source; the worker's copy must match it (CONTRACT says which shape both speak).

problem = {
  'contract': 1,
  'parameters': [{'name', 'kind': 'continuous', 'bounds': [lo, hi]} | {'name', 'kind': 'discrete', 'values': [...]}
                 | {'name', 'kind': 'categorical', 'values': [...]}],
  'candidates': None | [{name: value}],     # given: the search space is exactly these rows (feasible designs)
  'objective': 'single' | 'desirability',
  'targets': [{'name', 'mode': 'MAX' | 'MIN' | 'MATCH', 'low', 'high', 'weight'}],
  'measurements': [{name: value}],          # parameter and target values of one evidence class
  'batch_size': n, 'random_seed': None | int}
-> {'ok': True, 'recommendations': [{name: value}], 'engine_version': '...'}
"""
CONTRACT = 1


def _target(t, obj):
    from baybe.targets import NumericalTarget
    n, m, lo, hi = t['name'], t['mode'], t.get('low'), t.get('high')
    if m == 'MATCH':
        return NumericalTarget.match_triangular(n, cutoffs=(lo, hi))
    if obj == 'desirability':
        return NumericalTarget.normalized_ramp(n, cutoffs=(lo, hi), descending=(m == 'MIN'))
    return NumericalTarget(n, minimize=(m == 'MIN'))


def solve(problem):
    if int(problem.get('contract', 0)) != CONTRACT:
        return dict(ok=False, error='contract %r is not %d' % (problem.get('contract'), CONTRACT))
    import baybe
    import pandas as pd
    from baybe import Campaign
    from baybe.objectives import DesirabilityObjective, SingleTargetObjective
    from baybe.parameters import CategoricalParameter, NumericalContinuousParameter, NumericalDiscreteParameter
    from baybe.searchspace import SearchSpace
    ps = []
    for p in problem['parameters']:
        k, n = p['kind'], p['name']
        if k == 'continuous':
            ps.append(NumericalContinuousParameter(n, bounds=(float(p['bounds'][0]), float(p['bounds'][1]))))
        elif k == 'discrete':
            ps.append(NumericalDiscreteParameter(n, values=tuple(float(v) for v in p['values'])))
        else:
            ps.append(CategoricalParameter(n, values=tuple(str(v) for v in p['values'])))
    obj = problem['objective']
    ts = [_target(t, obj) for t in problem['targets']]
    objective = SingleTargetObjective(ts[0]) if obj == 'single' else \
        DesirabilityObjective(ts, weights=[float(t.get('weight') or 1.0) for t in problem['targets']])
    if problem.get('random_seed') not in (None, ''):
        from baybe.utils.random import set_random_seed
        set_random_seed(int(problem['random_seed']))
    cands = problem.get('candidates')
    if cands is not None:
        df_space = pd.DataFrame([{p.name: (str(d[p.name]) if isinstance(p, CategoricalParameter) else float(d[p.name]))
                                  for p in ps} for d in cands]).drop_duplicates()
        space = SearchSpace.from_dataframe(df_space, parameters=ps)
    else:
        space = SearchSpace.from_product(ps)
    camp = Campaign(searchspace=space, objective=objective)
    if problem.get('measurements'):
        camp.add_measurements(pd.DataFrame(problem['measurements']))
    df = camp.recommend(batch_size=int(problem.get('batch_size') or 1))
    recs = [{k: (v.item() if hasattr(v, 'item') else v) for k, v in row.items()} for row in df.to_dict('records')]
    return dict(ok=True, recommendations=recs, engine_version=str(getattr(baybe, '__version__', '')))
