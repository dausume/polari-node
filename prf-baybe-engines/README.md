# prf-baybe-engines

Polari's BayBE engine image and the `baybe-engines` WORKER behind one JSON API (:9890). It is how the
`experiment_optimization` module's `exo-recommend` (the next batch of experiments for a campaign) runs on whatever
device the topology assigns while the core keeps the rows. A separate process: nothing here is linked into Polari
(GPL-3.0-or-later); licences in `LICENSES.md`.

    docker build -t prf-baybe-engines:bookworm .     # ARG PIN_TORCH / PIN_BAYBE pin the wheels
    docker run --rm -p 9890:9890 prf-baybe-engines:bookworm
    curl -s localhost:9890/capability
    # from polari-rf-node: docker compose -p baybe-engines -f docker-compose.baybe-engines.yml up -d --build

The framework resolves BayBE through `polari-framework/modules/experiment_optimization/custom/baybe_engine.py`:
`BAYESOPT_ENGINES_URL` knob (always, or refusal) -> `import baybe` in the framework process (never on the Alpine node
image: no musl torch wheel) -> the isle binding `baybe`, then the topology's provider `experiment_optimization.engines`
(`pol allocate experiment_optimization.engines <instance>`) -> an honest refusal.

API: `GET /capability`, `GET /system-info`, `POST /recommend` with one problem. `baybe_solve.py` is a copy of the
framework's `modules/experiment_optimization/custom/baybe_solve.py` (the source); both speak `CONTRACT` 1 and must
match. One fixed call, no arbitrary code, stateless; sizes capped by `WORKER_MAX_CANDIDATES`, `WORKER_MAX_MEASUREMENTS`
and `WORKER_MAX_BATCH`.

Not yet done: the image has not been built or run on the isle from this source; the service was exercised in a
host Python with the same pinned versions.

## Keep-alive

The isle agent drops a proxied request that sends no byte for 60 s. A `/recommend` that is not over after
`WORKER_KEEPALIVE_S` (default 20; 0 = never) answers 200 as a stream: one space per interval, then the same JSON. A
refusal met after the stream began is said in the body (`ok` false, `error`, `status`). Test: `python3 test_keepalive.py`.
