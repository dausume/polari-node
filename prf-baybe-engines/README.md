# prf-baybe-engines

Polari's BayBE engine image and the `baybe-engines` WORKER behind one JSON API (:9890). It is how the
`experiment_optimization` module's `exo-recommend` (the next batch of experiments for a campaign) runs on whatever
device the topology assigns while the core keeps the rows. A separate process: nothing here is linked into Polari
(GPL-3.0-or-later); licences in `LICENSES.md`.

    docker build -t prf-baybe-engines:bookworm .     # ARG TORCH_VERSION / BAYBE_VERSION pin the wheels
    docker run --rm -p 9890:9890 prf-baybe-engines:bookworm
    curl -s localhost:9890/capability
    # from polari-rf-node: docker compose -p baybe-engines -f docker-compose.baybe-engines.yml up -d --build

The framework resolves BayBE through `polari-framework/modules/experiment_optimization/custom/baybe_engine.py`:
`BAYBE_ENGINES_URL` knob (always, or refusal) -> `import baybe` in the framework process (never on the Alpine node
image: no musl torch wheel) -> the isle binding `baybe`, then the topology's provider `experiment_optimization.engines`
(`pol allocate experiment_optimization.engines <instance>`) -> an honest refusal.

API: `GET /capability`, `GET /system-info`, `POST /recommend` with one problem. `baybe_solve.py` is a copy of the
framework's `modules/experiment_optimization/custom/baybe_solve.py` (the source); both speak `CONTRACT` 1 and must
match. One fixed call, no arbitrary code, stateless; sizes capped by `BAYBE_MAX_CANDIDATES`, `BAYBE_MAX_MEASUREMENTS`
and `BAYBE_MAX_BATCH`.

Not yet done: the image has not been built or run on the isle from this source; the service was exercised in a
host Python with the same pinned versions.
