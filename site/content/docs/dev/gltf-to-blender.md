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
| no normals (Google, most photogrammetry) | `sharp_edge`: the edges where two faces meet at more than 50 degrees | without it the skirt of a tile bends the shading along every tile edge | load (in the edge step above), then one `foreach_set` | 0.008 ms, against 0.24 ms for `set_sharp_from_angle` | 0.015 ms, against 0.65 ms |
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

## What the load threads cost each other

Every step above marked *load* is Python and numpy. cesium-native prepares tiles on a dozen threads, and
Python runs one at a time. A numpy call on more than a few hundred numbers lets go of Python's lock while it
works, and the thread then waits for its turn to take it back. So a tile whose steps add up to a millisecond
of work spent 18 ms in its load thread (median, an Image Plane over Venice). Since round 9 one load thread at
a time runs its Python: see [Performance](/dev/performance#round-9).
