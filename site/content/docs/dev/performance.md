---
title: "Performance"
description: "Where the time goes while tiles stream into Blender, what was measured, and which settings trade speed for smoothness"
---

Blender builds every tile on its main thread, the one that draws the interface. This page gathers what was
measured about it, on Blender 5.3 with an RTX A1000 laptop (4 GB of video memory) and a 4K screen. How the
measuring is done is on the [Architecture](/dev/architecture#measuring-it) page.

## What to change when the viewport stutters

| Change | Effect, on a walk through the Iconem datasets over Google 3D Tiles |
|---|---|
| **Solid** shading while tiles load | 460 redraws per 30 s instead of 160, no gap over 0.3 s, 60 % more tiles built. Textures are what Material Preview waits for. |
| Lower **Imports / tick** (LOD / Streaming > Viewport Performance) | At 1 instead of 4: 30 % more redraws, 40 % fewer tiles per second. |
| **Solid**, *Color: Texture*, to orbit | The tiles keep their textures. Drawing one frame of Rome over Google 3D Tiles, 899 tiles shown, 2.31 M faces, 1,959 materials, 233 Mpx of textures: 3.5 ms (13 ms while orbiting) against 377 ms (393 ms) in Material Preview. Switch back to Material Preview to look. A smaller texture limit (Preferences > Viewport, 512 px: 354 ms; 256 px: 283 ms) changes Material Preview much less: most of its cost is not the texels. |
| Navigate | While the view moves the build budget is already the small one (*Build ms while navigating*, 8 ms). |
| Higher **Max SSE** | Fewer and coarser tiles: everything above scales with the number of tiles. |
| *Tile materials*: **Lighter tiles** | 3 ms less per tile; ticking Color correction or Terrain blending later then freezes the view for seconds. |

## Where the time of a tile goes

On Blender's main thread, per mesh tile of that walk (3,400 triangles on average):

| Step | Before | Now |
|---|---|---|
| Normals of the tile, for the tiles that have them (a fifth) | 42 ms each, 8.4 ms on average | 0.4 ms on average |
| Material: nodes, clip mix, color group, blend mix | 6.5 ms | about 1 ms: a copy of a finished material |
| `validate()` | 0.9 ms | three array tests, 0.3 ms |
| Mesh arrays (positions, face corners, UVs) | about 2.5 ms | 1.5 ms, under 1 ms since the integer arrays are typed as Blender reads them (below) |
| Image datablock and its packed file | 0.8 ms | 0.8 to 1.1 ms |
| **Whole tile** | **19.9 ms** | **7.0 ms** |

Then Blender itself, at the tile's first draw, reads its texture. That is outside the add-on and it is now
the larger part: with every tile sharing one small image, the same walk redraws 404 times per 30 s instead
of 160 to 220.

## What holds a view from filling

Google Photorealistic 3D Tiles over Rome, disk cache off, Max SSE 16: the view over St Peter's (1,698 tiles),
then two more views across the city, 90 s each at most. cesium-native's queues say where tiles wait:

- after about 50 s, nothing waits for the network any more (worker queue at 0), while 400 to 1,300 loaded
  tiles wait for Blender's main thread to build them (main queue). The view fills at about 20 tiles a second.

So on that view the main thread is the limit, not the requests. Time to fill the first view, two runs each,
alternated:

| Setting | First view filled | Tiles built in 90 s on the next two views |
|---|---|---|
| As before: a redraw after every step that built a tile | 86 s, 69 s | 1,480 to 2,285 |
| **At most two redraws a second while tiles are built** (now the default) | 63 s, 59 s | 2,090 to 2,476 |
| Imports / tick at 8 instead of 4 | 59 s, 55 s | 2,350 to 3,123 |
| 64 load threads and 64 Concurrent Requests | 64 s, then a run that loaded 763 tiles only | not comparable |

- Blender redraws the viewport by itself while you navigate, so the limit only applies while the view is
  still and tiles pour in: the view updates twice a second instead of after every step.
- 8 imports per tick fills faster still but makes navigating stutter; it stays at 4.
- More request threads did not help here, and the second run suggests refused requests at 64 at once.
  With a slow server (a 300 ms round trip) the requests become the limit. There, Ben Dyson found that
  cesium-native's curl accessor holds a worker thread for each request in flight, so raising *Concurrent
  Requests* past the number of worker threads adds no requests
  ([issue 6](https://github.com/jo-chemla/blender_ogc3dtiles/issues/6)). That case was not measured here.

## Reading a texture, by format

Time on the main thread for Blender to read one texture from memory and make its GPU texture
(`image.gl_load()`, 12 images each):

| Size | JPEG | PNG | Pixels in a TIFF without compression |
|---|---|---|---|
| 512 px | 1.7 ms | 5.7 ms | 0.7 ms |
| 1024 px | 6.7 ms | 21 ms | 1.8 ms |
| 2048 px | 23 ms | 76 ms | 7.9 ms |

The upload to the GPU is under 1.3 ms of each; the rest is decoding. So:

- **PNG is the slow one.** A tile with PNG textures is now handed over as the pixels cesium-native already
  decoded in a load thread, in a TIFF without compression.
- **KTX2** arrives decoded too, so its first draw is the fast column. The price is memory: 4 MB per
  1024 px texture kept with the tile, where a JPEG is 0.3 MB. Measured on a real tileset below.
- **JPEG** is handed over as the file: lightest in memory, 7 ms at the first draw. Handing JPEG over decoded
  as well was tried on the walk and showed no gain within the noise of the runs, at 14 times the memory.
- Blender's own texture size limit (Preferences > Viewport > Textures) does not help: the file is decoded
  whole first.

## KTX2, measured

On the Vestibolo of St Peter's (Iconem, meshopt and KTX2: BasisLZ textures of 1024 px and 2048 x 1024 px,
with mipmaps), 17 textures taken from its tiles, median per texture:

| Way of reading it | Where | Time |
|---|---|---|
| cesium-native, to RGBA pixels (what the add-on does) | load thread | 18 ms, every mip level |
| the same, wrapped in a TIFF without compression | load thread | 2.2 ms |
| Blender reads that TIFF at the first draw | main thread | 6.2 ms |
| cesium-native, to BC1 (DXT1), GPU-compressed | load thread | 7.0 ms |
| Blender reads that as a DDS file at the first draw | main thread | 6.8 ms |
| Blender 5.3's own KTX reader (its glTF importer's), from a file | main thread | 43 ms to decode, 7 ms to make the float image, 13 ms at the first draw |

Video memory, 48 of these textures loaded:

| As | Per texture |
|---|---|
| TIFF, RGBA pixels | 5.3 MB |
| DDS, BC1 compressed | 5.3 MB |
| Float image (Blender's KTX reader) | 16 MB |

So in Blender a texture takes the same video memory whatever the file it came from: Blender 5.3 decodes a
DDS too and uploads plain RGBA pixels with their mipmaps (5.3 MB for 1024 px). A JPEG takes the same once
drawn. KTX2 saves download size, not video memory; Blender's own reader takes three times more (float
pixels) and does all its work on the main thread.

The test also found that a KTX2 texture with mipmaps comes out of cesium-native with every level in one
buffer, which the add-on refused: such tiles showed without texture. The add-on now takes the first level.

## Raster overlay images

An overlay tile used to become a Blender image on the main thread through float pixels, `foreach_set` and
`pack()`, which encodes a PNG. It is now made in the load thread as a TIFF without compression, as tile
textures are, and only packed on the main thread. Same pixels:

| Overlay tile | Before, main thread | Now, main thread | First draw |
|---|---|---|---|
| 256 px | 7.5 ms | 0.06 ms | 0.1 then 0.5 ms |
| 512 px | 31 ms | 0.17 ms | 0.2 then 1.0 ms |

## What has to run on the main thread

Blender's data (meshes, objects, materials, images) can only be created and changed from its main thread:
its Python API is not thread-safe and has no worker threads of its own. Web viewers are in the same position
for the scene: 3DTilesRendererJS parses tiles in workers, but adds them to the scene and uploads them to the GPU
on the page's main thread.

| Where | What |
|---|---|
| cesium-native's worker threads | Requests, glTF parsing, Draco and meshopt, KTX2 transcoding |
| The add-on's load thread | Mesh arrays ready to copy, TIFF wrapping of decoded textures and overlay images |
| Main thread, the add-on | Tile selection (cesium-native's view update), then for each tile: mesh, object, material from the template, image packed |
| Main thread, Blender | Updating the scene for the new objects, and at a tile's first draw reading its texture and uploading it |

### How redraws are asked for

Nothing in the add-on draws by itself: it asks Blender to redraw, and Blender redraws when it is asked or when
the view moves.

1. The streaming loop is a modal operator on a 50 ms timer. Each step builds the tiles that came in (within a
   time budget), then decides what to ask for.
2. When tiles were built or hidden, it asks the 3D views to redraw, at most every 0.5 s while the view is
   still. While you navigate, Blender redraws at every move anyway.
3. When nothing changed but the status line (counts of tiles), only the sidebar is redrawn.
4. When nothing changed at all, nothing is asked for. Until this version the sidebar was redrawn at every
   step, 20 times a second. Measured with nothing moving (a stream of 56 tiles loaded, the 3D Tiles tab
   open): Blender used 79 % of one core with those redraws and 56 % without.
5. Objects and materials are not batched by hand: they go into the scene as they are built, and Blender
   takes everything a step added in its next update and redraw.

While a render runs (F12, Ctrl+F12), the loop does not step at all: the render's own wait for tiles streams
for the frame, and nothing view-dependent is written while Cycles or EEVEE reads the scene.

### One tile, measured

A tile of 20,000 triangles with a 1024 px JPEG, built 40 times in a window (Blender 5.3, Material Preview),
four ways:

| Way | Build | First redraw | Every later redraw |
|---|---|---|---|
| Today: new mesh, object, material copy, image | 8.7 to 8.9 ms | 0.8 ms | 0.5 ms |
| A pool: meshes, objects, materials, images reused; a tile that goes is hidden | 8.3 to 8.4 ms | 0.7 ms | 0.5 ms |
| A pool, with pixels already decoded instead of the JPEG file | 9.4 to 10 ms | 0.7 to 1.2 ms | 1 ms |
| The `gpu` module: a batch and a texture per tile, no Blender data | 2.8 ms | 4 ms | 1.5 to 2.7 ms |

Of the 8.7 ms, the mesh was 4.5 ms (in a background Blender): the 60,000 face corners took 2.6 ms to create and
fill, the faces 0.9 ms, the edges and the update 0.6 ms. The rest is the material copy, the image and the
object. (Edges computed beforehand in a load thread first measured slower, 5.2 then 13 ms: those tests handed
them over as numpy `int32`, the slow path below. Handed over right, they are now computed there; see
[Moved to the load threads](#moved-to-the-load-threads).)

The 2.6 ms of the face corners were a slow path, now gone (30 November):

### Integer arrays on Windows

`foreach_set` copies a numpy array into a mesh at once when it recognises its buffer format, and otherwise reads it
one element at a time. On Windows numpy's `int32` reports itself as a C `long` (format `l`), which Blender does
not take for its 32-bit integers (`i`); floats were never affected. Writing the 60,000 corner indices of a 20,000
triangle tile, Blender 5.3, numpy 2.3:

| Array handed over | Time |
|---|---|
| numpy `int32` | 2.47 ms |
| numpy `intc`, or `int32` viewed as `intc` | 0.008 ms |
| A Python list of the same numbers | 1.57 ms |

The add-on now hands every integer array over as `intc` (`io.c_buf`): corner indices, material indices,
feature ids and integer properties, and the arrays it reads back. The mesh of that 20,000 triangle tile, built
by `build_tile_from_payload`: 5.4 to 6.0 ms before, 3.2 to 3.4 ms after. Linux and macOS were not affected.

The same check makes **unsigned** properties want format `I`, on every platform: a property declared
`PROP_UNSIGNED` in Blender's RNA only takes the fast path from `np.uintc`. `polygons.loop_start` (the index of
each face's first corner) is one; `edges.vertices`, `loops.vertex_index` and `loop_triangles.vertices` too.
Same 20,000 triangles:

| Property | Signed `i` or `l` | Unsigned `I` |
|---|---|---|
| `polygons.loop_start`, written | 0.90 ms | 0.006 ms |
| `edges.vertices`, read | 2.9 ms | 0.007 ms |
| `loops.vertex_index`, read | 4.9 ms | 1.8 ms |
| `loop_triangles.vertices`, read | 7.1 ms | 2.1 ms |

The add-on uses `np.uintc` for those (`loop_start` at each build, the triangles read for terrain blending, color
correction and phases). Blender's `foreach_compat_buffer` (`bpy_rna.cc`) compares the format letter alone; its
array-property path (`foreach_set` on an array such as image pixels) already accepts `l` when it is 4 bytes.

## A tile's build, step by step

Each step of `build_tile_from_payload` timed in a window (Blender 5.3, Material Preview, Max SSE 8), the view
stepping closer every 40 s; `io.BUILD_PROFILE` keeps them when set to a list. When it is not set each step
costs one call to an empty function, under a microsecond per tile. The table below is from the morning of
30 November; what changed since is in [Moved to the load threads](#moved-to-the-load-threads). Means in ms
per tile:

| Step | Google, Rome (3,520 tiles, 2,750 triangles) | San Pietro interior mesh (230 tiles, 8,600 triangles) | Geghard, Sacré-Cœur points (32 and 49 tiles, 5,000 points) |
|---|---|---|---|
| Positions, corners, faces, material index, UVs | 0.34 | 0.46 | 0.13 to 0.15 |
| Edges and update | 0.24 | 0.88 | 0.01 |
| Checks of the arrays | 0.29 | 0.29 | 0.08 |
| Normals | 0.12 | 0.58 | |
| Material (copy of the template, its image) | 1.11 | 0.87 | 1.0 (no template for points) |
| Image | 1.61 | 0.52 | |
| Object, link, matrix | 0.14 | 0.14 | 0.11 to 0.13 |
| Point modifier | | | 0.76 to 1.17 (median 0.1) |
| Scene settings (hooks, X-ray) | 0.09 | 0.16 | 0.69 to 0.75 |
| Hide | 0.45 | 0.09 | 0.05 |
| **Whole build** | **4.4** | **4.0** | **3.0 to 3.4** |

The mesh is now the smaller part on Google tiles: their image and material are two thirds of the build, and
both grow as the scene fills. Per tile, from the first view to the closest: image 0.95 to 2.26 ms, material
0.74 to 1.47 ms.

That growth is Blender walking every material of the file. With 3,000 materials in the file, against none
(background Blender, the bare calls):

| Call | Empty file | 3,000 materials |
|---|---|---|
| `image.source = "FILE"` | 0.002 ms | 0.48 ms |
| `image.alpha_mode = ...` | 0.001 ms | 0.28 ms |
| Image Texture node `.image = ...` | 0.02 ms | 0.23 ms |

With 3,000 images, objects or meshes instead the calls stay flat; with tile materials holding real nodes they
cost more (1.7 ms for an image made the add-on's way). The add-on no longer writes `alpha_mode` for a JPEG or an
opaque TIFF (no alpha to read), nor a colour space an overlay image already has. `bpy.data.images.load`
does not walk the materials: the load thread now writes each texture to a file for it (below).

Other leads measured and dropped:

- **A shorter switch interval** for Python's lock (0.5 ms instead of 5): the main thread waited less for the
  load threads, but the whole build was slower.
- **Solid shading while the view moves:** with 1,017 tiles a Material Preview frame took 146 ms and a Solid one
  with Texture colour 74 ms, but the first Material Preview frame after switching back took 2 s.
- **Hiding a tile before it is linked** only moved the cost to the link.

Gaussian splats (San Pietro interior, SPZ) were not measured: the window stopped advancing a second after the
first tiles, twice, in this test.

What that says about the ways out:

- **A pool saves about 5 %.** Reusing the datablocks avoids little: the cost is in filling the mesh, and a
  reused mesh is cleared and filled again unless it already has exactly the tile's number of corners and
  faces. Ben Dyson's fork measures its own build at 0.3 to 1 ms per tile and the whole main-thread time per
  tile 0 to 30 % lower ([issue 6](https://github.com/jo-chemla/blender_ogc3dtiles/issues/6)); the per-object
  update and draw remain in both.
- **Decoded pixels instead of a JPEG** cost more: writing 1024 × 1024 float pixels into an image is slower
  than packing the file, and the image takes four times the memory, which made every redraw slower. Pixels
  handed over as a TIFF without compression (as the add-on does for PNG and KTX2) are another matter: Blender
  reads them in 1.8 ms at the first draw against 6.7 ms for a JPEG, for four times the memory.
- **The `gpu` module** builds a tile in a third of the time, but each tile is then drawn by Python at every
  redraw: with a thousand tiles that is seconds per frame. Such tiles would also exist only in the viewport:
  renders, modifiers and node settings would need real objects. Not pursued: it stays a possible viewport
  mode for point clouds, on the [roadmap](/dev/roadmap).
- **Fewer, larger objects** (merging sibling tiles) was not tried: it would cut the per-object cost of the
  update and draw, at the price of rebuilding a merged mesh whenever one of its tiles changes.

## Moved to the load threads

Whatever a load thread can work out from the tile's arrays is no longer done on Blender's main thread
(30 November):

- **Edges.** The unique edges and each face corner's edge, handed over as `intc` arrays. Blender is not slow
  at this: its own edge pass is about seven times faster than numpy's. It is the thread that matters. Medians
  of 20 builds, background Blender:

  | Triangles | Blender's edges (main thread) | Edges handed over (main thread) | numpy (load thread) |
  |---|---|---|---|
  | 4,802 | 0.21 ms | 0.009 ms | 1.0 ms |
  | 20,000 | 0.67 ms | 0.03 ms | 4.3 to 4.9 ms |
  | 79,202 | 2.3 to 2.4 ms | 0.14 ms | 18 to 20 ms |
  | 318,402 | 11.6 to 13.2 ms | 0.9 to 1.2 ms | 96 to 110 ms |

  A plain `me.update()` on a mesh without edges computes them as well, as `calc_edges=True` does. The same
  edges as Blender's.
- **Sharp edges** of tiles without normals (the skirts, see `SKIRT_SHARP_DEG`): an edge whose two faces meet
  at more than 50 degrees, or that more than two faces share. The same edges as `set_sharp_from_angle`, which
  took 0.9 ms on 20,000 triangles.
- **The checks** (indices in range, coordinates finite) and **unit normals**.
- **Textures as files.** `bpy.data.images.load` does not walk every material as a `source` write does, but it
  needs a file, and Windows Defender scans a fresh one when it is first opened. Loaded right after it was
  written, a 40 kB JPEG took 10.4 ms; 50 ms later, 1.3 to 1.8 ms with its decoding, whatever its extension.
  The load thread writes each JPEG and PNG to a file; the build loads it once it is 0.1 s old (most tiles wait
  longer in the build queue) and packs it, else makes the image from the bytes as before. No antivirus
  exclusion is needed. Files go once Blender has packed them; the folder is named like the streams' own, and
  removed with them after the session ends. In a window over Rome, 93% of the textures came from files after
  50 s (1,627 of 1,744).

Point tiles coloured by their own vertex colours now have a material template too: material 0.70 → 0.24 ms,
scene settings 0.43 → 0.06 ms (the clip nodes come with the copy), and no `validate()` on a mesh without
faces. A whole point tile: 1.9 → 1.1 ms (30,000 points, background Blender).

Google over Rome, the same walk (3000, 1200 then 400 m, 40 s each), old and new code alternated, in ms per
tile:

| Run | Tiles | Mesh (arrays, edges, checks, normals) | Material and image | Object, hooks, hide | Whole build |
|---|---|---|---|---|---|
| Before, 1 | 2,705 | 1.58 | 3.60 | 0.94 | 6.12 |
| After, 1 | 2,935 | 0.65 | 3.17 | 0.92 | 4.74 |
| Before, 2 | 2,936 | 2.02 | 3.35 | 0.86 | 6.23 |
| After, 2 | 3,319 | 0.60 | 2.92 | 0.89 | 4.41 |

Material and image depend on how many materials the file holds when the tile is built: that is most of the
run-to-run spread of earlier measurements (one run builds more of its tiles into a fuller file than another).

| Materials in the file | Before | After |
|---|---|---|
| Under 500 | 0.74 to 0.96 | 0.88 to 1.33 |
| 500 to 1,000 | 2.39 to 2.85 | 2.52 to 3.17 |
| 1,000 to 1,500 | 3.65 to 4.27 | 3.10 to 3.57 |
| 1,500 to 2,500 | 5.10 to 5.95 | 3.66 to 3.80 |

A tile's material and image go when the tile is unloaded: the count follows the tiles loaded (about 1,100 on
average here), there is nothing left over to clean up. Only fewer loaded tiles (a smaller cesium-native
cache) would lower it.

## Blender's update after each batch of tiles

The build is not the main thread's largest cost any more. After each tick that adds, shows or hides a tile,
Blender updates its dependency graph before the next redraw, and that update rebuilds its relations for the
whole scene. Google over Rome, the same walk, 120 s in a window (handlers on `depsgraph_update_pre` / `post`):

| Main thread, 120 s | Time |
|---|---|
| Tile builds (2,542 tiles) | 13.9 s |
| Blender's updates (393) | 26.7 s |

| Objects in the file | Median update |
|---|---|
| Under 500 | 2.3 ms |
| 500 to 1,000 | 65 ms |
| 1,000 to 2,000 | 118 ms |

Measured alone (background Blender, an object per mesh, as tiles), the update after one change costs about
the same whether one or ten tiles changed, and grows with the objects shown:

| Objects shown | Add an object | Hide or show one | New geometry on one mesh |
|---|---|---|---|
| 300 | 14 ms | 11 ms | 2.2 ms |
| 1,000 | 66 ms | 58 ms | 11 ms |
| 2,000 | 107 ms | 120 ms | 26 ms |

- Hidden objects add little: 1,000 shown and 1,000 hidden cost about what 1,000 shown do, whether hidden
  one by one, in a hidden collection or in an excluded one.
- Creating any datablock costs the full update, even an object not linked to the scene (56 ms at 1,000).
  Building tiles unlinked and linking them later in a batch saves nothing.
- Writing new arrays into an existing mesh costs only the geometry update (11 ms at 1,000): the reason for
  pooled meshes, as in Ben Dyson's fork.
- Objects sharing one mesh cost a fifth as much (11 ms at 1,000).
- Tiles removed earlier leave nothing behind: after 6,000 objects made and deleted, 1,000 cost the same.

A tile's build no longer calls `select_set(False)` (a new object is not selected; the call resynced the view
layer) and writes the hide flags only when the tile is built hidden.

## Tile materials from a template

The first textured tile of a tileset gets its material built node by node and dressed by every setting
that is on (clip, color correction, terrain blending). A copy of it is kept. Each later tile starts from a
copy of that copy (0.2 ms) and takes its own image. The settings still run on it and find their nodes in
place. Points, splats, voxels, tiles with metadata, and scenes with Shared shader nodes, X-ray or Shadeless
are built the long way, and so is every tile when *Tile materials from a template* is off (LOD / Streaming >
Viewport Performance; also in Preferences > Developer).

Materials are not compared node by node. A template is filed under a key: the tileset, every checkbox and
mode of the panel (one hash, read at most four times a second), whether the material is double-sided and
whether it is unlit. A tile whose key has a template starts from it; any change to a checkbox or a mode gives
a new key, so the next tile is built the long way and becomes the new template.

Several textures: besides the base colour, a glTF material's normal map (with its scale), metallic-roughness
map (with its factors) and emissive map (with its factor) are wired too; photogrammetry tiles usually have only
the base colour. The template key includes which of these maps a material has, so tiles with the same texture
set share a template, and each copy takes its own images and factors. Tested on a generated tileset of four
tiles with all four maps: one template, four copies, each with its own maps and factors. Occlusion maps are
not used (the Principled BSDF has no input for them). A tile with several primitives gets one material per
primitive, each from its template.

## Lighter tiles or Instant switches

See [Tile materials](/features/lod-streaming#tile-materials-lighter-tiles-or-instant-switches) for the
table. In short: Instant switches costs 3 ms per tile built the long way, and makes ticking Color
correction or Terrain blending on a loaded view take under a second instead of 5 to 13 s.

## What did not help

- Hiding the Outliner, the Properties editor and the Timeline: 162 to 165 redraws per 30 s against 151.
- Blender's texture size limit at 512 or 256 px: 192 to 197 against 160 to 220.
- Mesh arrays written as attributes: 1 ms per tile at the size of real tiles (it is 10 ms at 33,000
  triangles).

## Not explained yet

Over 20 minutes of the walk the viewport slows from about 150 to 100 redraws per 30 s, with Blender at
6.9 GB of memory and 3.3 GB of video memory. Datablock counts stay level. It was measured before the
changes of this page and not again since.
