# Native compact-part generation

`POST /cad/generate` accepts `polari.native-cad-plan.v1` declarative plans from
Polari's `mech.custom.cad_generation.generation_plan`. This is an adapter over
existing FreeCAD primitives and Boolean operations, not another geometry engine.

The plan contains `units: "cm"`, primitive nodes (`box` or local-Z `cylinder`), one
final shallow CSG node (`union`, `difference`, `intersection`), the root ID, compact
recipe, generator version, geometry revision, and semantic interface metadata.
Every primitive must be referenced exactly once by the final node. Node IDs are
unique and bounded. No expressions, executable code, imported files or client
paths are accepted. Request size is limited to 64 KiB and plans to 34 nodes.
Dimensions and coordinates are finite and bounded; the adapter converts cm to
native mm exactly once. The original semantic metadata is already in mm.

The worker creates native FreeCAD primitive/Boolean feature objects, saves a real
`.FCStd` document in a private temporary directory, reopens/recomputes it and
compares bounds, volume, both directional solid differences and exact metadata.
It returns:

- `ok`, `format: "fcstd"`, `filename: "compact-<revision>.FCStd"`
- `contentType: "application/octet-stream"`, `contentBase64`, `sha256`
- `geometry_revision`, `plan_sha256`, FreeCAD version under `engine`
- `verification.status: "roundtrip-passed"`, residuals and explicit tolerances
- `verification.source_equivalence_checked: false`
- `verification.physical_qualification: false`

The return value establishes preservation of the generated solid through a native
save/reopen cycle. It does not establish that arbitrary client metadata describes
that solid, or that an imported/vendor part is equivalent. The trusted backend
compiles the recipe to the plan and checks both the plan digest and revision on
the response. A source comparison remains a separate operation.

Artifacts are limited to 16 MiB and temporary files/documents are cleaned up.
FreeCAD operations are serialized by a process-local lock, shared with existing
FreeCAD import/export calls. Separate Gunicorn workers have independent native
process state. Generation uses the existing worker process; the backend never
launches a subprocess.

`GET /capability` reports `nativeGeneration.available` and its formats; it is false
when FreeCAD cannot import. Generation then returns 503, without inventing a CAD
artifact. Malformed plans and failed native generation return 400. Existing mesh
export behavior is separate; callers wanting native compact parts must use this
operation rather than relabel a mesh BRep as FCStd.

Run `python generation_selftest.py`. Native checks skip honestly when FreeCAD is
unavailable. In a Python environment with FreeCAD, the same tests exercise five
cases across four recipe families, native ZIP output/reopening/analytic volume,
metadata and document cleanup, plus malformed plans and empty-solid refusal.
`generation_fixtures.json` is compiled from the current compact recipe functions,
not a second set of per-family geometry formulas.

This feature has been tested locally with FreeCAD 1.1.4. No container build,
deployment or live provider round trip is implied by these tests.
