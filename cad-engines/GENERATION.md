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

## Pinned deck profile operation

`polari.native-profile-plan.v1` supports the Voron deck's fixed source profile
and thickness 0.5–12 mm. `POST /cad/generate` returns the same native artifact
contract. `POST /cad/preview` returns a tessellation of the full native solid
at 0.1 mm deflection, converted once to renderer centimetres. Both responses
bind to the plan SHA256 and geometry revision. No source CAD is loaded.

The profile plan uses mm and includes the compact recipe, generator identity,
analytic profile and top/bottom datum metadata. The worker checks the exact
pinned profile, thickness, datum metadata and revision before kernel work.
Profile edits, arbitrary paths and additional operations are refused. The same
64 KiB request limit applies; preview output is bounded to 200,000 vertices and
400,000 triangles. Existing v1 primitive plans retain their previous identities.

`profile_adapters/analytic_profile.py` is an unmodified copy of the existing framework adapter
`modules/mech/custom/families/analytic_profile.py` at framework commit033474e4.
It is packaged here because the worker image does not contain the framework.
`profile_adapters/profile_recipes/deck.json` is the matching source-pinned numeric input from
`modules/mech/custom/families/profile_recipes/deck.json`, SHA256
`d4f707427125820033edc0f816bb500f4ade827297209c4752074756f45572b3`.
Keep the adapter and its version synchronized when upgrading; do not add a
second curve implementation. Source PD2453242 is retained as provenance only.

`deck_selftest.py` runs with the framework root and modules directory on
PYTHONPATH. Set POLARI_DECK_SOURCE to the pinned isolated STEP to enable the
native source-comparison test. Local acceptance exercises real Falcon backend
and worker handlers through an in-process transport seam, actual FreeCAD
save/reopen and source comparisons; it does not establish deployed HTTP or
container behavior. The UI tests separately exercise stale responses and
verified downloads. Source equivalence is not automatically shown as a badge.

## Full-profile rail operation

`polari.native-rail-plan.v1` adds the source-specific Voron MGN7 rail. Its compact
recipe exposes length, first station, pitch and integer count. The backend and
worker independently compile the same pinned definition. The worker refuses a
mismatch in the analytic profile, cut pattern, feature metadata or revision.
Default length150 mm has ten stations at5+15*i mm. Supported counts1..32 and
lengths10..500 mm must also satisfy strict end containment and entry separation.
Cross-section and bore/counterbore/chamfer dimensions remain fixed.

The full native shape is built by `profile_adapters.voron_profiles.native_shape`
using the existing `source_features` CSG interpreter and analytic profile adapter.
The rail Matrix envelope is never used for its preview. The source-feature builder
now optionally omits Matrix emission for native-only workers; its CSG rows are
identical to the original path, checked by regression. All three adapters are
byte-identical copies of framework `modules/mech/custom/families` files; recipes
are copied from its `profile_recipes` directory. This shared package also serves
the deck operation, preserving deck plans and revisions.

Run `rail_selftest.py` with framework root/modules on PYTHONPATH, FreeCAD available,
and POLARI_RAIL_SOURCE set to the pinned isolated rail STEP for source checks.
Tests include byte-for-byte adapter synchronization, native/equation CSG parity,
independent plan validation, full source match, synchronized edits and restore,
equal-volume moved-hole refusal, and native1-hole/10mm and32-hole/500mm boundaries.
No native generation or preview reads source CAD. User-supplied code and source
paths are never accepted. Preview and download have the same scoped evidence and
revision contracts as the deck; no physical qualification is inferred.
