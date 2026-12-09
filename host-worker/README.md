# host-worker

The job service of a device's own FreeCAD and Blender (isle-wide deploy plan, slice iwd-7c).

A device keeps its normal desktop install; the person or agent at that device goes on using it. This worker
lets the isle use the same install for jobs: each job is a separate process of the program, started with no
window, one at a time, in one folder, at the lowest priority and under a memory cap.

It answers the calls of the `cad-engines` worker container (`/capability`, `/system-info`, `/cad/import`,
`/cad/export`) so the backend's `mathshapes/cad_remote` reaches either one through the same binding row, and
adds `/render/still` for Blender. It takes data, never a script. Standard library only: it runs under the
device's own `python3`, nothing to install.

    python3 host_worker.py        # listens on 127.0.0.1:9610
    python3 selftest.py           # made-up programs, a temporary folder, nothing else written
    python3 real_check.py         # the same jobs through the programs really installed here

| knob | default | what |
| --- | --- | --- |
| `POLARI_FREECAD`, `POLARI_BLENDER` | the PATH | the program to start (the device's installed-tool row) |
| `POLARI_HOST_JOBS_DIR` | `~/polari-jobs` | the one folder the worker writes in |
| `POLARI_HOST_JOB_MEM_MIB` | 2048 | memory cap of a job |
| `POLARI_HOST_JOB_SECONDS` | 900 | time limit of a job |
| `POLARI_HOST_JOB_NICE` | 19 | priority of a job |
| `POLARI_HOST_JOB_THREADS` | 2 | threads, where the program takes a count |
| `POLARI_HOST_JOB_KEEP` | 0 | 1 keeps each job folder |
| `POLARI_HOST_WORKER_BIND` | `127.0.0.1:9610` | where it listens |
| `POLARI_HOST_WORKER_MAX_BODY_MIB` | 64 | largest request body |

A job that would not fit, or that arrives while another runs, is refused with the reason (503, 409); nothing
is queued. It is not yet installed anywhere and not yet reachable over the isle: that is the store entry of
iwd-7d.
