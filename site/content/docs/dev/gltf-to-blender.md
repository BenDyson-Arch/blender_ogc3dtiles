---
title: "glTF to Blender"
description: "What is converted between cesium-native's glTF data and a Blender mesh, where, and what each step costs"
---

cesium-native hands the add-on every tile as a glTF model in memory: buffers of positions, indices, texture
coordinates, colours, and images already decoded. Blender wants a mesh datablock, attributes in its own
layout, and images it can draw. This page lists every conversion between the two, why it is there, which
thread does it and what it costs.

Two rules decide where a conversion runs:

- **Blender's data can only be touched on its main thread.** Whatever runs there is taken from the viewport.
- **Everything else runs in cesium-native's load threads**, in numpy, and hands the main thread arrays that
  are ready to copy: the right type, the right order, contiguous. The main thread then makes one
  `foreach_set` call per array. Preparing a tile fully in the load thread is Ben Dyson's idea
  ([issue 6](https://github.com/jo-chemla/blender_ogc3dtiles/issues/6)).

The costs below were measured alone, in a background Blender 5.3.0 (numpy 2.3.4), on two grids the size of real
tiles, medians of 31 meshes with the 10th and 90th percentiles. In a stream each step takes longer than
alone, because the threads wait for one another on Python's lock: see [Performance](/dev/performance).

## The mesh

| glTF | Blender | Why | Where | 3,200 triangles | 20,000 triangles |
|---|---|---|---|---|---|
| `POSITION`, float32, in the tile's own frame | `position` attribute, float32, less their mean (the mean goes into the object's matrix in float64) | Blender's meshes and the GPU are float32: positions of millions of metres would be rounded to 0.1 m | load, then one `foreach_set` | 0.018 ms (0.015 to 0.026) | 0.055 ms (0.048 to 0.076) |
| Indices: 8, 16 or 32-bit, lists, strips or fans | `.corner_vert`: one 32-bit C `int` per face corner | Blender has one index type; strips and fans become triangles | load, then one `foreach_set` | 0.010 ms (0.008 to 0.012) | 0.040 ms (0.034 to 0.058) |
| nothing: a triangle is three indices | `loop_start`: the first corner of each face, unsigned | Blender's faces may have any number of corners, so each says where it starts | load (`arange`), then one `foreach_set` | 0.007 ms (0.006 to 0.009) | 0.020 ms (0.018 to 0.030) |
| `TEXCOORD_0`: one UV per vertex, V from the top | a UV map: one UV per face corner, V from the bottom | Blender keeps UVs per corner, and its images start at the bottom row | load: an index, and `1 - v` (0.10 and 0.02 ms; 0.59 and 0.08 ms), then one `foreach_set` | 0.015 ms (0.013 to 0.020) | 0.064 ms (0.056 to 0.094) |
| nothing: glTF has no edges | `.edge_verts` and `.corner_edge`: the unique edges, and the edge of each corner | Blender needs them to draw and to shade; left to Blender it is `update(calc_edges=True)` on the main thread | load: a sort (0.25 and 1.7 ms; with the sharp edges of a tile without normals 0.77 and 4.5 ms), then two `foreach_set` and `update()` | 0.016 ms (0.014 to 0.019), against 0.19 ms | 0.077 ms (0.066 to 0.10), against 0.54 ms |
| `NORMAL`, per vertex | `custom_normal`, a vector attribute on the vertices, unit length | Blender 4.5 and later read it as it is | load: unit length (0.06 and 0.33 ms), then one `foreach_set` | 0.007 ms (0.007 to 0.010) | 0.026 ms (0.023 to 0.033) |
| no normals, textured (Google, most photogrammetry) | `sharp_edge`: the edges where two faces meet at more than 50 degrees | without it the skirt of a tile bends the shading along every tile edge | load (in the edge step above), then one `foreach_set` | 0.008 ms, against 0.24 ms for `set_sharp_from_angle` | 0.015 ms, against 0.65 ms |
| no normals, no texture (buildings) | `sharp_face` on every face: flat | glTF asks for flat normals when there are none | load (a `bool` array), then one `foreach_set` | 0.02 ms for 72,000 faces, against 33 ms for `Mesh.shade_flat()` | |
| `COLOR_0`: 8 or 16-bit integers, or floats, RGB or RGBA | `Col`: a float32 RGBA colour attribute on the vertices | Blender's colour attributes that shaders read without a conversion are float | load: one copy and one division (0.02 ms; 0.07 ms), then one `foreach_set` | 0.008 ms (0.007 to 0.009) | 0.025 ms (0.022 to 0.035) |
| per-primitive material | `material_index` per face, only when a face uses a slot but the first | Blender's default is slot 0 | load, then one `foreach_set` | under 0.01 ms | under 0.01 ms |

The whole mesh of a 3,200 triangle tile is 0.1 ms of calls on the main thread when nothing else runs. In a
stream over Rome a tile's whole build, object and images included, is 0.5 to 1.0 ms (median).

### Normals: the attribute against the old call

`Mesh.normals_split_custom_set_from_vertices` was the way to give a mesh its own normals. It converts them to
a compact form per face corner, on the main thread: 2.58 ms for 3,200 triangles (2.48 to 2.86) and 16.2 ms for
20,000 (15.1 to 17.3). Since Blender 4.5 a mesh may carry *free* normals instead: a plain `custom_normal`
attribute of three floats per vertex, written with one `foreach_set`: 0.007 ms and 0.026 ms, 350 and 620
times less. The add-on has used the attribute since it could, and the load thread makes the normals unit
length, so nothing about normals is computed on the main thread.

The shading is the same. The normals Blender ends up with at each face corner (`Mesh.corner_normals`), one
way and the other, differ by 0.004 at most on the first mesh and 0.005 on the second (a component of a unit
vector, 0.3 degrees). The difference is the old call's own rounding: it stores each normal in 16 bits per
axis, and the attribute keeps the floats.

Google Photorealistic 3D Tiles have no normals, so over Rome neither runs: those tiles get the sharp edges
of the table, marked in the load thread.

## Normals and shading

| The tile | Blender shades it | Load thread | Main thread |
|---|---|---|---|
| has normals | with them: `custom_normal`, copied as they are | unit length | one `foreach_set` |
| has no normals and no texture (3dtiled's lean buildings, I3S buildings) | flat: `sharp_face` on every face | edges only | one `foreach_set` of `True`s |
| has no normals and a texture, or raster overlays (photogrammetry, Google) | smooth, split where faces meet at more than 50 degrees | edges and sharp edges | one `foreach_set` |
| is terrain on the globe | as photogrammetry, never flat | | |

glTF 2.0 says that "when normals are not specified, client implementations MUST calculate flat normals".
The add-on does that for untextured tiles since 6 December (`native_mesh._shading`). It keeps the sharp
edges for textured ones: shaded flat, a photogrammetry mesh shows each of its small triangles through the
photo. Of the face-corner normals of 8 tiles of a photomesh without normals, 39 % turn by more than 10 degrees
from the smooth ones to the flat ones, and 26 % on a welded I3S photomesh. On 3dtiled's lean buildings it is
4 %, on round and many-sided buildings.
Most photogrammetry in the library has no normals; some marks its material `KHR_materials_unlit`, which the
add-on still draws as a lit Principled BSDF with the texture as emission, so the normals still show.
`native_mesh.FLAT_WITHOUT_NORMALS` (`"never"`, `"untextured"`, `"always"`) switches the rule.

### What it costs

One thread, the 18 building tiles of [the lean benchmark](/dev/performance#3dtiled-lean-buildings) (1.37 M
triangles), each read, made into a payload and built 7 times, the modes alternated. Sums over the tiles of
each tile's median. *Shading normals* is Blender working out the normals it shades with, after the build:
the first read of `Mesh.corner_normals` less a second one. A viewport pays it on the main thread when it
first draws the tile.

| 18 tiles | Plain, normals copied | `lean=1`, sharp edges | `lean=1`, flat |
|---|---|---|---|
| Load thread: the payload | 228 ms | 235 ms | **151 ms** |
| ... of which `_topology` | 113 ms | 193 ms | **107 ms** |
| Main thread: build | 41.6 ms | 33.4 ms | **31.1 ms** |
| Main thread: shading normals | 5.8 ms | 24.9 ms | **6.2 ms** |

The edges take the same time with welded vertices or not: the sort is over the face corners, 4.12 M on both
sides. What the lean tile added was the sharp-edge pass, 86 ms: face normals for every triangle (55 ms), the
angle at each edge two faces share (20 ms; 1.31 M such edges once welded, 0.82 M before), counting faces per
edge (8 ms). Shaded flat, it is gone. Blender then needs a normal per face instead of one per face corner.

Streamed without a window, 5 runs a side alternated, both views of Paris and Manhattan (medians, smallest to
largest; the plain tiles asked for with `lean=0`). The load thread's CPU time is the thread's own cycles
(`QueryThreadCycleTime`; `time.thread_time` counts in 15.6 ms steps on Windows):

| Per tile, Paris / Manhattan | Plain | `lean=1`, sharp edges | `lean=1`, flat |
|---|---|---|---|
| Main thread: build, cold | 0.96 / 1.03 ms | 0.67 / 0.68 ms | 0.74 / 0.78 ms |
| Load thread, cold: wall | 5.6 / 5.7 ms | 5.4 / 6.2 ms | **3.7 / 4.2 ms** |
| ... its CPU | 4.4 / 5.3 ms | 4.6 / 5.3 ms | **3.1 / 3.8 ms** |
| Load thread, warm: wall | 19.0 / 13.0 ms | 28.1 / 22.1 ms | **20.2 / 14.9 ms** |
| ... its CPU | 5.4 / 6.4 ms | 7.4 / 8.5 ms | **4.7 / 5.3 ms** |
| Both views complete, cold | 44.3 / 42.2 s | 37.2 / 35.2 s | 37.7 / 37.0 s |
| ... warm | 23.2 / 23.0 s | 22.1 / 22.6 s | 22.0 / 22.4 s |

Warm, a load thread spends three quarters of its time waiting: 28 ms a tile for 7.4 ms of CPU with sharp
edges (and 5 ms of it waiting for the main thread's turn). The CPU time grows too when the threads run side
by side (4.6 to 7.4 ms), but much less than the wall time. A flat build is 0.07 to 0.10 ms slower than a
sharp-edge one in the streams, though not alone: in its steps, writing `sharp_face` costs 0.013 ms where
`sharp_edge` cost 0.018; the difference is in copies that did not change (the corners, 0.054 to 0.086 ms),
with the load threads busier beside it. The views complete as soon, from the network.

The look: EEVEE stills over Paris, an oblique view and a close one. The flat lean tiles and the plain tiles
differ on 0.00 % of the pixels (by more than 8/255). With sharp edges it was 0.56 % and 0.43 %: round
buildings shaded smooth. The plain tiles' normals are their faces' own (below), so flat is what they show.

### Should the given normals be copied?

The normals a tileset gives, at each face corner, against the face's own normal (corners of triangles with
an area). Tiles as served, 8 to 18 a tileset:

| Tileset | Corners within 2 degrees of the face normal | Tiles flat at every corner (2 degrees) |
|---|---|---|
| 3dtiled buildings, plain | 99.9 % | 0 of 18 |
| PLATEAU buildings, LOD1 | 100 % | 8 of 8 |
| swissBUILDINGS3D | 99.9 % | 7 of 10 |
| 3D BAG, LoD2.2 | 1.8 % | 0 of 10 |
| Dresden LoD2 buildings (I3S, 3dtiled `/stream`) | 0 % | 0 of 10 |
| A photomesh with normals (Clermont-Ferrand) | 37 % | 0 of 8 |
| Brest photomesh (I3S, 3dtiled `/stream`) | 34 % | 0 of 10 |

A check in the load thread that drops normals equal to the face normals (and shades the tile flat) costs
4.3 ms a 3dtiled building tile (78 ms over the 18) and never passes on them: 0.1 % of the corners are on
polygons that are not planar, a roof triangulated with the polygon's normal. Passing, it would save the main
thread 0.2 ms a tile (41.6 ms against 37.7 over the 18, the same arrays with and without normals). The
copy is cheap since Blender 4.5 (the attribute above), so the add-on copies normals whenever a tile has
them, and makes no check. On 3dtiled's plain buildings Blender's own smooth normals, without copying, would
match the given ones exactly (each polygon has its own vertices), but only a check could tell.

So the add-on copies normals whenever a tile has them, and asks a 3dtiled server for `lean` tiles (no normals)
only where flat shading is right: the Overture buildings (`/buildings/`), and an aggregate's members when its
entry ticks *Lean Tiles (Buildings)*. A textured photomesh keeps its normals: without them it shades smooth,
split at 50 degrees, which costs the sharp-edge pass and loses the detail its normals carried.

Two tilesets give normals that are not their faces': 3D BAG and the Dresden I3S stream.

- **3D BAG** stores positions as 16-bit integers scaled by the node's matrix (1,481 x 256 x 1,190 on one
  tile). Its normals match the faces when only the matrix's rotation is applied (median 0.4 degrees; 85 to
  89 % within 2), and miss by a median of 8 to 22 degrees through the inverse transpose glTF prescribes, which
  the add-on applies. The tiles shade a little off; shading them flat would be right.
- **Dresden through 3dtiled's I3S stream**: a flat roof's normal is 39 degrees from straight up, 90 minus
  Dresden's latitude, so the normals are in another frame than the positions (a 3dtiled conversion issue).
  `lean=1` drops them, and the tiles shade flat and right.

### Vertex colours

Checked for this page: the conversion runs in the load thread, with no Python per element, and the main
thread's part is one `foreach_set` of float32 values that are already contiguous. What was not as lean as it
could be was the load thread's part: five passes over the values with as many temporary arrays (a cast to
float, a division, a concatenation to add the alpha, a clip, a cast again). It is now one copy into the
result, which casts, and one division in place (`native_mesh.unit_colors`):

| Points, 8-bit RGB | Before | After |
|---|---|---|
| 20,000 | 0.35 ms (0.33 to 0.38) | 0.14 ms (0.13 to 0.15) |
| 100,000 | 1.78 ms (1.72 to 1.88) | 0.66 ms (0.64 to 0.70) |

The values are the same to the last bit (a test checks it for 8 and 16-bit, RGB and RGBA).

## Images

| glTF | Blender | Why | Where | 256 px | 1,024 px |
|---|---|---|---|---|---|
| A JPEG or PNG in the tile's buffer | the same file, packed: Blender decodes it when the tile is first drawn | nothing to convert: the bytes are handed over | load: the bytes written to a temporary file (0.67 ms; 0.94 ms). Main: `images.load` and `pack` for a new image, or `pack` into a pool object's image | 0.30 ms new, 0.007 ms into a pool image | 0.37 ms new, 0.039 ms into a pool image |
| Pixels cesium-native decoded (KTX2, or a PNG) | 8-bit RGBA in a TIFF without compression: a header in front of the bytes | Blender reads it without decoding (3.6 ms at 1,024 px, against 13.4 ms for a JPEG); encoding a PNG instead held Python's lock for 0.3 to 1.5 s a texture | load (0.06 ms; 0.37 ms), then `pack` | 0.03 ms | 0.35 ms |
| A raster overlay tile (pixels) | the same TIFF | as above | load, then `pack` into the tile's overlay slot | 0.03 ms | 0.35 ms |
| A GeoJSON overlay's raster: premultiplied alpha | straight alpha, in the same TIFF | Blender reads straight alpha: white at 0.5 showed as grey | load: a table lookup on the pixels that are partly transparent (3.5 ms for a raster a third of which is) | as above | as above |

No row is flipped and no pixel becomes a float on the way. A TIFF's rows run from the top, as glTF's do, and
it is the UVs that are turned over (`1 - v`), in the load thread. That flip could be made in the shader
instead, with a Mapping node, but it costs the main thread nothing where it is: 0.02 ms of numpy in a load
thread for 3,200 triangles.

Float pixels through `Image.pixels.foreach_set` are the slow way into a Blender image: 0.23 ms at 256 px and
3.0 ms at 1,024 px on the main thread, and then a PNG encode when the file is saved. No tile texture goes
that way. It is left in three places that are not per ordinary tile: the palette images of *Read metadata*
(two small images per scene), the texel values of a mesh tile whose textures hold metadata (no tileset of
the library has one; its rows are turned over in numpy, a view, which costs nothing), and the voxel lookup.

## Gaussian splats

| glTF (`KHR_gaussian_splatting`, SPZ decoded by cesium-native) | Blender | Where | 50,000 splats, degree 3 |
|---|---|---|---|
| `COLOR_0` and opacity | `radiance:base`: the spherical-harmonic DC term, `(colour - 0.5) / 0.2820948`, and the opacity | load | 2.9 ms (2.4 to 3.4) for all the arrays |
| scale, rotation | `scale`, `rotation` (w, x, y, z), float32 | load, then `foreach_set` | |
| `SH_DEGREE_n` coefficients | `radiance:sh_0` to `radiance:sh_14`, a vector each | load, then `foreach_set` | 1.7 ms (1.3 to 2.8) for the 18 attributes |

## The tile's place

A tile's matrix is the product, in float64, of the scene's east-north-up frame, the tile's transform in
ECEF, the glTF's Y-up to Z-up turn and the mean that was taken off the positions. The load thread does all of
it but the first factor (`native_mesh.tile_matrices`); the main thread makes one product and writes the
object's matrix.

## Instancing

`EXT_mesh_gpu_instancing` draws a node's mesh once per instance, at the node's matrix times each instance's
translation, rotation and scale. It comes two ways:

- **3D Tiles 1.0 i3dm**: cesium-native's `I3dmToGltfConverter` turns every i3dm tile into a glTF with one
  instanced node (orientations, `NORMAL_UP` / `NORMAL_RIGHT`, oct-encoded and quantized ones, `SCALE` and
  `SCALE_NON_UNIFORM`, `RTC_CENTER` and the tile transform all end up there), and its batch table into a
  property table with `EXT_instance_features`.
- **3D Tiles 1.1**: glTF content that carries the extension itself, with `EXT_instance_features` for
  per-instance metadata.

Until December 2026 the fast path read the mesh and not the extension: an instanced tile showed its first
instance only, one box of 25 on every i3dm sample, one of 10 on the 1.1 sample. The GLB path, Blender's own
glTF importer, drew them all, as one object per instance.

![Cesium's i3dm sample before and after, the 1.1 sample, and 10,000 instances coloured by a column of their
property table](/img/instancing.jpg)

**How it is built.** The load thread reads `TRANSLATION`, `ROTATION` and `SCALE` (floats, or normalized
integers for the last two; a rotation is renormalised) and composes each instance with the node's world
matrix in float64 (`native_mesh._instanced_tile`), in Blender's Z-up axes. The tile's mesh is read once, in
its own space. Its object then sits at the instances' centre, and each instance keeps a matrix relative to
it, rounded to float32 only then (`instance_offsets`): placement matches Blender's importer to 0.1 mm on the
i3dm samples (`InstancedOrientation`, `InstancedScaleNonUniform`, `InstancedRTC`, `InstancedWithTransform`,
the 1.0 trees) and the 1.1 sample, and a test keeps 4,600 km instances within a hundredth of a millimetre.
On the main thread the tile is one mesh, plus a points object (loose vertices, in no collection) with a 4 x 4
matrix attribute per instance, and an Instances modifier (the shared `OGC3D Instances` group: Instance on
Points, then Set Instance Transform from that attribute). Instanced tiles take no pool object.

**Per-instance metadata.** With metadata on, the instances' feature ids and the table go on the points
object, and the tile object keeps the table as any tile does. A shader's Attribute node (Geometry) does not
see instance attributes, so the group realizes such a tile's instances, and the feature colouring and
metadata ramps work on them as on a mesh. The ids and the table are those the node's
`EXT_instance_features` names, read with the binding's `Node.ext_instance_features` (its first feature id
with a property table; without an attribute, the instance index, what cesium-native writes for an i3dm batch
table). That getter is on the fork's `batch/bindings` branch, not in a wheel release yet; with an older wheel
the ids are guessed: the first `_FEATURE_ID_n` of the instances, or the instance index when there is none,
when the model uses the extension and has one property table. Both give the same ids on Cesium's i3dm sample
with a batch table and on the 1.1 sample.

**Tiles of several parts.** A 3D Tiles 1.0 composite (cmpt) of an i3dm and a b3dm, or of two i3dm, comes
out of cesium-native as one model with several instanced nodes, or instanced nodes beside plain ones. Since
December 2026 the fast path draws these too: each instanced node is a part, its mesh read once in its own
space, and the plain nodes together are one more part, read in the tile's space and drawn once by an
identity instance. The tile is still one mesh, with each vertex's part in an `ogc3d_part` attribute; each
point of the points object holds its part as well, and the `OGC3D Instances (parts)` group cuts the mesh
with Split to Instances and has Instance on Points pick the part each point names. Each part is centred on
its own centroid. With a plain part the object sits at that part's centre, so the b3dm draws exactly as a
plain tile would. Checked against Blender's importer on Cesium's `Composite`, `CompositeOfComposite` and
`CompositeOfInstanced` samples: the two i3dm of `CompositeOfInstanced` within 0.007 mm, the b3dm of
`Composite` 0 mm from the b3dm loaded alone (the importer 0.033 mm). Main-thread build 7.8 ms (7.4 to
8.9) and 8.4 ms (7.2 to 15.9), where the importer took 39 ms (36 to 47) and 42 ms (37 to 44) for its 26
and 50 objects; load thread 1.7 and 1.6 ms (medians of 7, smallest and largest). Per-instance metadata
works as above when the model has one property table. A composite has one per inner tile, so its
instances get no ids (a b3dm part keeps its per-vertex ones).

Found in cesium-native, both paths alike, and checked in its source at v0.67.0: the b3dm converter writes
`RTC_CENTER` as a model-wide `CESIUM_RTC`, the i3dm converter bakes its own into the root nodes, and
`CmptToGltfConverter` merges the inner tiles with `Model::merge`, which keeps only the first model's
extensions. A b3dm first so moves every later inner tile by its centre, and a b3dm after the first loses its
centre. On Cesium's `Composite` sample (the b3dm's `RTC_CENTER` is 6,369 km from the Earth's centre, the
i3dm's positions are absolute) the boxes stand 6,369 km above the buildings. A bug, not a convention: the
3D Tiles composite keeps each inner tile's feature table, and CesiumJS draws each inner tile on its own. No
issue found on cesium-native; a minor item at the end of the [load order draft](/dev/upstream#let-applications-choose-the-tile-load-order).

**Not on the fast path**, sent to the GLB path instead: instanced points (no sample found: Cesium's
samples, 3d-tiles-samples, glTF-Sample-Assets, the 3d-tiles-tools and validator test data and bertt's
cesium_3dtiles_samples instance meshes only), and more than 4 million instances in a tile. The cap was a
million. It is now set by measurement (one tile, a 24-vertex box, headless, medians of 5, and one run at
4 million): per million instances 0.47 s on the load thread, 52 ms of build and 71 ms of first evaluation
on the main thread, 400 MB at the peak, linear up to 4 million (2.2 s, 0.27 s, 0.37 s, 1.6 GB). The GLB
path makes one object per instance, about half an hour for a million at its 17 s per 10,000, so the cap
only stops a runaway count. The pure Python backend's reader sends every instanced tile there too. Freeze
realizes the instances while it copies the tiles (a mesh has no instances), then puts the modifier back as
it was.

**What it costs** (Blender 5.3.0 headless, one tile, a 24-vertex box, medians of 7 runs with the smallest
and largest):

| | 1,000 instances | 10,000 instances |
|---|---|---|
| Load thread, `extract_mesh_payload` | 0.82 ms (0.80 to 6.0) | 3.5 ms (2.8 to 4.8) |
| ... with the per-instance table | 3.1 ms (1.9 to 3.7) | 14.5 ms (13.8 to 16.4) |
| Main thread, the whole build | 2.95 ms (2.50 to 26.2) | 3.27 ms (2.79 to 3.63) |
| ... of which the points object and modifier | 0.13 ms (0.12 to 1.06) | 0.44 ms (0.43 to 0.64) |
| ... with the per-instance table | 0.25 ms (0.19 to 1.34) | 0.58 ms (0.47 to 0.88) |
| First evaluation (the modifier) | 1.45 ms (1.16 to 2.19) | 2.02 ms (1.61 to 2.60) |
| ... realized, with the table | 1.81 ms (1.46 to 2.63) | 4.80 ms (4.31 to 5.99) |
| The GLB path (Blender's importer), the build | 227 ms (210 to 276) | 17.4 s (one run) |

The largest builds are each session's first tile, which makes its material. The build is the same as a
plain tile's but for the 0.1 to 0.6 ms of the points object; the GLB path made one object per instance, 80
to 5,000 times slower.

## Coordinate precision

Blender keeps mesh positions and object matrices in float32. A float32 number is kept to half the spacing
between float32 numbers at its size:

| Size | 1 km | 10 km | 100 km | 1,000 km | 4,200 to 8,400 km (ECEF) |
|---|---|---|---|---|---|
| Kept to | 0.03 mm | 0.5 mm | 3.9 mm | 3.1 cm | 0.25 m |

So no Earth-centred coordinate may reach float32 as it is. The add-on keeps large numbers in float64 until
they are taken off, and Blender only gets small ones: vertices less their tile's centroid, and a matrix from
the scene origin to the tile. Each way a large number can come in, checked for this page (tests in
`tests/test_coordinate_precision.py`):

| Where the large number is | What happens to it | Verdict |
|---|---|---|
| A glTF node's translation: Google tiles carry their place on Earth there, 4,600 km. Nested nodes, `matrix` or rotation, scale and translation | The chain is composed in float64 (`_iter_primitives`), applied in float64, rounded to float32 once the centroid is off (`zup_positions`, `centred`) | Safe since round 10 (below) |
| `CESIUM_RTC`, a b3dm's `RTC_CENTER` | Read as doubles, applied on the holder matrix in float64 (`tile_ecef_matrix`) | Safe |
| Tile transforms, external tilesets, implicit tiling | cesium-native composes them in double; the holder times the scene's ENU frame is one float64 product | Safe |
| Quantized positions (`KHR_mesh_quantization`, plain or normalized) under a large node offset | The integers are read as float32, which holds 16 bits exactly; the node's scale and offset are applied in float64 | Safe |
| Draco, meshopt | cesium-native decodes the positions to float32 in the glTF's own frame; the offset stays on the node or the RTC | Safe, unless the positions themselves are ECEF (next rows) |
| Quantized-mesh terrain and its skirts, the procedural globe | cesium-native subtracts the tile's centre in double before float32; the centre becomes a node translation or the tile transform | Safe |
| Instance translations (`EXT_mesh_gpu_instancing`, i3dm) under a large node or tile offset | Composed with the node in float64, taken relative to the instances' centre, then float32 ([Instancing](#instancing)) | Safe |
| Point clouds, splats, edges | The same path as meshes. A splat's rotation takes the node's rotation in float64 | Safe |
| Tiles that go to a GLB and Blender's glTF importer (lines, for one) | The importer made a float32 object of the node translation and multiplied it in float32 with the holder, whose own translation (the ENU frame) is 6,370 km. Simulated on 200 tiles within 3 km of the origin: 0.28 m off (median), up to 0.81 m, each tile by its own amount. The root node translation now moves into the holder, in float64 (`fold_root_translation`): 0.1 mm | Fixed by this audit |
| `POSITION` stored as ECEF in float32 (some b3dm, an i3dm without `RTC_CENTER`) | Nothing to recover: the file holds float32 at 6,400 km. 0.20 m off (median), up to 0.35 m | Lost at the source |
| A pnts tile's `RTC_CENTER` | cesium-native's `PntsToGltfConverter` reads it into a single-precision `glm::vec3`: the whole tile moves by 0.20 m (median), up to 0.35 m | Lost in cesium-native; not reported, pnts and i3dm being 3D Tiles 1.0 formats that 1.1 replaces with glTF |
| A pnts tile's `POSITION_QUANTIZED` with an ECEF `QUANTIZED_VOLUME_OFFSET` | `PntsToGltfConverter` dequantizes in float32 with the offset added: each point onto the half-metre grid | Lost in cesium-native |
| An i3dm's `POSITION_QUANTIZED` | Worked out in double, stored as float32, then re-centred: too late when the offset is ECEF | Lost in cesium-native |
| Blender's object matrix, far from the scene origin | The translation is kept as in the first table, one shift for the whole tile. Drawing (the GPU, Cycles) takes each vertex to world space in float32 as well: each vertex is then off by up to as much again, on its own | By design: keep the origin near the view |

Globe Navigation keeps the origin near the view: once the view centre is 2 km from it, the origin moves there
and the tiles are placed again from their ECEF matrices. At 2 km float32 keeps 0.12 mm.

### Round 10: positions rounded before they were centred

The round 10 fix ([Performance](/dev/performance#positions-were-rounded-too-early-20-cm-on-every-google-tile)),
seen from 140 m: the Pantheon in Google Photorealistic 3D Tiles with the code before it, which rounded each vertex
to float32 with the node's 4,600 km in it, then with positions in float64 until centred. Only that line differs
between the two renders. 532 tiles over Rome measured 0.20 m off per vertex (median), up to 0.38 m; under
0.01 mm since. At 140 m with a 50 mm lens a pixel is 5.6 cm, so 0.2 m is three to four pixels.

![The Pantheon from 140 m, before and after the round 10 fix](/img/precision_pantheon.jpg)

The dome's steps and the portico roof, 480 × 270 pixels of each render enlarged twice:

![The dome's steps: torn, uneven edges before the fix, straight after](/img/precision_pantheon_steps.jpg)

![The portico roof: a jagged ridge and dark slivers before the fix, clean after](/img/precision_pantheon_portico.jpg)

<details>
<summary>Settings and timings</summary>

EEVEE, 64 samples, 1920 × 1080, Max SSE 4, Blender 5.3.0 in the background (`blender -b scene.blend -f 1`),
tiles from the cache. Intel i7-12800H, NVIDIA RTX A1000 Laptop (4 GB). 353 tiles, 261,550 vertices.

| | Tiles loaded | Render (Blender's time, the tile wait included) | The 64 samples | Whole command |
|---|---|---|---|---|
| Before | 10.0 s | 15.4 s | 3.2 s | 18.1 s |
| After | 10.0 s | 15.2 s | 3.0 s | 23.9 s |

</details>

### Compared with deck.gl

A [comment on deck.gl's v10 tracker](https://github.com/visgl/deck.gl/issues/10712#issuecomment-7424655538)
is about lighting, not precision: in `GlobeView` the image-based lighting samples its environment with one +Y
up for every model, so on the equator at longitude 0 the sky is under the model. "The fix needs the east, north
and up frame of the model, which `project_normal` already builds for globe normals."

The add-on has one such frame, the scene origin's, and Blender samples the World (sky texture, HDRI) with +Z up,
which is the origin's up. The idea is the same: tiles are placed relative to one centre in double precision,
and up is the up of a frame on the ellipsoid. What differs is that the frame is the scene's, not each model's,
so it is right near the origin and leans away from it: 1° every 111 km. Whatever takes +Z as up (the *Height
reveal* geometry demo, scatter's *Up*) misses the curve of the Earth by 0.08 m at
1 km, 7.8 m at 10 km and 785 m at 100 km. Globe Navigation's re-anchor keeps that under 0.018° and 0.31 m
under the view, because it levels the new origin. Nothing to change:

- **Normals** stay in their tile's frame, and the object matrix turns them with the tile. Every tile is in one
  Cartesian frame, so no per-model frame is needed.
- **The Sun lamp** has one direction for the whole scene, which is right on a globe: the far side is in the dark.
- **An HDRI World over a whole-Earth view** is right under the origin only, as deck.gl's is. Seen from orbit
  there is no sky to get right; once the view comes down, the re-anchor moves the origin under it.

## What the load threads cost each other

Every step above marked *load* is Python and numpy. cesium-native prepares tiles on a dozen threads, and
Python runs one at a time. A numpy call on more than a few hundred numbers lets go of Python's lock while it
works, and the thread then waits for its turn to take it back. So a tile whose steps add up to a millisecond
of work spent 18 ms in its load thread (median, an Image Plane over Venice). Since round 9 one load thread at
a time runs its Python: see [Performance](/dev/performance#round-9).
