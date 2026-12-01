# Compatibility

| Platform | Store | Build | Telemetry | Maps | Notes |
|---|---|---|---|---|---|
| Linux (Proton Experimental) | Steam | 26218478 (exe fingerprint 2ca4428-6760f1273286719a) | VERIFIED | VERIFIED (us_01_01, ru_05_01) | `/proc/<pid>/mem` read-only, needs `ptrace_scope` 0 or equivalent |
| Windows | Steam/Epic | 26218478 expected | IMPLEMENTED, not yet tested with the game | should work (pure file parsing) | `winproc.py`: `ReadProcessMemory`/`VirtualQueryEx`, read-only handle; CI tests it against its own process |

On a new build the adapter re-discovers everything by RTTI and structural predicates; cached slot RVAs in
`compat.json` are keyed by the exe fingerprint and only used as hints (validated every sample).
If the `TRUCK_CONTROL` class cannot be found uniquely the status is `unsupported_build`.

## Missions (tasks, contracts, contests)

Read-only, from the player's own files (`bridge/trailnav/objectives.py`), verified on build 26218478:

| Source | Used for | If the format changes |
|---|---|---|
| `initial.pak` → `initial.cache_block` (resource index + text configs, `<map>_objects.sso`) | stages, cargo, rewards, blockers | index checks fail → empty mission list |
| `initial.pak` → `[strings]/strings_english.str` | titles, briefings, step texts | ids shown instead of names |
| `level_<map>.pak` → `[scene]/data_for_ssl.bin` | zone positions | steps listed without a map position |
| `CompleteSave*.cfg` (Steam cloud folder) | active / done / discovered, stage progress | every status "unknown" |

All 1562 objectives of the build were parsed; every finished and active objective in a 128-objective save
resolved to a definition. Progress lags the game until its next autosave. In someone else's co-op session the
host's progress isn't available, so statuses are "unknown". The phone never writes to the game: "Start" is
guidance on the phone only.

## Vehicle drawings (trucks, trailers, cargo)

The map draws vehicles the way the in-game map does: with the game's own low-poly "landmark" model of each
truck, trailer and piece of cargo, seen from above. Nothing is copied into the project; the bridge reads the
player's install on first use and serves `/api/v1/models/<class>` (paired devices only).

| What | Where (build 26218478) |
|---|---|
| class → model | `initial.pak` class XMLs: `<Landmark Mesh="landmarks/<name>"/>` (120 trucks, 69 trailers). Cargo addons (`classes/trucks/cargo`) use the landmark of the cargo model with the same `LoadType` and slot count |
| model | `shared.pak` `[meshes]/landmarks_<name>`: one node (4x4 matrix), submesh table, D3D9 vertex declaration (FLOAT3 position, FLOAT2 UV, UBYTE4N normal), u16 indices. All 2579 landmarks parse |
| colours | `shared_textures_base.pak` `models_landmark__d` (128×128 BC7 swatch palette); UVs outside the swatches (body paint) are drawn neutral |
| frame | model x = forward, y = up, z = the vehicle's left (the world is left-handed: east, up, north; verified live: the chassis z axis points to the driver's left) |
| class in memory | live, learned by RTTI on attach (build 26218478: vehicle +0x60 → `TRUCK_ADDON_MODEL` body model, +0x60 → `XMESH`, +0x10 std::string mesh name, e.g. `trucks_pacific_p512`). The mesh name is the class XML's `<PhysicsModel Mesh>` with `/` → `_` (278 truck/trailer/cargo meshes). Verified on Factory Grounds: Pacific P512 (driven), Tatra T815-7, Azov 4220 Antarctic and 6 trailers all named correctly |
| cargo in memory | vehicle +0x1E8: std::vector of `TRUCK_ADDON_MODEL` (RTTI-checked); cargo = an addon whose mesh is a cargo class; position from the addon's own `hkpRigidBody` (verified: 2 × wooden planks on a stepdeck semitrailer, 2.56 m apart) |
| where to draw | the reported position is the root physics body, which sits on a bone of the 3D mesh (`<Body ModelFrame>`, else the mesh's root bone), not at the model origin: e.g. `BoneChassis_cdt` is 2.9 m behind the P512's origin. Drawings are shifted into that body's frame (verified against live wheel positions: trailer_sideboard_2 wheels sit exactly at XML − `BoneCargo_1_cdt`) |
| which body is reported | the vehicle's one `hkpRigidBody` pointer (+0x5D0) is not always the root body: the M917 and Tayga 6436 are reported at their cab body (`BoneCabin_cdt`, `BoneCabinDamper_cdt`), 4.77 m / 4.20 m ahead of the chassis. Learned live per class by matching where the wheel and addon bodies sit (wheel vector +0x200, RTTI `TRUCK_WHEEL_MODEL`) against the bone positions of all `<Body ModelFrame>` in the class XML; the client draws the model shifted by that offset (`truckOrigin`, `vehicles[].origin`). Before this, such trucks were drawn several metres too far forward, so hitched trailers and loaded cargo looked detached |
| map model vs 3D model | most map models share the 3D model's origin (107 of 120 trucks within 0.3 m), but some are shifted (trailer_sideboard_2 4.9 m, trailer_flatbed_special_2 1.5 m, …). Each map model is lined up with the 3D model's length-wise extent from the mesh header (front and rear averaged when they agree, otherwise the end needing less correction) |
| hitched trailers | map models are rigid, so in tight turns a straight-drawn drawbar misses the truck (2 m at ~70° on the live sample). Trailers with a centred swivel bone (`BoneFrontCart_cdt` / `BoneHandle_cdt` / `BoneDrawbar_cdt`) are drawn with the part ahead of it turned and stretched to end at the truck's `BoneHitch_cdt` (or its rear) (hitched up to a 160 degree jackknife; live drive: 136 degrees seen) |

When the game doesn't say which vehicle it is (layout not learned yet, unknown/mod vehicle), the phone draws
the old arrow / square instead. A trailer within hitch distance of a truck (and not jack-knifed) is drawn as
part of that truck; zoomed out, a truck with its trailer and cargo is enlarged around the truck (parked
vehicles less so), as the in-game map enlarges its models.
