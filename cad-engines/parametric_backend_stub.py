"""Test-only stand-in for the retired /api/mech/parametric door (framework 7264c69a, 2026-12-10: doors became
the mech-parametric-* read solutions). It calls the same framework functions the reads use - preview and
generate - so deck_selftest and rail_selftest still check the backend's side of the worker round trip.
Never served; production reaches these through the engine's generated APIs."""
import json

import falcon
from falcon import testing


def _body(request, keys_ok):
    raw = request.bounded_stream.read(65537)
    if len(raw) > 65536:
        raise ValueError('Recipe payload exceeds 64 KiB')
    body = json.loads(raw)
    if not isinstance(body, dict) or not keys_ok(set(body)):
        raise ValueError('unexpected payload keys')
    return body


class _Parametric:
    def on_post_preview(self, request, response):
        from mech.custom.parametric_parts import preview
        try:
            body = _body(request, lambda k: k <= {'recipe', 'resolution'} and 'recipe' in k)
            response.media = preview(body['recipe'], body.get('resolution', 24))
        except (ValueError, TypeError, KeyError) as exc:
            response.status, response.media = '400 Bad Request', dict(ok=False, error=str(exc))

    def on_post_generate(self, request, response):
        from mech.custom.cad_generation import generate
        try:
            body = _body(request, lambda k: k == {'recipe'})
            response.media = generate(body['recipe'])
            if not response.media.get('ok'):
                response.status = ('502 Bad Gateway' if response.media.get('status') == 'invalid-worker-output'
                                   else '503 Service Unavailable')
        except (ValueError, TypeError, KeyError) as exc:
            response.status, response.media = '400 Bad Request', dict(ok=False, error=str(exc))


def backend_client():
    app, r = falcon.App(), _Parametric()
    app.add_route('/api/mech/parametric/preview', r, suffix='preview')
    app.add_route('/api/mech/parametric/generate', r, suffix='generate')
    return testing.TestClient(app)
