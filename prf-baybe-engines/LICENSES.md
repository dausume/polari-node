# baybe-engines - licence audit (2026-12-18)

A separate process behind a JSON API; nothing here is linked into Polari (GPL-3.0-or-later). Every component is a tool
the framework calls over HTTP. Licences below are as each project states them; the transitive set that pip resolves at
build time has not been audited line by line (owed: `pip-licenses` in the built image).

| Component | Version / pin | Licence | Verdict |
|---|---|---|---|
| BayBE | `baybe==0.15.2` (ARG BAYBE_VERSION) | Apache-2.0 | tool - fine |
| PyTorch (CPU wheel) | `torch==2.14.0+cpu` from https://download.pytorch.org/whl/cpu (ARG TORCH_VERSION) | BSD-3-Clause | tool - fine |
| BoTorch, GPyTorch, linear_operator (pulled by BayBE) | pip, resolved at build | MIT | fine |
| pandas, numpy, scipy, scikit-learn (pulled by BayBE) | pip, resolved at build | BSD-3-Clause | fine |
| falcon, gunicorn, psutil (the worker's HTTP + system-info) | pip, latest at build | Apache-2.0 / MIT / BSD-3 | fine |
| python:3.12-slim-bookworm base | Docker official image | PSF-2.0 (Python) + Debian | base image |

What the worker does NOT do: run arbitrary code (one fixed recommend call), touch the network, hold state.
