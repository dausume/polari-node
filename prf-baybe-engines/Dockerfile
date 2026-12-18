# baybe-engines - the BayBE engine WORKER for experiment_optimization (Dustin 2026-12-18): BayBE on a pinned CPU
# PyTorch behind one JSON API. glibc base on purpose: PyTorch publishes no musl wheel, so the Alpine framework image
# cannot carry BayBE; the worker IS the way campaigns get recommendations on the node stack. Licences: LICENSES.md.
#
#   docker build -t prf-baybe-engines:bookworm .
#   docker run --rm -p 9890:9890 prf-baybe-engines:bookworm
FROM python:3.12-slim-bookworm
# No build ARG or knob of this image may start with BAYBE_: BayBE refuses to import when it finds a BAYBE_* environment
# variable it does not know (its settings whitelist), and a build ARG is an environment variable inside RUN.
ARG PIN_TORCH=2.14.0
ARG PIN_BAYBE=0.15.2
# the CPU torch wheel first, so BayBE's torch requirement is already met and pip does not pull the CUDA build
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu "torch==${PIN_TORCH}" \
    && pip install --no-cache-dir "baybe==${PIN_BAYBE}" falcon gunicorn psutil \
    && python -c "import torch, baybe; print('torch', torch.__version__, 'baybe', baybe.__version__)"
COPY baybe_solve.py baybe_engines_service.py /srv/
RUN useradd -m -u 1000 worker
USER worker
WORKDIR /srv
EXPOSE 9890
CMD ["gunicorn", "-b", "0.0.0.0:9890", "-w", "1", "-t", "900", "--chdir", "/srv", "baybe_engines_service:app"]
