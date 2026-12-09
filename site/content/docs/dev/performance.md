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

- **A pool saves about 5 % of the build of that one tile.** What it saves is Blender's update after the
  step: see [A tile pool, the eye, and longer steps](#a-tile-pool-the-eye-and-longer-steps). In the build,
  reusing the datablocks avoids little: the cost is in filling the mesh, and a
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
  pooled meshes, as in Ben Dyson's fork, and now here (next section).
- Objects sharing one mesh cost a fifth as much (11 ms at 1,000).
- Tiles removed earlier leave nothing behind: after 6,000 objects made and deleted, 1,000 cost the same.

A tile's build no longer calls `select_set(False)` (a new object is not selected; the call resynced the view
layer) and writes the hide flags only when the tile is built hidden.

## A tile pool, the eye, and longer steps

Measured the evening of 30 November, on the same walk over Rome (Google, 3000, 1200 then 400 m, 40 s each,
Material Preview). Where the main thread's 120 s go, the code as the sections above describe it and the new
code alternated, two runs each, and a third run of the new code as it was committed:

| Main thread, 120 s | Before | After |
|---|---|---|
| Tiles built | 4,082 and 4,031 | 5,346, 5,499 and 5,091 |
| Streaming steps | 33.1 and 32.9 s | 24.9, 25.7 and 23.4 s |
| of which tile builds | 13.8 and 13.5 s | 9.1, 9.3 and 9.3 s |
| One tile's build, median (p90) | 2.83 (5.72) and 3.04 (5.71) ms | 0.40 (0.78), 0.40 (0.77) and 0.43 (0.78) ms |
| One tile's build, mean | 3.37 and 3.36 ms | 1.71, 1.69 and 1.83 ms, pool objects included |
| Blender's updates | 38.0 and 37.1 s | 27.0, 28.0 and 26.5 s |
| One update, median (p90) | 95 (160) and 100 (149) ms | 50 (173), 51 (157) and 44 (79) ms |
| The rest: redraws | 49.2 and 50.4 s | 68.8, 67.8 and 70.9 s |
| Tiles shown at the end of each view | 1,113 / 1,430 / 1,488 and 1,160 / 1,394 / 1,460 | 1,707 / 1,974 / 1,709, 1,788 / 1,974 / 1,781 and 1,437 / 1,823 / 1,789 |
| 1,000 tiles shown after | 35.0 and 33.1 s | 23.8, 23.4 and 30.5 s |

Runs of the afternoon built 2,700 to 3,100 tiles with the same old code: the disk cache was colder and two
other Blender windows were open. Only runs taken one after the other compare.

The same walk with the view turning all along (20 degrees a second, so the small navigation budget applies):

| View turning, 120 s | Before | After |
|---|---|---|
| Tiles built | 2,311 and 2,529 | 5,073 and 5,466 |
| Blender's updates, median (p90) | 48 (59) and 42 (56) ms | 30 (47) and 30 (47) ms |
| Tiles shown at the end of each view | 434 / 573 / 476 and 383 / 520 / 500 | 703 / 1,103 / 819 and 764 / 1,139 / 809 |
| From one step to the next, median, views 2 and 3 | 120 / 144 and 120 / 153 ms | 167 / 149 and 130 / 151 ms |

Twice the tiles at about the same pace of steps, each redraw drawing up to twice as many tiles.

### What Blender rebuilds, and what it does not

The update after a streaming step is slow when Blender builds the relations of its dependency graph again,
for the whole scene. With 1,000 textured tiles shown, in a window, the update after one change (medians):

| Change | Update |
|---|---|
| A new tile: object, mesh, material, image | 91 ms |
| A tile deleted | 75 ms |
| `hide_viewport` written on one tile (`hide_render`: the same, in a background run) | 113 ms |
| An Image Texture node given another image | 49 ms (background Blender) |
| The eye of the outliner, `Object.hide_set`, on one tile or on ten | 10 ms |
| An existing mesh cleared and filled again, its image's packed bytes replaced, shown by the eye | 28 ms |
| An object moved | 4 ms (background Blender) |

New datablocks that nothing uses cost nothing by themselves (0.5 ms for a mesh, an image, a material copy or
an Empty): the rebuild comes from linking an object, parenting it, putting a material on a mesh or an image
in a material.

- **Tiles are hidden by the eye.** A mesh tile without modifiers is hidden with `hide_set`, on every view
  layer of the scene. Objects with modifiers (points, splats, shared geometry nodes) keep `hide_viewport`:
  hidden by the eye they stay evaluated, and their nodes follow the view. Renders do not look at the eye, so
  `hide_render` still follows each tile, but late: the changes are kept and written together when a step
  rebuilds the relations anyway, after one second without a change, five seconds after the oldest change
  kept, before a save, before a render started from the main thread, at Stop, and at once while a render
  waits for its tiles. An F12 pressed while tiles still change, with the render's wait for tiles off, can see
  flags up to five seconds old (F12 runs its handlers on the render thread, where nothing can be written).
  Alt+H shows every object hidden by the eye: the stream hides its tiles again within two seconds, and at
  Stop and before a save the tiles hidden by the eye get *Disable in Viewports* back (one rebuild), since no
  stream is there to undo Alt+H.
- **A tile pool.** A plain textured mesh tile (materials from templates, one image each, up to four
  materials: 29 % of Google's tiles over Rome have two) is written into a pool object: an empty mesh, copies
  of the templates each with an image of its own, linked, parented and hidden, made a batch at a time (32 to
  128, one rebuild for the batch). The tile's texture goes into the pool image as new packed bytes
  (`pack(data=...)`, `buffers_free()`): no node is touched. A tile cesium-native unloads gives its object
  back when its materials have the nodes and links they were built with and it has no modifier; else it is
  deleted as before. Over Rome 5,482 of 5,499 tiles came from the pool, a quarter of them from objects given
  back. A step that only takes pool objects is followed by a 47 ms update (median, 2,000 to 2,700 objects
  in the file), one that rebuilds the relations by a 227 ms one: 49 of 327 steps in one run.
- Not from the pool: splats, voxels, tiles with metadata or extra maps, and tilesets with *Shared geometry
  nodes*. Tiles under a dataset's Empty, tiles without a texture, tiles with raster overlays, point tiles and
  clipped tiles were not either at first; they are now ([below](#each-kind-of-tile), and
  [further](#point-tiles-and-clipped-tiles-from-the-pool)). Any change of a checkbox or a mode of the panel deletes the waiting pool
  objects, as it starts a new material template. *Preferences > Developer > Tile pool* turns the pool and the
  eye off.
- A tile from the pool is named `tile 12`, not after its file: renaming an object costs 0.22 ms with 2,500
  objects (Blender puts it back in its sorted list). Its `tile_url` property says which tile it is.

### Longer steps while idle

Each step that changes tiles is followed by Blender's update and by a redraw: 50 and 150 ms here, whatever
the step built. A step limited to 48 ms of building leaves most of the time to them. While no click, wheel
or key event has come for half a second (mouse motion counted too at first, see
[below](#mouse-motion-and-the-longer-steps)) and the view is at rest, a step now builds for as long as Blender took
after the last ones, up to five times the *Imports / tick* budget (*Longer steps while idle*, Viewport
Performance). Each change alone, one run each, against 4,031 to 4,082 tiles before:

| | Tiles built | Blender's updates | Shown at the end of each view |
|---|---|---|---|
| Longer steps only | 4,640 | 36.3 s | 1,439 / 1,623 / 1,574 |
| Pool and eye only | 5,080 | 41.2 s | 1,414 / 1,769 / 1,776 |
| Both | 5,091 to 5,499 | 26.5 to 28.0 s | 1,437 to 1,788 / 1,823 to 1,974 / 1,709 to 1,789 |

With short steps the pool is filled in small batches, each one a rebuild: the two work together.

### Each call of a tile's build

Medians in ms per tile over Rome, with 1,700 to 2,700 objects in the file. *Before*: a new object, a template
copy and a new image per tile. *Now*: a tile from the pool.

| Call | Before | Now | Does this tile need it? |
|---|---|---|---|
| `meshes.new`, positions | 0.21 | 0.04 | The positions, yes. The mesh is the pool object's. |
| Corners, faces, material index and smooth, UVs, edges and update, sharp edges | 0.16 | 0.15 | Yes: the tile's own arrays, already worked out in the load thread. |
| Material: template copy, its image, onto the mesh | 1.59 | 0.002 | Once per pool object, not per tile (below). |
| Image: `images.load` and pack | 0.55 | 0.03 | Only its bytes: packed into the pool image. |
| `objects.new` | 0.05 | 0.002 | Once per pool object. |
| `tile_url` and the single-object mark | 0.004 | 0.002 | Yes. |
| Features and tile metadata as JSON | 0.006 | 0.003 | Only for a tile that has them: here the cost is the lookup. |
| `coll.objects.link` | 0.015 | none | Once per pool object. |
| `parent` | 0.006 | none | Once per pool object. |
| `matrix_parent_inverse` | 0.006 | none | Never: Blender resets it when it sets a parent. Removed. |
| `matrix_world` | 0.05 | 0.03 | Yes. |
| Relight loop | 0.003 | 0.002 | Only with Shared shader nodes: one test otherwise. |
| Tile hooks (clip, back faces, geometry, clip volumes) | 0.05 | 0.035 | Checks that find their nodes in place; the clip volumes version must be checked. Back-face flags are written only when they change. |
| X-ray | 0.005 | 0.004 | One test. |
| Hide | 0.16 | 0.03 | A pool object waits hidden: nothing to write. |
| Root and collection by name | 0.009 | 0.009 | Yes, kept. |
| Tile matrix | 0.06 | 0.03 | Yes. The scene's ENU matrix is kept instead of worked out per tile. |
| ECEF matrix for globe navigation | 0.07 | 0.004 | It was solved back out of the scene matrix; it is the factor that made it. |
| Dataset Empty | 0.011 | 0.006 | Only in a tileset of tilesets. |
| `color_correct.new_tile` | 0.21 | none | Not for a pool tile: its materials were dressed by this call already. |
| `blend.new_tile` | 0.11 | none | The same. |
| `set_tile_info` | 0.06 | 0.014 | Yes; it no longer looks the object up by name. |
| `keep_templates` | 0.05 | 0.006 | One test per material; the same. |
| **Whole tile, with the calls around the build** | **4.3 mean** | **0.47 median, 2.0 mean** | |

Around the tiles, per call:

| Call | Before | Now | |
|---|---|---|---|
| `remove_tiles` | 774 and 903 ms for about 900 tiles | 149 and 158 ms for about 700 | It looked each data name up in meshes, volumes, materials and images, and Blender finds a name by going through the list. The data is now reached from the objects. Tiles given back to the pool never get there. |
| `set_tile_visible` | 0.15 ms | 0.125 ms | The eye, and the object remembered by name (`io.tile_object`). Each `hide_set` has Blender sync the view layer again: most of what is left. |
| A pool object made | | 1.46 ms | Material copies 0.31, images into the materials 0.71 (Blender walks every node tree), materials onto the mesh 0.14, mesh and images 0.17, object, link and parent 0.05, hide 0.08. Once per object: a quarter of the tiles reuse one. |
| cesium-native's selection (`update_view_group`) | 3.5 ms per step | 3.5 ms | |
| cesium-native inside `load_tiles`, the builds taken out | 22 ms per step | 18 ms | Not the add-on's code: 1.4 ms per tile, likely the main thread waiting for Python's lock, which the load threads hold while they prepare tiles. Not reduced. |

### Tried, did not help

- **Edges from one plain sort** in the load thread (edge and corner in one integer): the sort alone is four
  times faster on faces in random order (0.99 against 3.95 ms for 20,000 triangles), but it is a third of
  the function, and on a grid in order the whole took 3.24 ms against 3.01. Not kept. Blender's own edge
  pass stays about five times faster than numpy's (0.67 ms for 20,000 triangles): the load-thread edges
  cost more in total, and win only because that time is not the main thread's.
- **More requests at once**: 40 instead of 20 built 5,788 tiles against 5,196 to 5,499, within what two
  runs differ by, in fewer and longer steps. **40 worker threads** with them: 5,673. **8 worker threads**:
  5,365. The main thread is still the limit; the defaults stay.
- **Pool images loaded from a one-pixel file**: 0.78 ms per pool object for its mesh and images (Windows
  opens the file anew each time). Copies of a first image: 0.17 ms.
- **Renaming a pool object after its tile**: 0.22 ms per tile, the largest step of a pooled build.

### What is left

Per tile built over Rome, the main thread now spends about 22 ms: 12 in redraws, 5 in Blender's updates, 2 in
the build (1.2 of it making pool objects), 1.4 inside cesium-native and the rest in selection and visibility.

The leads this list held were each measured next, in the section below: fewer and larger steps to cut the
redraws (the redraw turned out to cost per tile shown, not per step), parking the tiles hidden for long, the
image tag after a swap, raster overlay images, pooling point tiles.

## The other kinds of tiles, and what a redraw costs

Measured in the night of 1 December, the code of the section above (*before*) and the new code (*after*)
alternated, one run at a time, Blender 5.3. Two other applications each kept one of the machine's 20 logical
cores busy all night, for the old runs and the new ones alike: compare the columns of a table, not these
figures with the tables above.

### Each kind of tile

One run each unless two figures are given, 50 to 75 s per run, Material Preview. *Steps*: the main thread's
time in the streaming loop; *update*: Blender's own update after a step that changed something, median.

| Tiles | | Built | One tile's build, median | Steps | Update | Shown at the end of each view |
|---|---|---|---|---|---|---|
| Terrain with an imagery overlay (Cesium World Terrain, 30, 10 then 3 km) | before | 2,361 | 8.33 ms | 43.0 s | 134 ms | 664 / 501 / 439, still loading |
| | after | 3,749 | 0.52 ms | 21.7 s | 36 ms | 1,283 / 804 / 835, loaded |
| Google 3D Tiles with an imagery overlay (Rome, 3000 then 1200 m) | before | 1,785 | 0.57 ms, and 3.0 ms per raster attached | 28.7 s | 99 ms | 708 / 784 |
| | after | 2,370 | 0.64 ms, and 0.9 ms per raster | 21.7 s | 40 ms | 853 / 1,163 |
| Gaussian splats (a church interior, SPZ, 50,000 splats per tile) | before | 969 | 9.09 ms | 10.7 s | 26 ms | 235 / 215 / 194 |
| | after | 975 | 2.23 ms | 3.4 s | 18 ms | the same: the splats' own redraw, 0.55 to 0.6 s, is the limit |
| Clipping that cuts the geometry (Google, a box added while it streams) | before | 1,518 | 7.86 ms | 19.0 s | 51 ms | 202 / 819 |
| | after | 1,692 | 3.43 ms | 13.3 s | 56 ms | 202 / 971 |
| A tileset of tilesets with dataset Empties (30 datasets in view; meshes and points) | before | 1,388 and 1,534 | 3.51 and 2.98 ms | 7.7 and 7.3 s | 35 and 50 ms | 233 / 399 / 473 and 665 |
| | after | 1,471 | 2.07 ms | 7.1 s | 38 ms | 233 / 399 / 576 |
| A point cloud (a temple, 27,000 points per tile) | before | 320 | 1.29 ms | 1.7 s | 6 ms | 32 / 140 / 256 |
| | after | 320 | 1.06 ms | 1.6 s | 6 ms | the same: 320 tiles in all, drawing them is the cost |

What changed for each:

- **Raster overlays: slots.** Attaching a raster to a tile made five nodes in its material the first time and
  wrote the raster's image into its Image Texture node each time: 3.0 ms per raster over Rome (4.6 ms on
  terrain), each one also a rebuild of Blender's relations, and a tile with overlay nodes could not go back to
  the pool. A tileset's overlays are now slots: the nodes of each are in the material template, with an image of
  the material's own, transparent until a raster comes. A raster is attached by packing its bytes into that
  image and writing the mapping (0.9 ms, the two mapping writes; no rebuild), detached by packing one
  transparent pixel. cesium-native's rasters are no longer Blender images at all (1.0 ms each: an image made
  from bytes has its `source` written, which walks every material): their bytes are kept, and an image is made
  only for the uses that need one (a clip mask, a tile built the long way). Opacity, order, Match Colors, Scatter
  and Water read the same nodes as before. The price is memory: a raster shown on four tiles is four packed
  copies of its bytes, where it was one image.
- **Tiles without a texture** (terrain, plain colours) have a material template and come from the pool like
  textured ones; their base colour is written on the copy when it differs.
- **Splats**: their material was built node by node for every tile (1.9 ms, and 1.7 ms more in the hooks and the
  colour group): they have a template now. Their attributes (the harmonics' DC term from the colours, rotation
  and scale as single precision) are worked out in the load thread: 4.0 ms on the main thread before, 0.6 ms.
- **Clipping**: a template made before the clip volumes reached the tileset's root had every later tile add the
  volume nodes itself, 3.4 ms per material. The templates are made again when the clip configuration changes.
  What is left of a clipped tile's build is its Geometry Nodes modifier, which also keeps it out of the pool.
- **Datasets of an aggregate**: a tile that moves under its dataset's Empty could not come from the pool (the
  move is a new parent and a new collection: a rebuild). Each dataset now has a small pool of its own, under its
  Empty and in its collection, made 8 objects at a time with 24 waiting at most: with batches of 32, 660
  objects waited for 870 tiles and Blender's update took 85 ms. The build is a third shorter and as many tiles
  are built: the run differs by more from one time to the next (1,388 and 1,534 with the same code) than the
  change is worth, and the main thread is not the limit there (7 s of steps in 75 s).
- **Points**: 1.1 to 1.3 ms per tile. They were not pooled then (hidden by the eye their Geometry Nodes
  follow the view, and with `hide_viewport` each show or hide is a rebuild whatever the object came from);
  they are since, see [below](#point-tiles-and-clipped-tiles-from-the-pool).

### Undo, F12, Render Converged

- **Ctrl+Z while a stream runs stopped it for good**, with *Undo Steps* above 0 (the preference is 32 by
  default): an undo gives the file new objects, the streaming loop kept the Scene it was started with, and every
  step then failed with "StructRNA of type Scene has been removed". The loop now looks the scene up, and after
  an undo or a redo puts its tiles back as it has them: a tile the undo took away is built again from what
  cesium-native still holds of it (no download), a tile the undo brought back is deleted, visibility is
  written again; the pool is emptied. Tested with a real Ctrl+Z ten seconds after an undo step, twice: 507 of
  995 tiles gone after the first, all back at the next step, no record without its object at the end. A tileset
  with raster overlays starts again instead (its rasters are gone with the undo). An undo to before *Start* no
  longer stops the stream either.
- **F12** during a stream: rendered after its wait for tiles (12 to 15 s), every tile shown and none twice. The
  render switches *Stream for* to the camera while it waits, which counted as a changed setting: the pool was
  emptied and the 812 tiles unloaded during that run were deleted instead of given back. *Stream for* no
  longer starts a new template: 927 given back, 3 deleted.
- **Render Converged**: two frames rendered, tiles and render flags right.

### What a redraw costs: per tile shown, not per step

The redraw after a step, by the number of tiles the step showed or hid (medians, ms; Rome, 4K viewport):

| Tiles shown or hidden in the step | 0 | 1 to 9 | 10 to 24 | 25 to 49 | 50 to 99 | 100 and more |
|---|---|---|---|---|---|---|
| Material Preview, *Instant switches* (the default) | 49 to 64 | 100 to 129 | 170 to 215 | 295 to 356 | 520 to 626 | 900 to 1,200 |
| Material Preview, *Lighter tiles* | 39 | 64 | 76 | 103 | 193 | |
| Solid, *Color: Texture* | 28 | 28 | 62 | 92 | 174 | 220 |
| Solid | 20 | 22 | 22 | 33 | 41 | 57 |

About 6.5 ms per tile with *Instant switches*, 2 ms with *Lighter tiles* or in Solid with textures, 0.3 ms in
Solid. It is the tile's first draw: its texture (2 ms: Solid with textures pays it too) and, in Material
Preview, Blender working out the shader of a material it has not drawn yet. Switching EEVEE's shadows off, or
handing the textures over decoded, changed nothing. A material that comes back from the pool with another tile
is not worked out again: only objects made new pay it, about half of the tiles of the walk below.

In a small scene (800 tiles shown ten per step, 512 px textures), the first draw of a tile added per tile:

| Colour correction group in the material | New pool object | Recycled |
|---|---|---|
| None (*Lighter tiles*) | 1.07 ms | 0.71 ms |
| The group as it was: 33 nodes, a Math node per channel | 2.28 ms | 0.67 ms |
| The group with Vector Math: 17 nodes | 1.56 ms | |
| An empty group | 1.23 ms | |

The group is now made with Vector Math nodes, three channels at once. The rendered picture is the same to
the last bit (largest difference between the two, 0.0). Over Rome, *Lighter tiles* built 6,148 tiles in 120 s
with 1,000 shown after 19 s, against 5,340 to 5,580 and 27 s with *Instant switches*: when a scene needs no
colour correction, exposure or blending slider, *Lighter tiles* is the faster mode by more than any change
of this section.

### Fewer, larger steps

Since each step that changes a tile is followed by an update and a redraw, building the tiles of several steps
together looked like a saving. *Gather tiles for ms* (Viewport Performance) does it: tiles that finish loading
are queued, nothing changes in Blender (such a step takes a few ms and still asks cesium-native for the next
tiles), and every so often they are built, shown and hidden together. Over Rome, 120 s, one or two runs each:

| Gather | Tiles built | Steps that changed something | Tiles per step | Blender's updates | Redraw per step, median (p90) | Wait for the main thread, median / p90 |
|---|---|---|---|---|---|---|
| 0: every step | 5,482 | 424 | 14 | 30.6 s | 97 (313) ms | 149 / 456 ms |
| 250 ms | 5,386 | 293 | 18 | 24.8 s | 151 (374) ms | 156 / 519 ms |
| 400 ms | 5,191 and 5,490 | 217 and 219 | 20 | 21.1 and 22.3 s | 168 (561) and 182 (519) ms | 167 / 639 and 164 / 609 ms |
| 700 ms | 5,335 | 154 | 28 | 16.5 s | 226 (680) ms | 164 / 730 ms |

*Wait for the main thread*: how long a click, a hover or the start of an orbit arriving at a random moment
waits for the step, update and redraw in progress to end.

As many tiles, and longer waits: the updates do shrink (their part that does not depend on the tiles, 33 ms
per 1,000 objects, is paid less often), but the redraw grows by as much, since it costs per tile shown. In
Solid, where a redraw is cheap, gathering for 400 ms built fewer tiles (5,881 against 6,938). So gathering is
off by default with the view at rest (0), and stays as a setting.

While the view moves it is on, 150 ms, whatever the setting (one update per step is Ben Dyson's idea, from his
fork: [issue 6](https://github.com/jo-chemla/blender_ogc3dtiles/issues/6)): the steps are short then, each tile or two came
with its own update and redraw, and the view only shows the tiles between two redraws anyway. With the view
turning 20 degrees a second over Rome for 120 s:

| | Tiles built, four runs | Steps that changed something | Tiles per step | A step with its update and redraw, median (p90) | Wait for the main thread, median / p90 / p99 |
|---|---|---|---|---|---|
| Before | 3,572 to 4,370 | 732 to 930 | 4 to 6 | 96 to 128 (225 to 301) ms | 60 to 88 / 193 to 301 / 339 to 1,007 ms |
| After | 5,800 to 6,607 | 660 to 708 | 9 to 10 | 119 to 121 (282 to 296) ms | 66 to 71 / 248 to 265 / 535 to 762 ms |
| After, without the gathering (one run) | 3,895 | 1,026 | 5 | 94 (185) ms | 54 / 161 / 358 ms |

Half as many tiles again, and 1,000 tiles shown after 38 to 72 s where the old code did not reach 1,000 in
any of its four runs. The price is the cadence: the view is redrawn every 120 ms (median) either way, but the
slow tenth of the steps takes 290 ms where the old code took 225 to 300 and the new code without gathering
185. The 150 ms is the constant `GATHER_NAV_S` (ui); nothing in the panel sets it yet.

Asking for more tiles at once does build more, at the price of longer waits: 40 *Concurrent Requests* (and 40
worker threads) built 6,143 tiles against 5,191 to 5,490, and 5,684 against 5,048 to 5,071 with the old code,
with a wait of 292 ms (median) and 821 ms (p90) instead of 165 and 620. It stays at 20.

### Rome, the same walk

Google over Rome, 3000, 1200 then 400 m, 40 s each, alternated, two runs each of the finished code:

| Main thread, 120 s | Before | After |
|---|---|---|
| Tiles built | 4,992 and 5,137 | 5,339 and 5,575 |
| One tile's build, mean | 2.37 and 2.18 ms | 1.75 and 1.75 ms |
| Blender's update, median (p90) | 56 (141) and 55 (127) ms | 50 (217) and 50 (223) ms |
| Redraw per step, median (p90) | 120 (354) and 116 (324) ms | 112 (292) and 97 (278) ms |
| Wait for the main thread, median / p90 | 165 / 514 and 158 / 465 ms | 151 / 428 and 147 / 446 ms |
| Tiles shown at the end of each view | 1,567 / 1,767 / 1,678 and 1,551 / 1,845 / 1,714 | 1,570 / 1,910 / 1,799 and 1,596 / 1,976 / 1,916 |
| 1,000 tiles shown after | 27.1 and 27.4 s | 26.7 and 26.7 s |
| Tiles given back to the pool / deleted | 1,438 / 1,065 and 1,320 / 1,265 | 2,656 / 12 and 2,715 / 12 |

Seven to eight per cent more tiles: this walk was what the section above was tuned on, and what is left of it
is Blender's redraw and update. The update's slow tenth is longer (a step that parks pool objects or brings
them back rebuilds the relations); its total over the run is 31 to 33 s against 27 to 28. Two earlier pairs
of the same night, before the last changes: 4,773 and 5,167 before, 5,336 and 5,439 after.

Zooming in and out (3000, 600, 3000, 600 m, 30 s each): 5,484 tiles before, 5,992 and 6,228 after.

- **The pool keeps what it is given.** Up to 2,048 objects wait per pool key instead of 384, of which 192 in
  Blender's dependency graph; the others are parked with `hide_viewport` in a step that rebuilds the relations
  anyway, and come back a batch at a time, in one rebuild, instead of new ones being made (1.5 ms each).
- **Tiles hidden for 15 s are parked** the same way, and all come back together when one of them is shown
  again. On Google it changes nothing measurable (a third of the loaded tiles are hidden, few for long); on
  terrain, where every ancestor stays loaded, 1,500 of 3,400 tiles were parked.
- **No image tag after a texture swap**: the tile's mesh is written in the same step and Blender reads the
  image again when it draws it (checked on a screenshot, pooled tiles drawing the texture they were given):
  0.3 ms less per tile at its first draw.

### Removing tiles

`remove_tiles` took 150 ms per call for about 700 tiles. Taken apart in a file of 3,600 tiles, 700 of them
removed (in background mode, one run each, so with the update but no redraw):

| How | The call | Blender's update after it |
|---|---|---|
| `remove_tiles` as it is: objects, meshes, materials and images in one `batch_remove` | 1,296 ms | 254 ms |
| `batch_remove` alone, the names already found | 911 ms | 217 ms |
| Objects now, their data in a later step | 250 ms, then 503 ms | 150 ms, then 112 ms |
| 50 tiles at a time, 14 calls | 173 ms each, 2,428 ms in all | |
| The same tiles given back to the pool | 121 ms | 49 ms |

Nearly all of it is Blender's own: 0.33 ms per datablock removed (four per tile), each removal going through
what may still use it. Spreading the calls over steps costs more in total, and deleting the objects first only
moves the time. What works is not deleting: with the larger pool a tile that is unloaded is given back (0.09 ms
each, 119 ms for 1,250 tiles, no rebuild), and over Rome 12 tiles are deleted per run instead of 1,065 to
1,360. Tiles that cannot be pooled (points, clipped geometry, metadata) are still deleted, in one call.

### Mouse motion and the longer steps

The longer steps stopped at any event, a mouse move included. Measured over Rome with the mouse moving all
along (a move every 50 ms) and the view at rest:

| Mouse motion | Tiles built | A step, p90 / p99 | Wait when a click comes, median / p90 / p99 |
|---|---|---|---|
| counts as input | 4,954 | 88 / 210 ms | 133 / 433 / 770 ms |
| does not | 5,365 | 124 / 429 ms | 150 / 481 / 1,042 ms |

Most of the wait is Blender's update and redraw, which follow the short steps too: counting mouse motion took
17 ms off the median wait and cost 8 % of the tiles. Mouse motion no longer counts; a click, the wheel or a
key still brings the short steps back at once, and an orbit is a moving view, which has its own short steps.
The 1 % longest steps (0.4 to 0.8 s) were pool objects made 128 at a time inside a long step: a batch is now
96 at most, and half the step's worth.

### Tried, did not help

- **Gathering tiles with the view at rest**: above.
- **Parking hidden tiles on Google 3D Tiles**: 5,429 tiles without, 5,191 and 5,490 with.
- **EEVEE's shadows off**, **decoded textures**: the redraw per tile shown did not move (183 / 269 / 514 ms and
  178 / 341 / 516 ms for 10 to 24 / 25 to 49 / 50 to 99 tiles, against 191 to 213 / 287 to 328 / 478 to 522).
- **Deleting tiles a few at a time, or objects first**: above.
- **Pooling point tiles**: not done then; done since, [below](#point-tiles-and-clipped-tiles-from-the-pool).

### What is left

- The first draw of a tile in Material Preview, 6.5 ms with *Instant switches*: three times what the main
  thread spends building it. Half of it is the shader of a new material. A pool filled before the first view
  would not avoid it (the shader is worked out at the first draw, not when the material is made); compiling
  fewer distinct shaders would, which is Blender's side.
- Blender's update, 33 ms per 1,000 objects of the file whatever the step changed.
- The splats' redraw, 0.55 to 0.6 s per frame at a million splats and more, far above everything else there.
- Clipped tiles and point tiles were not pooled: the next section.

## Point tiles and clipped tiles from the pool

The two kinds of tiles that still got a new object each: point tiles, which carry a Geometry Nodes modifier
(*Points*), and the tiles of a tileset clipped with *cut the geometry*, which carry the clip group. Measured on
1 December in the evening, the code of the section above (*before*) and the new code (*after*) alternated, one
run at a time, Blender 5.3, a 4K viewport.

### What a write costs on a point tile

600 point tiles of 5,000 points, each with its Points modifier, all shown, Material Preview; one kind of write
on 10 of them per step, median of 7 steps, four runs. Then 300 tiles of 27,000 points, two runs.

| Write on 10 tiles | Blender's update after it, 600 x 5,000 points | 300 x 27,000 points |
|---|---|---|
| `hide_viewport` on (how a point tile was hidden) | 45 to 59 ms | 20 and 22 ms |
| `hide_viewport` off | 47 to 61 ms | 24 and 25 ms |
| The eye on | 3.8 to 5.4 ms | 2.3 and 2.5 ms |
| The eye off | 4.5 to 5.0 ms | 2.3 and 2.3 ms |
| The eye on and the modifier's `show_viewport` off | 9.9 to 11.8 ms | 4.3 and 5.8 ms |
| The eye off and the modifier back on | 10.9 to 17.3 ms | 5.7 and 6.7 ms |
| Mesh refilled (new points and colours in the same datablock) | 8.2 to 12.0 ms | 5.1 and 5.4 ms |
| A modifier input written (radius) | 7.9 to 15.5 ms | 4.9 and 5.5 ms |
| Node group taken off the modifier and put back | 55 to 84 ms | 26 and 29 ms |
| 10 new point tiles, the long way | 58 to 96 ms, after 35 to 93 ms of build | 33 and 34 ms, after 30 ms |

A modifier does not stop the eye from working: the rebuild comes from `hide_viewport`, from a new object, and
from a node group put on a modifier, as for meshes. What a modifier changes is that an object hidden by the eye
stays evaluated, and the Points group is written while the view moves (sizes clamped in pixels in *Attenuated*,
the default; *Screen pixels*; discs that face the eye):

| A value of the Points group written | 600 x 5,000 points | 300 x 27,000 points |
|---|---|---|
| All tiles shown | 24 to 35 ms | 31 and 37 ms |
| Half of them hidden by the eye | 23 to 33 ms | 29 and 35 ms |
| Half hidden by the eye, their modifiers switched off | 15 to 24 ms (61 ms in one run of four) | 17 and 17 ms |

So a point tile comes from a pool object that has its Points modifier already, a batch of them made at once
(one rebuild), and is hidden by the eye. While the Points group follows the view, a hidden tile's modifiers are
switched off (`show_viewport`, no rebuild): showing it again then costs its evaluation, 0.4 ms for 27,000
points, where `hide_viewport` cost the same evaluation and a rebuild. In *Per tile* and *Uniform* the group is
not written and the modifiers stay on: showing a tile again costs nothing.

### In a stream

Two runs each unless more are given. *Update*: Blender's own update after a step that changed something;
*a step in all*: the step, its update and the redraw that follows, median.

| Tiles | | Built | From the pool | One tile's build, median | Update, median (p90) | A step in all |
|---|---|---|---|---|---|---|
| Point cloud, 320 tiles of 27,000 points (pnts; in, out and in again) | before | 320 and 320 | none | 2.07 and 1.72 ms | 7 (36) and 6 (28) ms | 229 and 277 ms |
| | after | 320 and 320 | 319 | 1.02 and 0.95 ms | 3 (25) and 3 (19) ms | 154 and 174 ms |
| Point cloud, 37,000 points per tile, the view turning 20 degrees a second, 90 s | before, three runs | 250, 272 and 261 | none | 2.55, 2.77 and 1.98 ms | 10 (21), 10 (22) and 9 (18) ms | 515, 497 and 307 ms |
| | after | 339 and 286 | all but one | 1.87 and 1.38 ms | 5 (25) and 5 (17) ms | 296 and 250 ms |
| Potree octree through 3dtiled, 752 tiles of 10,000 points (*Max SSE* 3) | before | 752 and 752 | none | 1.41 and 1.33 ms | 17 (44) and 18 (44) ms | 94 and 107 ms |
| | after | 752 and 752 | 751 | 0.66 and 0.65 ms | 7 (33) and 8 (37) ms | 83 and 99 ms |
| Google 3D Tiles, clipped with *cut the geometry* (a box added at 4 s; 3000, 1200, 400 m, 30 s each) | before | 1,973 and 2,126 | 184 and 199, before the box | 5.09 and 4.52 ms | 63 (127) and 64 (123) ms | 294 and 296 ms |
| | after | 2,053 and 1,906 | 2,046 and 1,900 | 1.08 and 1.06 ms | 27 (123) and 27 (95) ms | 224 and 226 ms |
| A tileset of tilesets, meshes and points under dataset Empties | before | 1,382 and 1,410 | 1,169 and 1,190 | 2.75 and 2.23 ms | 51 (103) and 42 (81) ms | 153 and 105 ms |
| | after | 1,409 and 1,414 | 1,407 and 1,412 | 2.16 and 2.10 ms | 46 (101) and 53 (102) ms | 124 and 140 ms |
| Google over Rome, no clipping (the walk of the sections above) | before | 4,218 and 4,375 | | 0.71 and 0.65 ms | 44 (172) and 43 (140) ms | 192 and 160 ms |
| | after | 4,406 and 4,279 | | 0.63 and 0.71 ms | 41 (154) and 42 (146) ms | 151 and 167 ms |

- **Point clouds**: the update after a step is halved or better and a tile's build is halved. The streams build
  the same tiles in the end: a point cloud's limit is drawing its points (the redraw takes 60 to 500 ms per
  step here), and these clouds have a few hundred tiles. With the view turning, 178 and 198 tiles were shown at
  the end against 103 to 120. The saving grows with the number of objects in the file, as the first table
  says: a step that hides or shows point tiles was a rebuild of the relations of all of them.
- **Clipped tiles**: the pool objects of a clipped tileset carry its clip group, on meshes with *cut the
  geometry*, on points always. The update goes from 64 to 27 ms (median), the build from 4.5 to 5.1 ms to 1.1,
  and tiles that are unloaded go back to the pool: 40 and 97 deleted against 643 and 748, with 862 and 885
  tiles shown at the end against 775 and 810. The pool objects made for a clip configuration are dropped when
  it changes, with the material templates.
- **The tileset of tilesets** does not change: its meshes came from the pool already, and its 220 point tiles
  are a small part of it.
- **Plain mesh tiles** do not change.

A clip added or changed once tiles were loaded did not reach the tiles under a dataset's Empty (a tileset of
tilesets, a tileset with nested tilesets): only the root's own children were brought in line, so those tiles
kept the clipping of before, or none. They are now.

### What is left for clipped tilesets

With a clip box that cuts the geometry, cesium-native's selection (`update_view_group`) takes 37 to 46 ms per
step against 4 ms without one: 10 to 14 s of the 26 s the streaming loop took in these 90 s runs. The box
excluder is a Python object that cesium-native calls for each tile it visits. Not reduced here; it is now the
largest cost of a clipped stream on the main thread, ahead of the builds (7 s). Taken up
[below](#the-box-excluder): the *keep* modes no longer call Python.

### The memory of overlay slots

Since the overlay slots, a raster is packed into an image of each tile that shows it, where it was one image
that the tiles shared. Memory of the Blender process at the end of a run, old code (before the slots) and new,
4K viewport, Material Preview:

| | | Tiles loaded | Private memory | GPU memory, dedicated + shared | Overlay images, of which decoded | Packed raster bytes |
|---|---|---|---|---|---|---|
| Terrain with imagery, three views of 80 s | one image per raster | 3,589, still loading | 6.54 GB | 2.60 + 0.38 GB | 3,589, 2,446 | 70 MB |
| | slots | 3,963, loaded | 6.36 GB | 2.64 + 0.38 GB | 4,009, 2,863 | 78 MB |
| The same, three views of 40 s, two runs | one image per raster | 2,065 and 2,914, still loading | 5.42 and 6.08 GB | 2.48 + 0.50 and 2.61 + 0.38 GB | 2,065 and 2,914 | 39 and 57 MB |
| | slots | 3,962 and 3,963, loaded | 6.35 and 6.38 GB | 2.66 + 0.38 and 2.61 + 0.38 GB | 4,029 and 4,015 | 78 and 78 MB |
| Google 3D Tiles with imagery, 1200 m, 170 s | one image per raster | 2,701, still loading | 14.4 GB | 3.33 + 1.81 GB | 2,451, 2,132 | 13 MB |
| | slots | 3,567, still loading | 18.6 GB | 3.32 + 3.00 GB | 5,024, 4,011 | 25 MB |

- **Terrain**: no raster is shown on two tiles (0 of 3,589 images had two users): a slot image per tile is
  an image per raster, as before. With 10 % more tiles loaded, the new code used 3 % less memory and as much of
  the GPU's.
- **Google 3D Tiles**: there a raster is shown on 1.4 tiles on average (816 of 2,451 raster images had two
  users or more; 4,735 filled slots hold 3,359 distinct rasters). The copies are 8 MB of packed bytes. The two
  runs did not load the same tiles (the old code is slower with overlays), so the totals do not compare; per
  tile loaded, 5.3 MB of memory and 1.9 MB of the GPU's before, 5.2 MB and 1.8 MB after. No cost that this
  measure can see, and nothing was changed. If it had to be taken back: a raster shown on several tiles could
  be one shared image again for those tiles only, at the price of the node write that the slots removed (a
  rebuild, 3 ms).
- The figure that stands out is not the slots': 5 MB of memory per loaded Google tile at 4K, in both versions.
  Four tile textures in five were decoded in memory, hidden tiles included. Freeing the decoded pixels of tiles
  hidden for long (`buffers_free`, they are read again from the packed bytes when shown) was not tried.

## Clip boxes, overlay placement, splats, and what an update costs

Measured on 2 December, the code of the section above (*before*) and the new code (*after*) alternated, one run
at a time, Blender 5.3, a 4K viewport, the machine idle before each campaign (from 14:00 it was in use, three
to six cores busy: the pairs taken then say so).

### The box excluder

A clip box leaves out the tiles that are entirely on its cut side, so that they are never loaded. The test was a
Python `ITileExcluder`, which cesium-native calls for every tile it visits at every selection. cesium-native's
selection (`update_view_group`) per step, Google 3D Tiles over Rome with a box 1,200 m wide (3000, 1200 then
400 m, 30 s each):

| | Before | After |
|---|---|---|
| No clipping | 4.2 ms | |
| *Keep* modes (what is inside the box stays) | 45.7 and 50.7 ms | 5.9 and 4.6 ms |
| *Cut* modes (what is inside the box goes) | 73.7, 71.1 and 49.2 ms | 28.1 to 62.5 ms, seven runs, median 53.3 |
| The streaming loop in all, 90 s, *keep* | 28.8 and 27.6 s | 20.9 and 18.4 s |

Where the time went, on the tiles as loaded at the end of a run (3,400 to 3,900 calls per selection):

| Excluder | One selection |
|---|---|
| None | 7 to 15 ms |
| Python, returning `False` at once | 12 to 31 ms |
| ... reading `tile.bounding_volume` | 27 to 49 ms |
| ... and `as_oriented_bounding_box()` | 39 to 77 ms |
| ... and `center`, `half_axes` | 72 to 104 ms |
| The whole test (2,400 to 2,800 calls: what it leaves out is not visited) | 54 to 102 ms |

Inside one call (68,000 calls timed, two runs, medians): `tile.bounding_volume` 2.4 and 3.9 us,
`as_oriented_bounding_box()` 1.8 and 2.8 us, `center.tolist()` 2.0 and 4.1 us, `half_axes.tolist()` 2.7 and
3.9 us, the box test itself 2.4 and 2.7 us: 11 and 18 us in all, and 5.7 and 5.9 us from the end of one call to
the start of the next, where cesium-native's own work on a tile is 2 to 4 us. The same accessors on one object,
outside a stream, take 0.9 to 1.5 us each.

Two things make a Python excluder slow, and neither is the box test. The binding releases Python's lock for the
whole of `update_view_group` and takes it back in each `should_exclude`: 3,600 times per selection, each time
behind whatever load thread is running Python then. And each accessor makes Python objects (the bounding volume,
the box, two arrays). A cache of the answers per tile does not help: its key would have to be read from the tile
(`tile_id_string` is the content URI as written in the tileset, the same in two tilesets of a tileset of
tilesets), and the call itself is a quarter to a third of the cost.

- **Keep modes: no Python.** What is outside a box's footprint is outside the box. The boxes join the polygons
  as outlines (the convex outline of the box's eight corners in longitude and latitude), tested by
  cesium-native's own `RasterizedPolygonsTileExcluder`, inverted: one excluder for *keep any* (outside the
  union), one per volume for *keep all*. A tile over or under a box but inside its footprint is now loaded, and
  cut like the tiles the box goes through.
- **Cut modes: Python still.** Inside a box needs the heights, which the polygon excluder does not look at. The
  test now reads the centre first (a tile is inside a box only if its centre is) and the half axes only when
  that does not settle it: a quarter less, within what two runs differ by.
- **No box excluder at all in the cut modes** was tried: the selection takes 4.7 ms, but the tiles of the hole
  are loaded, first when the hole is in the middle of the view: 788 and 894 tiles still to load after 90 s
  against 157 and 193, with 1,348 and 1,427 tiles shown, the hole's among them, against 1,005 and 1,016. Not
  kept.

The fix for the cut modes is a box excluder in C++, in the binding: it has `RasterizedPolygonsTileExcluder` and
nothing else. A request is drafted for it.

### What Blender's update costs: per object in its dependency graph

Google 3D Tiles with a clip box had a 27 ms update after each step, where point clouds had 3 to 8 ms. It is not
the textures, the triangles or the clip nodes: it is the number of objects. In the streams of the section above,
least squares over the steps: 47 to 51 ms per 1,000 objects in the file for clipped Google 3D Tiles, 38 to 40 ms
for the same tiles without a clip, 49 to 63 ms for the point clouds (320 to 750 objects, against 1,500).

It is Blender's own. 3,000 plain objects made by a script, without the add-on, one small change per step, medians
of 7:

| 3,000 objects | The eye of one | One object moved | One mesh's positions written | The scene tagged |
|---|---|---|---|---|
| One shared material, no parent | 23.6 ms | 13.3 ms | 38.2 ms | 55.8 ms |
| ... all under one Empty | 25.6 ms | 14.1 ms | 39.9 ms | 57.9 ms |
| A material each | 31.5 ms | 19.7 ms | 57.0 ms | 70.9 ms |
| A material and an image each | 33.6 ms | 24.5 ms | 58.0 ms | 75.8 ms |
| ... 90 % of them hidden by the eye | 28.6 ms | 20.8 ms | 59.4 ms | 76.3 ms |
| ... 90 % of them out with `hide_viewport` | 4.4 ms | 2.1 ms | 4.0 ms | 7.8 ms |
| ... in Solid shading | 28.8 ms | 20.2 ms | 58.4 ms | 74.0 ms |
| 1,000 objects, a material and an image each | 10.9 ms | 6.9 ms | 18.4 ms | 25.4 ms |

And the add-on's own tiles from the pool, a third of them hidden by the eye, a write on 10 of them:

| Write | 1,000 tiles | 3,000 tiles |
|---|---|---|
| The eye on or off (the same for one tile) | 9.7 and 11.4 ms | 35.9 and 35.8 ms |
| `matrix_world` | 7.1 ms | 23.6 ms |
| Positions written (the same for one tile) | 21.5 ms | 68.5 ms |
| Mesh refilled | 19.8 ms | 69.8 ms |
| Image bytes swapped | no update | no update |
| A custom property | no update | no update |
| A value of the material's nodes | 8.8 ms | 24.8 ms |
| The scene tagged (`update_tag`) | 26.3 ms | 90.8 ms |
| `hide_render` | 99.7 ms | 309.7 ms |
| 10 tiles given back and built again from the pool, shown | 26.1 ms | 81.5 ms |

Any change, to one object, costs 4 to 30 us for every object in Blender's dependency graph: 13 to 22 us for a
geometry change, whatever the objects are made of, shown or hidden by the eye. Only what is out of the graph
(`hide_viewport`) is free, and taking an object out or back in is a rebuild of the relations, 100 us per object
left in. So the rules of the sections above stand: the hidden tiles are parked after 15 s in a step that
rebuilds anyway, the pool keeps 192 objects in the graph, and a step with tiles to show or build is followed
by an update of 40 ms per 1,000 objects, which nothing in the add-on can take away.

### Splat tiles from the pool

A splat tile takes a pool object that carries the Splats modifier, as a point tile carries Points. Its group
does not follow the view, so the modifier stays on while the tile is hidden. A church interior as splats, 975
tiles, 75 s, two runs each:

| | Before | After |
|---|---|---|
| One tile's build, median | 2.91 and 2.76 ms | 2.12 and 2.11 ms |
| Blender's update, median (p90) | 23 (44) and 22 (47) ms | 10 (65) and 11 (80) ms |
| The streaming loop in all | 4.3 and 4.1 s | 3.7 and 3.8 s |
| A step with its update and redraw, median | 650 and 606 ms | 324 and 302 ms |
| Tiles deleted / given back | 440 / none | none / 434 and 440 |

The same tiles are shown in the end: the splats' own redraw stays the limit.

### A raster's place on its tile

Where a raster lies on a tile (an offset and a scale of the tile's overlay coordinates) changes with each
raster attached, 2.5 times per tile while a view loads. They were values of the material's Mapping node, and
each write of a node value has Blender go through every node tree of the file: 0.4 ms each. In an overlay slot
the Mapping node now reads them from the tile object (two custom properties, through Attribute nodes of type
Object): writing them touches no node tree.

| Google 3D Tiles with imagery, 3000 then 1200 m, 60 s | Before | After |
|---|---|---|
| A raster attached | 0.97 and 1.03 ms | 0.033 and 0.032 ms |
| The overlay events of the run | 5.2 and 6.0 s | 0.36 and 0.37 s |
| Tiles built | 2,031 and 2,269 | 2,519 and 2,697 |
| Tiles shown at the end | 932 and 1,083 | 1,326 and 1,295 |

Terrain with imagery, 75 s: a raster attached in 0.04 ms instead of 1.44, the streaming loop 18.8 s instead of 25.1, 1,283 tiles shown at the end of the first view instead of 1,149, and the same 3,740 tiles loaded in the end (one pair on the idle machine; with the machine in use, two more pairs: 0.09 ms instead of 2.4 and 2.5).

The picture is the same (compared side by side). Match Colors and Scatter read the place from the object too.

### The paths that had no measure yet

One run each, the main thread's time in each call, each function timed around its call (`cProfile` also
counted the load threads' Python here, so its totals could not be used).

| Path | What it costs on the main thread | |
|---|---|---|
| Terrain blending (terrain with *Blend datasets into this terrain*, Google 3D Tiles over it) | 4.0 to 4.2 ms per step for the coverage; nothing per tile from the pool | left as it is |
| Colour correction with *Instant switches* | 0.006 ms per step; 0.3 to 0.5 ms per tile built the long way, nothing per tile from the pool | left |
| Raster attached / detached | 1.0 ms / 0.04 ms | now 0.03 / 0.02 ms, above |
| Dataset Empties of a tileset of tilesets | 0.16 to 0.18 ms per tile to find its Empty, 0.07 to 0.10 ms per step to keep their places | left |
| Textures of 4 MB (decoded KTX2 and WebP, in the same tileset of tilesets) | 1.2 to 1.5 ms per tile: the copy of the bytes into the tile's image | left: it is the copy |
| *Read metadata* on (a classified LiDAR tileset) | every tile the long way: 11.4 ms per tile, and a rebuild per step | not pooled |
| Voxel tiles | 45 to 54 ms per tile, 73 tiles | left |
| Splat attributes | 0.78 ms per tile, the largest call of a splat tile's build | left: the attribute writes |
| The Statistics section open | 340 to 475 ms once a second over Rome with 1,700 tiles shown (46 to 126 ms on the smaller scenes): each tile looked up by name, its mesh, materials and image sizes read again | now 1 ms: a tile's counts are kept on its record |
| `hide_render` written late (the flush) | 10.7 ms per flush over Rome, each tile looked up by name | 4.9 ms |
| Making a pool object | 2.4 to 2.7 ms each over Rome, 2.9 to 4.0 ms with an overlay slot: 1.2 to 2.6 ms of it writing its images into its materials, which goes through every node tree of the file | not reduced: the largest cost left in the builds |

Still built the long way, over the test scenes: tiles with *Read metadata* on, voxel tiles, a tile with more
than four materials (1 of 1,400 in the tileset of tilesets), the first tile of each kind (it becomes the
template), and the display modes that rewrite materials (X-ray, Shadeless, Shared shader nodes, Shared geometry
nodes). Mesh tiles with vertex colours and tiles with normal or metallic-roughness maps also are; none was in
these scenes.
The tiles with metadata, the display modes but *Shared geometry nodes*, and tiles of up to 16 materials have come
from the pool since: the next section.

### Requests on threads of their own

Ben Dyson's accessor (requests on a task processor of their own, see
[Cesium-native](/dev/cesium-native#requests-in-flight)) against the default, through a local server that answers
every request 300 ms after it came. A city photomesh, 709 tiles in two views, 1,323 requests, 1.6 GB, no HTTP
cache, the time for each view to be complete:

| | Requests in flight | First view (1500 m) | Second view (600 m) |
|---|---|---|---|
| Default: *Concurrent Requests* 20 | 16 | 26.7, 30.4 and 29.8 s | 17.3, 15.1 and 14.5 s |
| Requests on their own threads, *Concurrent Requests* 20 | 20 | 28.7 and 29.9 s | 17.7 and 14.8 s |
| *Concurrent Requests* 64, default accessor | 16 | 22.9 and 21.5 s | 10.7 and 11.4 s |
| *Concurrent Requests* 64, requests on their own threads | 64 | 16.6 and 16.0 s | 9.0 and 8.0 s |
| *Concurrent Requests* 64, one pool of 64 threads for requests and decoding | 64 | 16.2 and 16.0 s | 8.9 and 9.5 s |

With a slow server it does fill a view sooner, now that Blender's side is quicker: 16 s instead of 22 at the same
setting, and instead of 27 to 30 with today's defaults. It needs *Concurrent Requests* raised: at 20 it changes
nothing, here or on a fast server (over Rome, 4,920 tiles built in 120 s with it against 4,917 without). It is
Ben's idea and design, and is on (`native_backend.NETWORK_THREADS`), with its pool following *Concurrent
Requests*.

The same comparison with the whole accessor (its pool sized from *Concurrent Requests*, two threads handing
the answers back) on a synthetic Google-like city (1,777 requests in two views, 863 and 710 tiles shown, Max
SSE 16), each request answered 300 ms after it came, no HTTP cache, Blender 5.3 on
Linux in a 1920 x 1080 window redrawn every 16 ms. Medians of three interleaved runs (ranges in brackets);
the first view's time includes the 4 s before its first tile request:

| | Requests in flight | First view (1500 m) | Second view (600 m) | Frame p99, first / second |
|---|---|---|---|---|
| Default: *Concurrent Requests* 20 | 16 | 28.9 s (28.2–29.4) | 10.6 s (10.6–10.8) | 67 / 87 ms |
| Requests on their own threads, 20 | 20 | 26.1 s (26.0–26.3) | 10.4 s (10.1–10.4) | 75 / 90 ms |
| *Concurrent Requests* 64, default accessor | 16 | 26.8 s (26.7–26.9) | 9.8 s (9.8–9.9) | 76 / 87 ms |
| *Concurrent Requests* 64, requests on their own threads | 64 | 9.0 s (8.8–9.0) | 3.3 s (3.2–3.3) | 106 / 125 ms |

Frames take longer at the 99th percentile because three times as many tiles arrive per second; the median
frame goes from 10–11 ms to 14 ms in the first view and stays at 16–17 ms in the second. The main thread
spends less in all: 6.4 s instead of 14.8 s over the first view, as Blender redraws for 9 s instead of 27.

### Tried, did not help

- **No box excluder in the cut modes**, and **a cache of the excluder's answers**: above.
- **A shorter switch interval for Python's lock** (0.5 ms instead of 5): the main thread waits less for the lock
  inside cesium-native, and is interrupted more while it builds: a tile's build went from 2.3 and 2.4 ms (mean)
  to 4.5 and 4.8 ms over Rome, the streaming loop from 23 s to 32 and 35 s.
- **Pooling vertex-coloured meshes and tiles with metadata**: not done; no test data for the first, and the
  second writes attributes that materials read per tile.

### What is left

- A box excluder in C++ for the cut modes (50 ms per step).
- Making pool objects: 2.4 to 4 ms each, a fifth to two fifths of the streaming loop while a view first fills.
- Blender's update: 40 ms per 1,000 objects in its dependency graph, after every step that changes anything.

## The last long ways, pool objects, and two costs that are Blender's

Measured on 2 December in the evening, the code of the section above (*before*) and the new code (*after*)
alternated, one run at a time, Blender 5.3, a 4K viewport. The Windows session was locked during most runs,
and a locked session holds Blender's redraws, up to a second each, for 4 % to 89 % of a run from one run to
the next (vsync off does not change it). What the main thread spends per tile does not depend on that. The
number of tiles a run built does: it is given for the runs of an unlocked session (held 0 to 8 %), or with the
share of the run that was held.

### Display modes and metadata from the pool

Tiles were built the long way, a new object and a material built node by node, as soon as *Read metadata*,
*Color tiles by*, X-ray, *Shadeless* or *Shared shader nodes* was on: their hooks were "not known to leave a
finished material alone". Each does: it looks for its node or its mark first. X-ray wrote a node value and the
render method at every call, and those are now checked first. So these tiles use the material templates and the
pool like the others; the modes are in the template key, a mode switched while a stream runs starts new
templates. Mesh tiles with vertex colours have a template of their own, and a tile may have up to 16 materials.

Two runs each, before and after. *Main thread per tile* is the time of the streaming steps and of Blender's
updates after them, over the tiles built:

| Scene | A tile's build, median | Main thread per tile built | Blender's update, median | Unloaded tiles deleted |
|---|---|---|---|---|
| X-ray on meshes (Google 3D Tiles, Rome, 60 s) | 8.65 and 8.67 ms, now 0.70 and 0.58 | 19.9 and 18.2 ms, now 7.3 and 6.3 | 50 and 60 ms, now 12 and 8 | 298 and 341, now none (293 and 102 reused) |
| *Shadeless* (the same) | 9.74 and 9.06 ms, now 0.52 and 0.55 | 22.4 and 20.6 ms, now 7.4 and 7.3 | 64 and 42 ms, now 24 and 19 | 336 and 299, now 3 and 0 (576 and 277 reused) |
| *Shared shader nodes* (the same) | 9.85 and 6.03 ms, now 0.49 and 0.47 | 22.7 and 11.2 ms, now 7.3 and 5.5 | 61 and 31 ms, now 18 and 7 | 353 and 284, now none (330 and 327 reused) |
| X-ray on a point cloud of 320 tiles | 3.32 and 3.23 ms, now 0.98 and 0.65 | 8.1 and 6.1 ms, now 5.5 and 4.1 | 6 and 5 ms, now 6 and 6 | none unloaded |
| *Read metadata* and *Color tiles by* (a classified LiDAR tileset, 122 to 183 tiles) | 4.05 and 3.47 ms, now 1.28 and 0.81 | 11.1 and 10.5 ms, now 7.7 and 7.0 | 6 and 6 ms, now 5 and 7 | none unloaded |

The update's median also depends on how many tiles a step brought, and so on the hold. In the unlocked session,
40 s over Rome (3000 then 1200 m), two runs each:

| | Tiles built, before | After | A tile's build, median | Main thread per tile built | Blender's update, median |
|---|---|---|---|---|---|
| X-ray on meshes | 1,456 and 1,578 | 2,601 and 2,524 | 9.23 and 8.68 ms, now 0.65 and 0.66 | 18.4 and 17.3 ms, now 7.7 and 7.5 | 67 and 62 ms, now 31 and 30 |
| *Shadeless* | 1,441 and 1,553 | 2,639 and 2,596 | 9.21 and 8.59 ms, now 0.55 and 0.58 | 19.2 and 18.5 ms, now 7.4 and 7.8 | 63 and 63 ms, now 31 and 30 |
| Neither (tiles already from the pool) | 2,555 and 2,652 | 2,683 and 2,693 | 0.56 and 0.51 ms, now 0.53 and 0.51 | 7.5 and 7.4 ms, now 7.3 and 7.4 | 31 and 31 ms, now 30 and 31 |

A stream in X-ray or *Shadeless* now loads as one without. A splat tile in X-ray is built in 4.1 ms instead of
11.1, a photomesh tile with *Read metadata* on in 2.0 ms instead of 7.2 (one run each, the machine in use).

Still built the long way: voxel tiles and mesh tiles whose textures hold metadata, a tile with a normal,
metallic-roughness or emissive map, the tiles of a tileset with *Shared geometry nodes*, a tile with more than 16 materials, and the
first tile of each kind (it becomes the template). Tiles with maps and tilesets with *Shared geometry nodes* have come
from the pool since: the next section.

One fault came with it and was on main already: a tile built while X-ray was on has the X-ray group first and
the terrain blending mix after it, in front. Applying X-ray to such a material a second time linked the group
next to the output again, with the mix's output as its input: a loop, and a black tile. Every tile from the
pool is a copy of such a material. The group is now left where it is when it already reaches the output.

### How many materials a tile has

Over the sets of the library that could be streamed, one run each of 45 to 60 s, the tiles built by their
number of materials:

| Set | Tiles | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|---|
| Google Photorealistic 3D Tiles (Rome) | 2,633 | 1,863 | 761 | 9 | | |
| Cesium World Terrain | 2,749 | 2,749 | | | | |
| Bing Maps 3D (through 3dtiled) | 2,132 | 2,132 | | | | |
| A tileset of tilesets, 30 datasets in view (meshes; 206 point tiles besides) | 1,158 | 1,081 | 52 | 17 | 8 | |
| Two city photomeshes (open data) | 315 and 726 | all | | | | |
| A church interior, three photomeshes of 50 to 470 M triangles | 729, 605 and 605 | 282, 254 and 575 | 369, 214 and 20 | 71, 117 and 10 | 5, 20 and 0 | 2, 0 and 0 |
| A piazza, 400 M triangles | 911 | 883 | 23 | 3 | 2 | |
| Four more photomeshes (a basilica, a city flyover, a temple, pyramids) | 798, 584, 1,002 and 409 | 736, 536, 823 and 380 | 45, 37, 159 and 24 | 11, 6, 16 and 2 | 5, 4, 3 and 2 | 1 each |
| A church, 109 tiles | 109 | 70 | 27 | 11 | 1 | |

No tile had more than five materials, and five only on 1 or 2 tiles of five sets:
they took the long way, and no longer do. Point and splat tiles carry no material of their own (the add-on
gives them one). No mesh tile of these sets has vertex colours or normal, metallic-roughness or emissive maps,
and none has a feature table unless *Read metadata* is on.

### What making a pool object costs

Making a pool object was the largest cost left in the builds: 1.5 ms each over Rome (3.9 and 4.5 s for the
2,470 and 2,910 made in a run of 120 s), and with an overlay slot 1.7 to 2.0 ms per tile built at 1,800 to
2,800 tiles, 2.2 to 2.4 ms at 3,450. Most of it is writing its images into its material.

It is Blender's: a write into a node of one material goes through every node tree of the file. In background
mode, without the add-on, N materials of 10 nodes each, one write on one of them, medians of 30:

| Materials in the file | An image set on an Image Texture node | The same image set again | A socket value written |
|---|---|---|---|
| 10 | 0.013 ms | 0.013 ms | 0.014 ms |
| 1,000 | 0.087 ms | 0.087 ms | 0.087 ms |
| 3,000 | 0.51 ms | 0.49 ms | 0.50 ms |
| 10,000 | 1.57 ms | 1.55 ms | 1.57 ms |
| 3,000, 30 nodes each | 0.58 ms | 0.59 ms | 0.59 ms |

About 0.16 us per material of the file, whatever the write, and whether or not the value changes. With an
image of its own in every material and the write made on a fresh copy of a material, as the pool does, it is
more: 1.5 ms with 1,000 materials of 35 nodes, 3.1 ms with 3,000 and 4.3 ms with 6,000 (1.0 ms with 3,000
materials of 6 nodes). A pool object
needs one such write per image (the tile's texture, and one per overlay slot), and a pool object is a material
more in the file: the cost of the next one grows with each. Tried, in background mode with 3,000 materials of
35 nodes:

- **The two writes of a material with its output unlinked, then the link made**: 1.9 ms for the writes and 1.8
  for the link, against 3.5 ms for the two writes as they are. No gain.
- **The output node made inactive while the images are written**: 4.3 ms, and 4.1 to switch it.
- **Pool objects written once to a small .blend and appended from it**, their materials and images wired by
  the file reader: 216 ms per object (93 ms with 1,000 materials): appending goes through the whole file.
- **`Image.user_remap`**, to move a copy's image without a node write: it moves every user of the image, and
  takes 44 ms.
- **A mesh copied from a seed with its material slot**, instead of `materials.append`: the same 0.09 ms.
- **One image, or one material, for several tiles** (an atlas, UDIM tiles): Blender has no partial update of an
  image, and a UDIM image is made again as a whole when a tile is added.
- **Pool objects made in steps that have nothing to build** (a batch of 32 for the pool key that tiles took
  most, while tiles are still loading, four times a second at most): over Rome 224 to 512 of the 1,520 to
  1,570 pool objects of a 40 s run were made that way, and nothing changed. Eight pairs of runs: 1,647, 1,837
  and 1,916 tiles built in the three runs with it that the session held least (2 to 3 % of the run), 1,752
  without (5 %); a line through the tiles built against the share held gives 1,857 tiles at no hold with it
  and 1,929 without, the runs lying 60 to 80 tiles from their line; and as many build steps over 100 ms (13 to
  25 against 26 and 27). The work is the same, and a view that fills leaves few steps with nothing to build.
  Not kept.

What was kept: no rename. The template is named as the pool's materials, so a copy is `tile material.001` at
once: renaming each copy took 0.07 ms with 3,000 materials in the file. A pool object over Rome then costs
1.12 and 1.09 ms instead of 1.16 and 1.19 (2,000 made in 40 s, the last row of the table above).

### The allmaps overlay over Google 3D Tiles

A georeferenced historic map of Venice served by allmaps as XYZ tiles, as a raster overlay of Google
Photorealistic 3D Tiles, was reported very slow. The same view (2500 then 900 m over the map, 40 s each), the
overlay's requests counted by a local proxy that keeps the server's answers:

| | The allmaps overlay | OpenStreetMap |
|---|---|---|
| The server's answer, first request | 0.11 s median, 0.5 s for one in ten, up to 1.3 s | 0.03 to 0.05 s median, 0.28 s at most |
| A raster tile | 3 to 30 KB median (much of it is transparent), up to 246 KB | 19 to 21 KB median, 53 KB at most |
| Raster requests in 80 s | 146 to 262 | 144 to 215 |
| Most requests in flight | 7 to 8 (13 to 14 when every answer takes 1 s) | 6 to 9 |
| Main thread per raster attached | 0.033 to 0.039 ms | 0.029 to 0.039 ms |
| Main thread for the overlay in a run | 0.25 to 0.41 s | 0.14 to 0.28 s |

Nothing in it is slow now. The tiles built in 80 s follow the share of the run that the locked session held,
not the overlay; 13 runs, by that share:

| Run | Held | Tiles built |
|---|---|---|
| allmaps | 21 % | 2,813 |
| allmaps, every raster answer held to 1 s by the proxy | 21 % | 2,714 |
| allmaps, the code of this section | 34 % | 2,498 |
| allmaps at 1 s, requests on threads of their own, *Concurrent Requests* 64 | 41 % and 45 % | 3,453 and 3,449 |
| allmaps | 47 % | 2,007 |
| allmaps, the code of this section | 60 % | 1,972 |
| allmaps at 1 s | 64 % | 1,862 |
| allmaps, release 0.6.11 | 69 % | 1,775 |
| OpenStreetMap | 70 % | 1,820 |
| allmaps, release 0.6.11 | 78 % | 1,351 |
| No overlay | 84 % | 1,489 |
| OpenStreetMap | 84 % | 1,220 |

A line through them (3,230 tiles less 22 per percent held) leaves every run within 170 tiles, but the two with
64 requests. In the unlocked session, 40 s (2500 then 900 m), two runs each: 2,161 and 2,276 tiles with
allmaps, 2,273 and 2,232 with OpenStreetMap, 2,142 and 2,199 without an overlay; 204 and 218 raster requests
for allmaps, 211 and 201 for OpenStreetMap, 6 in flight at most.

- **What was ours, in release 0.6.11**: attaching a raster wrote two node values, and a node write goes
  through every material of the file (above): 0.47 and 0.56 ms per raster here, 1.6 ms in a run with more
  tiles loaded, which is 1.4 to 2.3 s of a run, up to 8.5 s. The place of a raster kept on the tile object (the section
  above) is the cure: 0.2 s. It is on main, and not in a release yet.
- **What is the server's**: a tile that nobody asked for before is made when it is asked for, 0.5 to 1.3 s,
  then kept (30 days); and its tiles are up to five times the size of a street map's. The map
  sharpens later than a street map does. The geometry does not wait for it: with every raster answer held to
  1 s, as many tiles are built.
- **What is left, and ours**: a tileset with an overlay has pool objects with one more image to write (the
  cost of a node write, above): 1.8 to 2.05 ms per pool object against 1.02 ms without, 3.0 to 3.3 s of a
  40 s run against 1.7 s; the main thread spends 7.9 to 8.2 ms per tile instead of 6.7.
- **Requests on threads of their own with *Concurrent Requests* at 64** load more of everything (3,450 tiles
  and the whole view, twice): Google's tiles come faster. The overlay's own requests are few, 146 to 262 in 80
  s and 14 in flight at most, and were not what held the view.

### Blender's update: a repro without the add-on

The per-object cost of the section above, as a script of 60 lines for a background Blender: N plain mesh
objects (a quad each, no material, no modifier, no parent), one vertex of one mesh moved, then
`view_layer.update()` timed. Medians of 15, two runs:

| Objects | All shown | 90 % hidden by the eye | 90 % with `hide_viewport` | 90 % in an excluded collection |
|---|---|---|---|---|
| 1,000 | 9.4 and 9.2 ms | 8.2 and 9.0 ms | 0.4 and 0.6 ms | 0.5 and 0.6 ms |
| 3,000 | 28 and 45 ms | 40 and 58 ms | 1.6 and 2.2 ms | 2.5 and 2.0 ms |
| 10,000 | 155 and 145 ms | 106 and 163 ms | 10 and 12 ms | 11 and 12 ms |

Moving one object costs a third of that (3.0 to 4.4 ms, 14 to 16 ms and 53 ms), flipping one eye two thirds
(6.0 ms, 25 to 33 ms and 88 to 90 ms), and an update with nothing changed costs nothing. A plain mesh object
is 33 operations and 50 relations in the dependency graph (`Depsgraph.debug_stats()`: 33,020 operations for
1,000 objects, 99,020 for 3,000). In Blender's source (`depsgraph/intern/eval/deg_eval.cc` and
`deg_eval_flush.cc`, main branch), every evaluation that has something to do goes through all of them several
times, whatever was tagged: `calculate_pending_parents_if_needed` and `schedule_graph` loop over
`graph->operations` at each stage (copy-on-evaluation, then the threaded evaluation), the flush resets
`scheduled` on every operation and visits every ID node (`flush_init_id_node_func`), and `deg_graph_clear_tags`
ends it. No relation is rebuilt and nothing is copied for the objects that did not change: it is the
evaluation's bookkeeping per update, in proportion to the size of the graph. Which of these passes weighs most
was not measured (that takes a profiler on Blender itself).

### A box excluder in the binding

The fix for clip boxes in the *cut* modes (above) is written as a patch of the binding, not built: a
`BoxTileExcluder` class in C++ next to the bound `RasterizedPolygonsTileExcluder`, with the same test as the
Python one (boxes as 3 x 4 matrices from ECEF to the unit cube; inside or outside; any or all). It takes no
GIL: the 3,600 calls of a selection stay in C++. The patch, the file and line
references and what is left to do for it are on the [cesium-native page](/dev/cesium-native).

### What is left

- Making pool objects: 1.0 to 1.2 ms each over Rome, 1.8 to 2.0 ms with an overlay slot, more as the file
  grows: it is the node write, and Blender's.
- Blender's update: its bookkeeping per object of the dependency graph, after every step that changes anything.
- Clip boxes in the *cut* modes: 50 ms per step until the binding has a box excluder.

## Shared geometry nodes, tiles with maps, and clip boxes tested in C++

Measured in the night of 2 to 3 December, the code of the section above (*before*) and the new code (*after*)
alternated, one run at a time, Blender 5.3, a 4K viewport, the session unlocked. The machine was in use: other
processes took 1 to 8 cores from one run to the next, and another Blender window was open. Plain Google 3D Tiles
over Rome, which nothing here changes, three pairs of 40 s: 1,481, 1,745 and 1,761 tiles built before, 1,726,
1,720 and 1,749 after, a tile's build 0.89 ms in both (medians).

### Which point clouds took the long way

None for their point settings. The sizes of points are the add-on's own *Points* modifier, which the pool
objects have carried since [point tiles came from the pool](#point-tiles-and-clipped-tiles-from-the-pool). A
point cloud of 144 tiles, 30 s, the tiles that took a pool object before this section's changes:

| Setting | From the pool |
|---|---|
| *Attenuated* (the default), *Per tile*, *Uniform*, *Screen pixels* | 143 of 144, each |
| *Adaptive size under finer tiles* off | 143 of 144 |
| Discs, tetrahedra | 73 of 74, 136 of 137 |
| *Shared geometry nodes* on (a graph that changes nothing, the height reveal demo) | none |
| *Shared geometry nodes* on Google 3D Tiles (a graph that changes nothing, the noise demo) | none of 713 and of 615 |

The one tile left is the first of its kind: it becomes the template. So only *Shared geometry nodes*, the
graph of the user's own that every tile runs, sent tiles the long way, points and meshes alike.

### Shared geometry nodes from the pool

Two things cost. The option's modifier has to come first in a tile's stack, and it was moved there with an
operator (`object.modifier_move_to_index`), 15 to 45 ms a call with hundreds of tiles in the scene, called for
every tile, also for a mesh tile that has no other modifier. It is now `modifiers.move`, and only when there
is another modifier. And every tile was a new object: the pool objects are now made with the modifier, the
option being in the pool key. A tile from the pool that the eye hides gets this modifier switched off, as the
*Points* one: the graph is the user's, may be heavy, and may follow the frame.

40 to 45 s, two runs each, before then after:

| | Tiles built | A tile's build, median | Main thread per tile built |
|---|---|---|---|
| A point cloud, a graph that changes nothing | 314 and 292, now 320 and 320 (all of them) | 23.7 and 19.9 ms, now 1.36 and 1.34 | 61.8 and 47.3 ms, now 9.7 and 19.2 |
| The same, the height reveal demo | 320 and 320, now 320 and 320 | 21.3 and 17.7 ms, now 1.38 and 1.35 | 48.8 and 38.8 ms, now 9.5 and 18.8 |
| Google 3D Tiles over Rome, a graph that changes nothing | 649 and 846, now 1,271 and 1,248 | 14.6 and 13.7 ms, now 1.29 and 1.29 | 55.3 and 40.5 ms, now 11.8 and 15.8 |
| The same, the noise displacement demo | 682 and 732, now 1,470 and 1,468 | 14.6 and 14.3 ms, now 1.16 and 1.06 | 55.9 and 49.3 ms, now 12.8 and 12.0 |

(A third run before, of the height reveal, was disturbed by another process and is left out: 88 tiles.) With
the pool switched off, the move alone: a point tile is built in 1.83 ms, a Google tile in 5.90 ms, and 1,224
Google tiles are built in 40 s. The pool brings a mesh tile from 5.9 ms to 1.3, and the tiles that are unloaded
are used again (365 and 338, against 236 to 263 deleted).

Switching the option on while tiles are loaded went through the same operator:

| Tiles loaded | Before | After |
|---|---|---|
| Google 3D Tiles | 21.2 s and 14.9 s (259 tiles) | 0.009 s (285 tiles), 0.021 s (786 tiles) |
| A point cloud | 0.23 s (32 tiles), 21.9 s (320 tiles) | 0.03 s (32 tiles), 0.007 s (115 tiles) |

### Tiles with normal, metallic-roughness and emissive maps

No set of the library has such a tile. The tile contents of its 29 mesh tilesets that could be read, three
per tileset at three depths: a base colour texture and nothing else, and no vertex colours. The 20 sets
streamed for the sections above say the same. The test set is made for it (`scripts/make_maps_tileset.py`):
273 tiles in three levels, a 17 x 17 grid each, textures of 256 px, four tiles in five with the three maps and the
others with a normal map only, the factors (normal scale, roughness, metallic, emissive) changing from tile
to tile.

A pool object now has an image of its own per map, as for the texture: copies of a second seed image read
as numbers (Non-Color) for the normal and metallic-roughness maps. A tile's bytes go into them, and a factor
is written only when it differs from the template's. 50 s, two runs each:

| | Before | After |
|---|---|---|
| Tiles from the pool | none of 269 and 273 | 271 of 273, twice |
| A tile's build, median | 5.99 and 7.02 ms | 2.16 and 2.17 ms |
| Main thread per tile built | 17.8 and 16.7 ms | 10.9 and 11.9 ms |
| Blender's update after a step, median | 29 and 25 ms | 8 and 5 ms |

Of the 2.2 ms, 1.0 ms is the images: four of them per tile here, and the factor writes that this set asks for
on purpose (a node write goes through every material of the file, above).

### Clip boxes tested by the binding

The `BoxTileExcluder` class written for the binding in the section above was built (a wheel from the fork's
`feat/box-tile-excluder` branch, not released) and loaded for these runs from a folder of its own, ahead of
Blender's site-packages. The add-on uses it when the binding has it and keeps the excluder in Python
otherwise. Google 3D Tiles over Rome with one clip box, 40 s (3000 then 1200 m), two runs each; a selection is
one `update_view_group`:

| Clip mode, excluder | A selection, mean | Selections in the run, their time | The streaming steps | Tiles built |
|---|---|---|---|---|
| *Cut*, in Python, before (the binding in place) | 54.1 and 59.5 ms | 426 and 427, 23.1 and 25.4 s | 13.8 and 15.8 s | 1,540 and 1,457 |
| *Cut*, in Python, the new wheel | 57.0 and 60.7 ms | 428 and 420, 24.4 and 25.5 s | 15.6 and 14.7 s | 1,501 and 1,456 |
| *Cut*, `BoxTileExcluder` | 4.1 and 4.4 ms | 147 and 134, 0.61 and 0.59 s | 11.9 and 12.9 s | 1,626 and 1,394 |
| *Keep*, the footprint outline | 3.6 and 4.0 ms | 162 and 152, 0.59 and 0.61 s | 8.9 and 10.7 s | 1,143 and 1,185 |
| *Keep*, `BoxTileExcluder` | 1.3 and 1.4 ms | 158 and 155, 0.21 and 0.22 s | 9.1 and 10.2 s | 1,193 and 1,194 |
| No clip | 3.9 and 3.9 ms | 136 and 136, 0.53 and 0.54 s | 13.8 and 13.1 s | 1,695 and 1,685 |

The selection runs on a thread of its own; with the excluder in Python it held Python's lock for 23 to 25 s of
the 40, against the main thread, whose steps took 89 ms (median) instead of 53. The tiles
built do not change beyond the spread of a machine in use. With every tile loaded and nothing else running,
the median of 25 selections: 80 to 92 ms in Python, 11.8 and 12.4 ms with `BoxTileExcluder` in a *cut* mode;
12.0 and 14.9 ms with the footprint in a *keep* mode, 7.9 and 8.1 ms with `BoxTileExcluder`.

So the *keep* modes use it too when it is there: a selection is then cheaper than without a clip (most of the
tree is left out at once), and a tile over or under the box is left out instead of loaded and cut. The
footprint stays for a binding without the class, and for *keep what is in any* with polygons beside the boxes
(outside them all is one outline). *Cut what is in all* with polygons beside the boxes stays in Python: the
polygons' excluders must agree with the boxes'.

The class was checked against the add-on's own test on every tile that a selection visits, one box and two,
the four modes, in two runs (4,340 and 4,657 tiles):

| | One box, *cut* | One box, *keep* | Two boxes, the four modes |
|---|---|---|---|
| Tiles where the two differed | 8 | 36 and 37 | 23 to 36 |
| With the tile's axes read as the binding gives them | 0 | 0 | 0 |

The difference was the add-on's: the excluder in Python read a tile's half axes as the columns of the array
the binding returns, which holds one axis per row. Nearly every such tile was kept when it could be left out
(it was then loaded, and cut); in the *keep* tests 2 tiles were left out that were not entirely outside. It
reads the rows now, and the two tests agree on every tile. The screenshots at the end of the runs, with one
excluder and with the other, differ as two runs of the same one do.

### What is left

- Voxel tiles, mesh tiles whose textures hold metadata, and the first tile of each kind are built the long way.
- A wheel of the binding with `BoxTileExcluder` in a release: until then the excluder in Python is what runs.
- *Cut what is in all* with polygons and boxes together: the Python excluder.

## Round 8: the main thread's last numpy, writes that change nothing, and what sits idle

Measured on 3 December, the code of the section above (*before*) and the new code (*after*) alternated, one run
at a time, Blender 5.3, the session unlocked. The window was 1,920 x 1,137 px that day, its 3D viewport 1,574 x
1,007: not the 4K viewport of the sections above, so compare the columns of a table, not these figures with the
earlier ones. The machine was in use: other processes took 12 to 70 % of the processors from one run to the
next, and another Blender ran between the runs, never during one.

### Splat tiles with Shared geometry nodes

They came from the pool already. The section above made every pool object carry the option's modifier, and a
splat tile's pool object gets it like any other, in front of its Splats modifier; it was not measured then. A
church interior as splats, 325 tiles in three views of 25 s, *Shared geometry nodes* on with a graph that
changes nothing; the code of before that section and today's, alternated, two runs each:

| | Before | Now |
|---|---|---|
| Tiles from the pool | none of 325 | 324 of 325 |
| A tile's build, median | 11.9 and 12.9 ms | 1.74 and 1.51 ms |
| Blender's evaluations in the run, and their time | 689 and 691, 3.1 and 3.1 s | 28 and 27, 0.36 and 0.34 s |
| The streaming steps | 5.2 and 5.5 s | 1.95 and 1.91 s |
| Main thread per tile built | 25.6 and 26.5 ms | 7.1 and 6.9 ms |
| The third view complete after | 12.7 and 12.7 s | 8.8 and 8.8 s |
| Redraws in the 75 s | 101 and 133 | 136 and 147 |
| Unloaded tiles | 34 deleted | 34 given back |

The 690 evaluations of before are the operator that moved the modifier to the front: Blender evaluates the
scene before and after every operator called from Python, so twice per tile here. What this round adds for a
splat tile is small: its matrix comes from the load thread, and the inverse that a point tile needs for its
adaptive size is no longer worked out for a splat tile, which has no Points modifier to take it (0.09 ms per
tile, median, down to 0.01).

### Texel splats: there is no such tile

The two sections above listed "splats drawn as texels" among the tiles still built the long way. That was a
misreading of the code, and the lists are corrected. `texels` in a tile's payload is what the textures of a
*mesh* tile hold as metadata: an `EXT_structural_metadata` property texture or an `EXT_mesh_features` feature
id texture, read with *Read metadata* on, on triangles only. A splat tile is a primitive of points: the add-on
reads no texel for it, and no tile format keeps a tile's splats in a texture (`KHR_gaussian_splatting` is point
attributes, SPZ a compression of them; a streamed SOG set, whose files do keep splats in images, reaches the
add-on through 3dtiled as SPZ tiles).

On Blender's side, checked on the 5.3.0 used here: a point cloud has a type, set by the *Set Point Cloud Type*
node, and the node offers two, *Points* and *3D Gaussian Splat*. A splat is a point with attributes
(`radiance:base`, `scale`, `rotation`, `radiance:sh_n`), which is what the add-on writes. No type takes its
splats from a texture.

So there is nothing to pool. What stays on the long way is the mesh tile with a metadata texture: its values
become an image made on the main thread and a node linked in its material, per tile. None of the sets streamed
for this page has such a texture.

### One update per step: it already is

One update of the dependency graph per step is Ben Dyson's idea: he lists "one depsgraph update per tick" among
the changes of his fork ([issue 6](https://github.com/jo-chemla/blender_ogc3dtiles/issues/6)). The part of it
ported here is the gathering of tiles while the view moves ([Fewer, larger steps](#fewer-larger-steps)). This
round only counted, and changed nothing: Blender evaluates its dependency graph once after a step that changed
something, and never inside a step.
Counted with handlers on `depsgraph_update_pre` and `_post` (a handler called while the step runs is an
evaluation that the step forced), the code as it was:

| Stream | Steps that changed something | Followed by one evaluation | By none | By two | Forced inside a step |
|---|---|---|---|---|---|
| Google 3D Tiles over Rome (3000, 1200 then 400 m), 120 s | 198 | 196 | 2 | | 0 |
| The same at 1,200 m, the view turning 20 degrees a second, 120 s | 910 | 909 | 1 | | 0 |
| The same with an imagery overlay, 30 s | 120 | 110 | 10 | | 0 |
| The same with a clip box that cuts the geometry, 30 s | 97 | 87 | 9 | 1 | 1 |
| Splats with *Shared geometry nodes*, 75 s | 36 | 19 | 17 | | 0 |
| A point cloud, 75 s | 20 | 17 | 3 | | 0 |

The one forced evaluation is the clip box being read when it is set (`evaluated_depsgraph_get`), once per edit
of a clip volume. No operator is called in a step and nothing there calls `view_layer.update()`: the calls of
that kind are in one-off actions (the origin moved, Globe navigation, Match heights, Freeze). The operator
that moved the *Shared geometry nodes* modifier was the last such call per tile, until the section above.

What does repeat within a step is smaller, and Blender's: the view layer's own sync. `Object.hide_set` marks the
view layer out of sync, and the next `hide_get` or `hide_set` syncs it again, going through every object in it.
In a background Blender, objects of one quad each, medians of 7:

| Objects | One `hide_set` | 10 in a row | 50 in a row |
|---|---|---|---|
| 1,000 | 0.03 ms | 0.24 ms | 0.94 ms |
| 3,000 | 0.03 ms | 0.96 ms | 3.5 ms |

A step that shows or hides K tiles syncs the view layer K times. In a stream it is 0.07 to 0.13 ms per tile
shown or hidden over Rome (1,500 to 2,000 objects) and 0.03 ms on the point cloud and the splats: 0.08 to
0.16 s of the 9 to 12 s of steps of a 30 s run, 1.2 %. The Python API has no call that hides several objects
at once (the operators that do work on the selection and evaluate the scene around their call), so it stays.

### Node writes that change nothing

A write to a node or to a socket costs the same whether or not the value changes (0.5 ms with 3,000
materials, see [What making a pool object costs](#what-making-a-pool-object-costs)), and it tags the material:
in a background Blender, a socket written with the value it already has puts its material, and the meshes and
objects that use it, in the next update. That gives a way to find such writes in a stream. In
`depsgraph_update_post`, the datablocks Blender updated are counted by type, in the steps that made no pool
object and took nothing into or out of the dependency graph (a new material is an update too; the first batch
of pool objects shows once more, in the step after the one that made it, and is left out below). The code as
it was, 30 to 75 s each:

| Stream | Tiles built in those steps | Materials updated there | Node trees |
|---|---|---|---|
| Google 3D Tiles over Rome | 1,389 | none | none |
| ... with an imagery overlay | 1,447 | none | none |
| ... with a clip box that cuts the geometry | 1,215 | none | none |
| ... X-ray on meshes | 772 | none | none |
| ... *Shadeless* | 958 | none | none |
| ... *Shared shader nodes* | 1,093 | none | none |
| ... *Color tiles by* Tile | 1,138 | none | none |
| ... *Color tiles by* Elevation | 975 | none | none |
| Splats | 262 | none | none |
| A point cloud | 63 | 1 | 2, and the Points group twice |
| A classified LiDAR tileset, *Read metadata* and *Color tiles by* Property | 7 | 99, in three steps | 102 |

A tile from the pool gets no node write, with one exception. (The Points group is written when the view's
distance changes its size bounds.) The exception is *Read metadata*: every tile that brings a new class or
widens a number's range has the shared metadata group brought up to date, and that wrote thirteen values of
the group, of which one or two had changed, and filled, encoded and packed the two palette images again. A
write into the group tags every material that uses it: in each of the three steps of the second view, all 33
materials of the file.

Now compared first, and written only when they differ (`node_writes.put`):

- the values of the metadata group, and the two ends of an elevation or tile-value range (the end that moved,
  not both);
- the palette images: what an image holds is kept on it as a short text, and it is filled again only with
  something else;
- the elevation frame, the clip planes of Alt+B, the values of the Points groups when a point setting changes;
- on a point tile's modifier, the octree mask and the three vectors of its box.

The same LiDAR stream after: no material and no node tree updated in those steps (17 tiles built in them).
What it saves in time could not be measured on that set, which has 20 tiles and 36 materials; by the table of
[What making a pool object costs](#what-making-a-pool-object-costs) a node write is 0.5 ms with 3,000
materials in the file, so a dozen per tile were 6 ms there.

### The main thread's last numpy calls

A pooled Google tile's build, timed line by line (a timer before every statement, 1,924 tiles): no statement
is long, but a few cost far more than their work. `face_mat.any()` on 3,000 faces took 0.090 ms on average,
where the call alone takes 0.003 ms; the `arange` of each face's first corner, 0.074 ms with its `foreach_set`;
`sharp.any()`, 0.026 ms. A numpy call on an array of some size releases Python's lock while it works. A load
thread that was waiting takes the lock, and the main thread stands still until it gets it back. The medians
hide it and the means show it: the step that writes the faces took 0.04 ms (median) and 0.13 to 0.27 ms (mean).
In a second profile the statements that took over half a millisecond were counted: the `arange` 76 times in
1,924 tiles, `any()` on the material slots 46 times and on the sharp edges 17 times, 324 ms between them,
where their medians are 0.014 to 0.027 ms.

So the last numpy of a tile's build is done in the load thread, which prepares the tile's arrays anyway
(`native_mesh._hand_over` and `tile_matrices`):

- the first corner of each face, unsigned as Blender wants it;
- whether any face uses a material slot but the first, and whether any edge is sharp;
- the tile's matrix in ECEF with the payload's offset in it. The main thread's part is one product with the
  scene's ENU matrix; it was three products, two identity matrices and two conversions to lists, in two
  places;
- for a point tile, the inverse of that matrix (its box in its own space, for the adaptive point size). An
  inverse goes through LAPACK, which always releases the lock.

Three things besides, on the main thread itself: the scene origin is read once per step and not once per tile
(0.027 ms: three properties and the exact store), a pool object's parts are read once and not twice (0.03 ms),
and a material's overlay images are not looked for in a tileset without overlays (0.024 ms per material).

Google 3D Tiles over Rome (3000, 1200 then 400 m, 40 s each), alternated, two runs each. The first run of the
old code had the machine at its busiest (70 % of the processors taken by other processes before it, 57 %
before the first new run, 29 and 35 % before the second pair):

| | Before | After |
|---|---|---|
| A tile's build, median | 1.55 and 1.16 ms | 0.96 and 0.77 ms |
| ... without the making of pool objects, median (mean) | 1.04 (1.45) and 0.77 (0.98) ms | 0.60 (0.70) and 0.49 (0.56) ms |
| Faces: median (mean) | 0.047 (0.273) and 0.037 (0.131) ms | 0.020 (0.023) and 0.016 (0.020) ms |
| Material index and smooth shading | 0.070 (0.104) and 0.054 (0.104) ms | 0.028 (0.032) and 0.020 (0.026) ms |
| Sharp edges | 0.045 (0.076) and 0.032 (0.046) ms | 0.018 (0.021) and 0.015 (0.018) ms |
| The tile's matrix | 0.069 (0.073) and 0.052 (0.061) ms | 0.022 (0.027) and 0.018 (0.022) ms |
| The object's matrix | 0.077 (0.118) and 0.056 (0.063) ms | 0.022 (0.025) and 0.018 (0.021) ms |
| Texture bytes into the pool image | 0.117 (0.130) and 0.088 (0.099) ms | 0.042 (0.081) and 0.034 (0.041) ms |
| The streaming steps, 120 s | 23.3 and 16.0 s | 17.6 and 15.1 s |
| Blender's updates | 10.1 and 8.6 s | 9.4 and 7.9 s |
| Main thread per tile built | 11.8 and 8.7 ms | 9.5 and 8.2 ms |
| Each view complete after | 31.4 / 18.0 / 15.4 and 21.9 / 13.8 / 14.0 s | 21.7 / 13.1 / 18.3 and 20.9 / 12.4 / 12.7 s |
| Tiles built | 2,825 and 2,825 | 2,825 and 2,825 |

The views are complete as soon or sooner: what moved to the load threads is a few microseconds per tile, and
loading is not longer for it. The same profile after has none of the three statements among its waits, and
the tiles are where they were: 1,281 tiles loaded by the old code and by the new, each tile's matrix in the
scene equal to the sixth decimal. The same check on the point cloud (177 tiles, their boxes
too) and on the splats (143 tiles): no difference. A point cloud (291 tiles of a temple, three views): the two matrix steps go
from 0.040 and 0.041 ms to 0.015 and 0.010 ms and from 0.054 and 0.058 ms to 0.022 and 0.014 ms; the whole
build, 1.32 and 1.31 ms before, 1.34 and 0.90 ms after, does not move beyond what two runs differ by. What
weighs on a point tile is its attributes (0.21 to 0.24 ms for positions, as much for colours) and the three
vectors of its box written into its Points modifier (0.10 to 0.17 ms with the record around them): Blender's
calls, on the main thread. The splats
without the option, two pairs: 1.55 and 1.53 ms before, 1.62 and 1.37 ms after, of which the record, the
tile's matrix and the object's matrix go from 0.17 ms to 0.05 and 0.04 ms (medians, summed); a splat tile's
build is its attributes, 0.74 to 0.82 ms for 50,000 splats.

What the main thread waits for most is now outside the build. cesium-native hands each tile over inside its
view update, and takes Python's lock for it: with the builds taken out, that update costs 1.3, 2.1 and 2.9 ms
per tile built over Rome in three runs of the new code (3.6 to 8.2 s of a 120 s run), 1.5 to 2.1 ms on the
point cloud and 0.5 to 0.8 ms on the splats, where few tiles load at once. Not reduced here.

### Idle objects in the dependency graph (measured, nothing built)

Blender's update costs per object in its dependency graph, shown or hidden by the eye; an object with
`hide_viewport`, or in an excluded collection, is out of it (the sections above). The question was how many of
a stream's objects are in the graph for nothing: tiles loaded and hidden by the eye, and pool objects that
wait. Counted once a second, medians over a run:

| Run | Tiles shown | Tiles hidden by the eye | Tiles parked, out of the graph | Pool objects waiting in the graph | Idle share of the graph (range) |
|---|---|---|---|---|---|
| Google 3D Tiles over Rome, the walk (3000, 1200, 400 m), three runs | 769 | 306, 306 and 375 | 152, 152 and 83 | 146, 139 and 63 (655 to 737 at most) | 40, 38 and 43 % (26 to 96) |
| The same at 1,200 m, the view turning 20 degrees a second, three runs | 398, 335 and 358 | 278, 268 and 240 | 0 | 211, 151 and 176 (351 to 450 at most) | 59, 57 and 55 % (38 to 98) |
| ... with cesium-native's cache at 2,048 MB, two runs | 544 and 494 | 1,240 and 932 | 0 | 78 and 61 | 70 and 68 % (17 to 96) |
| A point cloud of 100 tiles, the view turning | 31 | 69 | 0 | 29 | 73 % (65 to 91) |

Not a few percent: a quarter to two thirds of the graph is idle. A line through the updates of a walk gives
30 ms per 1,000 objects in the graph and 13 ms besides, so the idle ones are 15 ms of a 32 ms update at most.

What it costs to take them out weighs as much. An object leaves or enters the graph through a rebuild of the
relations, with an excluded collection as with `hide_viewport` (the two measured the same in the repro above,
and a move to another collection resyncs the view layer as well). In these walks the update after a step
that rebuilds takes 81 to 103 ms (median), after any other step 20 to 23 ms, and the 36 rebuilding steps of
a run already take as long as its 150 to 180 others (3.0 to 3.7 s and 3.4 to 4.2 s).

Parking sooner is the test that needs nothing built: the same walk with tiles parked after 3 s hidden
instead of 15, two pairs, alternated:

| | Parked after 15 s | After 3 s |
|---|---|---|
| Tiles hidden by the eye / parked | 306 / 152 and 375 / 83 | 167 / 335 and 211 / 332 |
| Idle share of the graph | 38 and 43 % | 26 and 28 % |
| Blender's update, median | 23.8 and 26.8 ms | 25.2 and 26.2 ms |
| Blender's updates in all | 8.4 and 7.3 s | 7.0 and 6.9 s |
| Main thread per tile built | 6.45 and 6.68 ms | 6.61 and 6.66 ms |
| Each view complete after | 20.0 / 11.7 / 11.2 and 17.6 / 9.7 / 11.0 s | 18.4 / 10.6 / 11.4 and 17.3 / 10.0 / 11.0 s |

A third of the idle objects out, and nothing gained that two runs can tell apart.

**Recommendation: no excluded collection.** It would take out the objects that parking takes out, through the
same rebuild, and parking a third more of them gained nothing here. Two things the counts do point at, for a
later round: the pool objects that wait in the graph go well over the 192 meant to (351 to 450 while the view
turns, 655 to 737 after a view change), because the extras are parked only in a step that rebuilds anyway; and
the idle share is largest when cesium-native keeps more tiles, which is the next section.

### Tiles unloaded and loaded again while the view turns (measured, nothing built)

Google 3D Tiles over Rome at 1,200 m, the view turning 20 degrees a second for 120 s (a turn takes 18 s). Each
build and each tile that cesium-native unloads is noted with its time:

| cesium-native's cache | Tiles built | Distinct tiles | Built again after an unload | ... within 5 s | ... within 10 s | Loaded / shown / still to load at the end | Blender's update, median (p90) | Redraws |
|---|---|---|---|---|---|---|---|---|
| 512 MB (the default), three runs | 7,213, 4,788 and 5,008 | 2,215, 1,443 and 1,415 | 70, 80 and 78 % | 17, 6 and 6 % | 31, 30 and 32 % | 605 / 336 / 433, 782 / 242 / 531 and 745 / 274 / 532 | 25 (45), 25 (38) and 25 (36) ms | 1,587, 1,096 and 1,220 |
| 2,048 MB, two runs | 2,587 and 2,075 | 2,214 and 1,951 | 20 and 12 % | 17 and 10 % | 20 and 11 % | 2,002 / 513 / 180 and 1,844 / 485 / 235 | 53 (157) and 58 (158) ms | 685 and 637 |
| 2,048 MB, tiles parked after 3 s hidden, two runs | 1,862 and 1,997 | 1,862 and 1,989 | 1 and 1 % | none | none | 1,816 / 623 / 157 and 1,891 / 504 / 94 | 41 (209) and 45 (219) ms | 416 and 522 |

With the default cache, three builds in four are of a tile that was unloaded earlier in the run, and such a
tile comes back 10 s after it went (median): on the next turn. One tile was built 17 to 21 times in a run. It
is not a matter of seconds but of room: cesium-native keeps the tiles that are no longer shown up to its cache
size, and 512 MB is 600 to 800 of these tiles, of which 240 to 400 are shown.

A short keep-alive in the add-on (a tile's object kept for a few seconds after cesium-native unloads it, and
taken again if the tile is loaded again) would spare 6 to 17 % of the builds at 5 s, 30 % at 10 s. A build is
0.8 to 1.2 ms in these runs: 0.3 to 2 s of the 25 to 28 s that the streaming steps take. cesium-native would
read, decode and hand the tile over again all the same, and the hand-over costs more than the build (above).
And the objects kept would sit in the dependency graph: 40 to 80 tiles are unloaded a second, so 5 s is 200 to
400 objects more, 6 to 12 ms on each of the 800 to 900 updates of a run. **Recommendation: no keep-alive.**

The setting that ends the churn exists: *cesium-native cache MB* (LOD / Streaming). At 2,048 MB the builds are
2 to 3.5 times fewer and the view is fuller at the end (485 to 513 tiles shown and 180 to 235 still to load,
against 242 to 336 and 433 to 532). The price is the cadence: 930 to 1,240 hidden tiles then stay in the
dependency graph, Blender's update doubles (53 to 58 ms against 25) and the view is redrawn half as often.
Parking the hidden tiles sooner lowers the median update and lengthens the slow tenth (209 to 219 ms: a tile
that comes back brings every parked tile back with it, in a rebuild), and the view is redrawn less often still.
So the default stays at 512 MB. For a view that turns around one place, a larger cache gives a fuller picture
and a slower one.

### Why tiles go while the view turns: what the cache counts

Seen at the screen: while orbiting, the tiles that leave the view are gone when the view comes back, for as
long as the orbit lasts, and moving through a scene seems kinder. The four suspects, each measured (Google 3D
Tiles over Rome at 1,200 m, 120 s; *moving round*: the view's pivot on a circle of 600 m, once in 18 s, the
direction fixed):

- **The view turning against the view moving: no difference.** Turning, 72 and 79 % of the builds are of a
  tile unloaded earlier in the run; moving round, 81 %. The rule is the same, and so is the result. Moving
  through a scene keeps its tiles when one view needs less than the cache holds: closer, or slower.
- **The 150 ms gathering and the view group: not involved.** cesium-native unloads by its own count, below.
- **cesium-native's unload order: as documented.** It drops the tiles that the last selection did not use,
  least recently used first, as soon as it is over its cache size, and never a tile in view.
- **The cache size is the cause, through what it counts.** cesium-native reported 511 to 548 MB (median)
  all along these runs, for 890 to 930 tiles: 590 to 600 kB per tile. Most of it is pixels: it decodes every
  texture and keeps them with the tile, 262 kB for a 256 px JPEG whose file is 13 kB. The add-on hands a JPEG
  to Blender as its file and never reads those pixels. So 512 MB is about one view at 1,200 m over a city (780
  tiles shown, 1,280 loaded when it is complete), and nothing that leaves the view can stay.

A load thread can drop those pixels before cesium-native measures the tile (the binding lets a tile's image
be given empty pixels; `native_mesh.DROP_DECODED_JPEG`). With them dropped, the cache at 512 MB, one or two
runs each:

| | Pixels kept (as it is) | Pixels dropped |
|---|---|---|
| cesium-native's count per tile | 590 to 600 kB | 87 to 92 kB |
| The view turning: tiles built, of which again after an unload | 7,221 and 10,967, 72 and 79 % | 3,629 and 3,685, none |
| ... tiles unloaded | 8,766 and 12,137 | none |
| ... loaded / shown / still to load at the end | 817 / 267 / 522 and 805 / 495 / 223 | 3,629 / 752 / 0 and 3,685 / 770 / 0 |
| ... Blender's update, median (p90) | 24 (37) and 22 (30) ms | 52 (245) and 41 (221) ms |
| ... redraws in the 120 s | 1,989 and 1,793 | 804 and 955 |
| ... memory of the Blender process at the end | 6.5 GB | 16.2 GB |
| The view moving round: built, again after an unload | 12,565, 81 % | 3,562, none |
| ... redraws, memory | 1,686 | 787, 15.4 GB |
| The walk (3000, 1200, 400 m): tiles loaded at the end | 1,417 | 2,817 |
| ... each view complete after | 14.3 / 7.3 / 7.9 s | 14.7 / 10.5 / 16.2 s |
| ... Blender's updates, memory | 6.0 s, 7.7 GB | 9.9 s, 12.4 GB |

It does what was asked: no tile is unloaded, the view is complete while it turns (750 to 770 tiles shown and
none to load, against 270 to 500 shown and 220 to 520 to load), and half to a third as many tiles are built.
And it is not on, because of what the kept tiles cost in Blender, not in cesium-native: a loaded tile is
3.5 MB of Blender's memory whether it is shown or not (16 GB for an orbit on a 32 GB machine, and 512 MB
would let 5,500 tiles stay), its object stays in the dependency graph (2,600 to 2,800 hidden tiles: the update
takes twice as long and the view is redrawn half as often), and a walk completes its later views in up to
twice the time. The same tiles are placed the same (1,417 tiles in both walks, equal matrices).

What would make it right, in this order: free a hidden tile's decoded image in Blender (`buffers_free`, the
3.5 MB; the packed JPEG is read again when the tile shows), take long-hidden tiles out of the graph without
bringing all of them back when one returns, then drop the pixels and give the setting its meaning back in
tiles. Until then the setting that exists does part of it: *cesium-native cache MB* at 2,048 keeps 1,850 to
2,000 tiles (the section above).

### What is left

- Tiles that leave the view while it turns are unloaded: the cause is known and its cure is measured, and
  waits for Blender's side of a kept tile to get cheaper (above).
- The hand-over of a tile inside cesium-native's view update, where the main thread waits for Python's lock:
  1.3 to 2.9 ms per tile over Rome, more than the build (0.6 to 1.0 ms, median). What the load threads hold
  the lock for was not looked at (it was in [round 9](#round-9)).
- Blender's update, 30 ms per 1,000 objects in the dependency graph, and 80 to 100 ms after a step that
  rebuilds its relations: a quarter to two thirds of those objects are idle, and taking them out sooner did
  not pay. The waiting pool objects in the graph go over their limit; not changed here.
- The view layer synced once per tile shown or hidden (1.2 % of the streaming steps): Blender's API.
- Making pool objects, 0.7 to 1.2 ms per tile built on average: the node write of
  [What making a pool object costs](#what-making-a-pool-object-costs).
- Voxel tiles, mesh tiles whose textures hold metadata, and the first tile of each kind are built the long way.

## Round 9

Measured on 3 December in the afternoon, Blender 5.3.0, one run at a time, the codes alternated, two runs each.
The window was 1,920 x 1,137 px, its 3D viewport 1,574 x 1,007. No other Blender was open during the runs, the
session was unlocked, and other processes took 3 to 25 % of the processors before a run (61 % before one,
marked). The user was at the machine and used it. *View complete*: cesium-native reports every tile of the
view loaded and nothing is waiting to be built, three samples in a row.

### The coarser grid of globe and Image Plane tiles: what it costs and what it gives

The grid of [Raster overlays](/features/raster-overlays#an-image-plane-imagery-on-its-own): 4 vertices a tile
instead of 576. An Image Plane over Venice with the 1729 map (2500 then 900 m, 20 s each) and a bare WGS84
globe with Natural Earth II (2,000 km, 300 km then 20 km, 20 s each):

| | Each view complete after | Vertices of the tiles shown | Blender's update after a step, median per view | The grid step in a load thread, median (p10 to p90) |
|---|---|---|---|---|
| Plane, coarser grid, the code of round 8 | 3.8 / 1.4 and 4.4 / 1.5 s (the second after 61 % busy) | 476 | 2.6 / 29 and 2.6 / 20 ms | 8.3 (2.9 to 26) and 9.1 (2.9 to 43) ms |
| Plane, coarser grid, now | 3.7 / 2.0 and 5.1 / 2.0 s | 476 | 2.8 / 24 and 2.5 / 22 ms | 8.0 (2.8 to 24) and 10.5 (3.8 to 37) ms |
| Plane, full grid | 4.3 / 1.3 and 4.5 / 1.9 s | 68,544 | 2.2 / 25 and 2.7 / 20 ms | 3.8 (1.2 to 7.2) and 4.8 (1.6 to 9.9) ms |
| Globe, coarser grid, the code of round 8 | 5.5 / 2.7 / 2.2 and 5.2 / 2.9 / 2.8 s | 416 | 4.6 / 8.4 / 7.0 and 5.7 / 7.4 / 7.6 ms | 37 (6.6 to 78) and 41 (8.2 to 83) ms |
| Globe, coarser grid, now | 4.2 / 2.5 / 2.2 s (one run) | 416 | 5.1 / 7.3 / 12 ms | 35 (9.8 to 78) ms |
| Globe, full grid | 3.5 / 2.1 / 2.2 and 7.5 / 1.7 / 1.7 s | 59,904 | 7.8 / 36 / 18 and 14 / 35 / 8.4 ms | 4.4 (1.0 to 8.8) and 5.3 (1.4 to 17) ms |

(The second run of "globe, coarser grid, now" is left out: its view never changed, the window was probably
covered.) The same tiles load in every row: 282 then 440 on the plane, 527, 759 then 979 on the globe.

- **On the plane** the coarser grid costs nothing that shows: the views are complete as soon, and Blender's
  update is the same (119 tiles: the cost of an update is the object, not its vertices).
- **On the globe** it is a trade. The check takes 30 ms more per tile in a load thread, nearly all of it
  waiting for Python's lock, and the second and third views were complete 2.2 to 2.9 s after the move instead
  of 1.7 to 2.2 s. Blender's update after a step is 5 to 12 ms instead of 8 to 36 ms.
- A redraw of the still view at the end takes the same either way: 7 to 13 ms in all rows (five times ten
  redraws timed, median), so the GPU does not care about 60,000 vertices.

So it is not "never slower", and it is a preference now: *Globe and Image Plane tiles on a coarser mesh*
(Preferences > Add-ons > the add-on > Developer, on by default). Off, tiles keep cesium-native's grid.

What was tried to shorten the wait in the load threads:

- **A tile's edges worked out once.** A globe tile's edges were worked out for its 24 x 24 grid, then again
  for the grid kept: a dozen numpy calls on arrays of 3,000 numbers for a mesh that was thrown away. They are
  now worked out once, after the grid is chosen. A tile's whole preparation in its load thread, on the plane:
  35 and 39 ms before (median), 26 and 33 ms now. Kept.
- **One load thread at a time in Python** (a lock around a tile's preparation, the texture files written
  outside it). The idea: a numpy call on more than 500 numbers lets go of Python's lock, and with a dozen
  threads free to take it each waits its turn again after every call. Measured on the plane, the globe and
  Google 3D Tiles over Rome (the walk, two runs each): views complete after 21.2 / 12.2 / 19.3 and 18.1 / 12.3 /
  19.9 s with the lock, 19.5 / 11.8 / 18.6 and 19.0 / 11.5 / 20.4 s without; a tile's preparation 23 and 27 ms
  with it on the plane, 26 and 33 ms without; the main thread's wait per tile handed over (below) 2.2 and
  2.1 ms with it, 1.2 and 2.2 ms without. Nothing two runs can tell apart: the wait is not for the other load
  threads but for the main thread, which holds the lock while it builds and draws, and gives it up every 5 ms
  at most. Not kept.

### What a tile's hand-over costs the main thread, and what is left of it

The time of cesium-native's view update on the main thread, less the builds made inside it, per tile built:
1.2, 2.1, 2.2 and 2.2 ms over Rome in four walks (2.0 and 2.3 ms with the cache at 1,024 MB), 1.0 to 1.3 ms
while the view turns, 0.65 to 1.1 ms on the plane, 0.74 to 1.2 ms on the globe. Round 8 found 1.3 to 2.9 ms.

What Ben Dyson's fork moved to the load threads, and what the add-on has of it:

| | In the load thread here | Left on the main thread |
|---|---|---|
| Edges and the edge of each corner | yes (`native_mesh._topology`) | two `foreach_set`, `update()` without the edge pass: 0.016 ms |
| Sharp edges of a tile without normals | yes (the same) | one `foreach_set`: 0.008 ms |
| Unit normals | yes (`_unit_normals`) | one `foreach_set` into `custom_normal`: 0.007 ms |
| UVs per corner, V turned over | yes (`extract_mesh_payload`) | one `foreach_set`: 0.015 ms |
| Checks (indices in range, numbers finite), degenerate triangles | yes (`_topology`, `_drop_degenerate`) | none: `validate()` only runs on a tile that fails them |
| First corner of each face, material slots typed, the tile's matrix | yes (`_hand_over`, `tile_matrices`, round 8) | one `foreach_set`, one matrix product |
| Vertex welding | no: the vertices are handed over as the tile has them | none |
| Texture pixels decoded | no: a JPEG goes to Blender as its file, which is cheaper on the main thread than float pixels (0.007 ms into a pool image against 3 ms for 1,024 px) | Blender decodes at the first draw |

(Costs alone, a tile of 3,200 triangles: [glTF to Blender](/dev/gltf-to-blender).) So nothing of a tile's
arrays is computed on the main thread any more. What is left of the 1 to 2 ms is not work: it is the main
thread asking for Python's lock back from a load thread, once per tile that cesium-native hands over inside
its view update, and the binding's own calls into Python around it. The load-thread lock above was the try
at it, and did not move it. What would: the binding handing over a batch of tiles in one call, or the load
threads' numpy done in C++ in the binding. Neither is in the add-on's reach.

### Writes compared before they are made: what the comparison costs

`node_writes.put` reads a value and writes it only when it differs (round 8). In a background Blender, medians
of 200 calls, with 10, 1,000 and 3,000 materials in the file (the same figures for all three):

| | A float | A vector of 3 |
|---|---|---|
| `put`, the value unchanged: a read and a compare | 0.5 us | 2.2 us |
| A plain write of the same value | 6.7 us | 6.9 us |
| `put`, the value changed: compare, then write | 7.3 us | |
| A plain write of a new value | 6.7 us | |

The comparison is 0.5 us for a number and 2 us for a vector, and it replaces a write that costs 7 us here
and tags its material for the next update. And no mesh tile from the pool calls it: its callers are the
metadata group, the elevation frame, the clip planes and the Points groups, when a setting or a range
changes. A point tile's modifier inputs are compared the same way, four per tile: under 10 us a tile.
Nothing measurable.

### The cache size: 512 or 1,024 MB by default

cesium-native counts decoded textures in its cache (round 8), so 512 MB holds about 900 Google tiles. Google
3D Tiles over Rome, the walk (3000, 1200, 400 m, 40 s each) and the view turning at 1,200 m (20 degrees a
second, 120 s), two runs each:

| | 512 MB | 1,024 MB |
|---|---|---|
| The walk: each view complete after | 19.5 / 11.8 / 18.6 and 19.0 / 11.5 / 20.4 s | 16.9 / 10.2 / 18.8 and 19.8 / 16.5 / 19.6 s |
| ... tiles loaded at the end, cesium-native's count | 2,883, 1,378 MB | 2,883, 1,378 MB |
| ... Blender's updates in all, memory at the end | 12.4 and 12.5 s, 6.6 and 7.1 GB | 11.7 and 13.5 s, 6.7 and 8.1 GB |
| The view turning: tiles built in 120 s | 8,296 and 9,542 | 9,827 and 8,086 |
| ... loaded / shown at the end | 956 / 503 and 1,012 / 578 | 1,719 / 627 and 1,619 / 628 |
| ... Blender's update, median (p90) | 22 (34) and 22 (42) ms | 34 (48) and 31 (44) ms |
| ... redraws in the 120 s | 1,439 and 1,510 | 1,340 and 1,253 |
| ... memory at the end | 4.4 and 4.2 GB | 5.5 and 5.4 GB |

The walk does not see the setting: its views alone need 900 to 1,380 MB, and cesium-native never drops a tile
in view. While the view turns, 1,024 MB keeps 700 tiles more and shows 50 to 125 more at the end, but as many
tiles are built (a turn needs about 2,200 tiles: the cache is still too small to end the unloading), Blender's
update is half as long again, and Blender takes 1.1 GB more. Not clearly better: **the default stays at 512
MB.** What the user gets instead is a hint: under *cesium-native cache MB*, when the cache is full and 20 tiles
or more were unloaded in the last 10 seconds, the panel says so and names the trade (more memory, slower
updates). In the turning view it showed after 15 s, with 470 to 1,040 tiles unloaded per 10 s.

### What is left

- The load threads' wait for Python's lock: 8 to 39 ms per tile prepared on a plane or over Rome for about a
  millisecond of work, and 35 ms more per globe tile for the coarser grid. It delays no view on the plane and
  about half a second on a globe.
- The hand-over, 1 to 2 ms of the main thread per tile: the binding's.

## Round 10

Measured in the night of 3 to 4 December, Blender 5.3.0 (numpy 2.3.4), everything without a window: two other
Blender windows were open and in use on the machine (2 to 6 GB each, one to two processors), and about 4 of
the 20 logical processors were busy before each run. One measurement at a time, the two codes alternated in
the same process or run after run; medians, with the smallest and the largest in brackets unless said
otherwise. Blender's redraw is in none of these numbers.

### A tile's arrays converted in fewer passes

Round 9 turned five passes over a point tile's colours into two. The rest of what a load thread does to a
tile was read the same way: every chain of numpy calls from the tile's own arrays to the ones Blender takes.
Each step below gives the same numbers as the chain it replaces, to the bit (`tests/test_conversions.py`
holds the old chains and compares). Alone, in one thread, 41 runs of each, alternated:

| Step (`native_mesh`, `feature_meta`) | What it was | Before | After |
|---|---|---|---|
| Positions to Z-up and centred, no node transform, 100,000 | a cast to float64, two matrix products, a cast, a copy, a cast, the mean, a subtraction, a cast | 3.20 ms (2.89 to 5.97) | 1.24 ms (1.10 to 1.66) |
| ... with a node rotation and translation | the same | 3.23 ms (2.92 to 4.24) | 2.59 ms (2.36 to 3.13), and exact (below) |
| Point spacing: the 5th and 95th percentile of each column, 100,000 points | `np.percentile` over the float64 array, six pivots a column | 3.90 ms (3.60 to 4.19) | 1.06 ms (0.95 to 1.41) |
| Normals: node transform, Z-up, unit length, 100,000 | two matrix products, two `linalg.norm`, two divisions, `np.where`, three casts | 5.87 ms (5.37 to 6.39) | 1.85 ms (1.63 to 2.35) |
| Triangles checked and typed, 130,000 | a mask and a copy through it even when nothing goes, an addition of 0, two copies, the same check again | 3.83 ms (3.54 to 7.31) | 1.89 ms (1.67 to 2.61) |
| UVs per face corner, V turned over, 390,000 corners | `uv[corners]`, a flip per corner, a copy | 3.66 ms (3.37 to 4.43) | 0.75 ms (0.63 to 1.21) |
| An overlay's coordinates per face corner, 390,000 | `uv[corners]`, a copy | 3.28 ms (3.09 to 3.63) | 0.65 ms (0.60 to 0.94) |
| Edges and the edge of each corner, 130,000 triangles of a mesh in no order | a stable argsort of the edge keys | 40.7 ms (35.1 to 50.8) | 12.3 ms (9.4 to 24.1) |
| Splat rotations and scales, 128,000 | columns picked with a list three times, `linalg.norm`, a division, two casts | 4.08 ms (3.19 to 7.41) | 2.11 ms (1.36 to 3.37) |
| A splat's base colour and opacity, 128,000 | three of four columns at a time, twice | 1.90 ms (1.67 to 3.36) | 0.36 ms (0.26 to 0.50) |
| Harmonics of degree 3, one primitive, 128,000 | 15 arrays copied | 2.10 ms (1.85 to 6.25) | none: kept as the binding hands them |
| A number column of a point tile (intensity), 100,000 | a sort of every value to count the distinct ones, two copies through a mask that keeps everything | 2.39 ms (2.24 to 4.41) | 1.06 ms (0.99 to 1.38) |
| A class column (classification), 100,000 | the same sort, then a search of each value in it | 1.64 ms (1.51 to 2.38) | 0.33 ms (0.30 to 0.47) |

What the changes are, in the order of what they gain:

- **Rows gathered with `np.take`.** `uv[corners]`, indexing rows of two or three floats with an array, is one
  of numpy's slow copies: `np.take(uv, corners, axis=0)` copies the same rows five times sooner. The V of a
  UV is turned over on the vertices before the gather, not on three times as many corners after it.
- **Edges by a plain sort.** The corners of each edge were put side by side by a stable argsort of the edge
  keys (a merge sort). A corner's own number now goes in the low bits of its key (20 bits a vertex, 23 for
  the corner: a million vertices and 2.8 million triangles a tile, beyond which the argsort stays) and the
  keys are sorted as plain numbers: the same order, since no two keys are equal.
- **A percentile from a float32 sort.** The 5th and 95th percentile of a point tile's extent only need two
  neighbours each. `np.percentile` selects them in the float64 array with six pivots a column; sorting each
  column as it is stored (float32, numpy's fastest sort) gives the same neighbours, and numpy's own linear
  interpolation between them is redone as numpy does it (tested against it: 3,000 arrays, both numpy 2.2
  and 2.3, not a bit of difference).
- **Columns, and no second pass.** A node transform's turn to Z-up is a move of columns and a change of
  sign, written straight into the result instead of a matrix product by a matrix of zeros and ones. Lengths
  are summed column by column in the order `linalg.norm` sums them. Normals were made unit twice (in
  float64 in the reader, in float32 in the shared tail): both divisions are kept, in one function.
- **The mean in numpy's order.** The centroid is a float64 mean of each column. numpy adds a column of an
  (N, 3) array one number after the other, not in pairs as it adds a contiguous array, and the last bits of
  the mean depend on it; `cumsum` adds in that same order on contiguous memory. (A first try summed in pairs
  and changed the last bits of the centroid. The test caught it.)
- **Copies that were not needed**: `np.concatenate` of one array (most tiles have one primitive), a copy
  through a mask that keeps every triangle, `+ 0`, a second test for triangles that use a vertex twice,
  a sort of 100,000 intensities to learn that they are not classes when the column is already known as a
  number.

Whole tiles, the old reader (the code of `a65eea2`) against the new on the same made-up model, 41 runs each:

| A load thread's whole reading of | Before | After |
|---|---|---|
| A mesh tile of 2,500 vertices and 3,250 triangles with UVs (a Google tile's size) | 2.16 ms (1.97 to 6.49) | 1.16 ms (1.00 to 2.32) |
| A mesh tile of 20,000 vertices, 33,000 triangles, normals, 2 overlays | 20.2 ms (18.0 to 29.5) | 6.3 ms (5.5 to 8.2) |
| A mesh tile of two primitives, 20,000 vertices, 32,000 triangles | 27.7 ms (16.2 to 32.8) | 13.8 ms (6.8 to 20.3) |
| A point tile of 100,000 points with 8-bit colours | 17.4 ms (10.2 to 29.7) | 6.5 ms (3.6 to 14.7) |
| ... with intensity and classification read as metadata | 35.3 ms (23.2 to 47.9) | 14.3 ms (8.4 to 20.3) |
| A splat tile of 128,000 splats with harmonics of degree 3 | 51.3 ms (37.0 to 82.2) | 18.8 ms (10.4 to 30.2) |
| ... without harmonics | 36.1 ms (29.8 to 52.8) | 14.1 ms (11.1 to 19.1) |

And on real tiles, streamed without a window: every model went through both readers in its load thread, in
turn, two or three loads at a time (so these times hold a wait for Python's lock, and the spread is the
10th to the 90th percentile):

| Tileset | Tiles | Median tile | Before | After |
|---|---|---|---|---|
| Google Photorealistic 3D Tiles over Rome | 636 | 3,500 vertices, 2,600 triangles | 5.4 ms (2.2 to 13.1) | 4.2 ms (1.9 to 11.8) |
| An open photomesh (b3dm, with normals) | 100 | 31,000 vertices, 15,000 triangles | 23.8 ms (16.7 to 34.3) | 9.6 ms (6.2 to 16.2) |
| swissBUILDINGS3D (b3dm, Draco, with normals) | 449 | 16,000 vertices, 5,600 triangles | 7.8 ms (2.3 to 20.8) | 5.1 ms (2.0 to 12.2) |
| A photogrammetry sample (b3dm, Draco) | 46 | 10,900 vertices, 8,000 triangles | 8.7 ms (6.0 to 13.3) | 4.9 ms (3.6 to 9.2) |
| A photogrammetry sample (meshopt, quantized, KTX2) | 87 | 30,000 vertices, 10,000 triangles | 13.3 ms (5.7 to 25.9) | 8.3 ms (5.6 to 20.4) |
| IGN LiDAR HD (points; colours, intensity, classification) | 51 | 40,800 points | 13.5 ms (2.3 to 44.8) | 7.8 ms (2.0 to 21.0) |
| Two splat samples (SPZ, harmonics of degree 3) | 240 and 175 | 18,000 and 20,000 splats | 12.5 and 13.3 ms (3.9 to 34.0) | 9.2 and 9.9 ms (3.1 to 23.6) |

Of these 1,784 tiles not one array differs in a number. (In 12 of the photomesh tiles a normal's component
that is exactly zero had the other sign: the matrix product by zeros and ones gave 0.0 or -0.0 after the
signs of the other two components. A zero is now always 0.0.)

On Blender's main thread nothing was left to find: every array of those tiles arrives contiguous, in float32
or C `int`, as `foreach_set` copies it (checked on each of them). Two things were, for tilesets with feature
tables and *Read feature metadata* on:

- The table's text, kept on the tile's object as JSON, was written by `json.dumps` on the main thread: 3.6 ms
  for 1,000 rows of 8 columns. It is written in the load thread now.
- The columns shown were worked out from the table's rows on the main thread, in Python over every row, when
  the load thread had worked every column out already for its ranges and classes, and thrown the arrays
  away: 0.7 ms a column of numbers and 1.1 ms a column of text for 1,000 rows, 6.4 ms for 8 columns. The
  build takes the load thread's arrays.

And one in the load thread: a property table was read one cell at a time through the binding, 100 ms a tile
of 3D BAG (960 buildings, 42 columns; median of 60 tiles). Walked by the binding's own iterator a column
takes a quarter of that, 25 ms a tile, for the same cells. (The binding's array of a column is quicker still,
20 ms, but holds the "no data" numbers as they are stored, where the cells are None.)

Read and left as they are:

- **The range of a number column** (`Registry.note_range`): the 1st and 99th percentile of 100,000 values,
  1 to 2.4 ms a tile and a column. A float32 sort would take 0.7 ms; not done.
- **A raster overlay tile, RGB to RGBA** (a concatenation for the alpha): 0.52 ms at 256 px, 1.9 ms at
  512 px; an empty array filled in two writes takes 0.48 and 2.0 ms. No gain.
- **Sharp edges of a mesh without normals**: 20.9 ms for 130,000 triangles of a regular grid where it was
  23.3 (0.4 ms on a Google tile): face normals by `np.cross`, then one comparison an edge. Not looked into.
- **Quantized attributes** (`KHR_mesh_quantization`): cesium-native hands normalized ones over as floats;
  see below for the others.
- **The pure Python reader** (`gltf_payload.py`) has the old chains. It is not what streams.
- **Draco, meshopt, KTX2, SPZ**: decoded by cesium-native, in C++.

### Positions were rounded too early: 20 cm on every Google tile

Reading the positions step by step showed more than passes. A glTF node can carry a translation, and a
Google Photorealistic tile's does: 4,600 km over Rome, the tile's place on Earth, with positions within a
few hundred metres of it. The reader applied it in float64, then rounded to float32 **before** subtracting
the tile's centroid: every vertex was moved onto float32's grid at that distance, which is half a metre
wide. Measured on 532 tiles over Rome against the positions worked out in float64:

| | Before | Now |
|---|---|---|
| A vertex's distance from where its glTF puts it, median over a tile, median of the tiles | 0.20 m | under 0.01 mm |
| ... the worst vertex of a tile, median of the tiles under 400 m wide (454 of them) | 0.35 m | 0.002 mm |
| ... the worst of all those tiles | 0.38 m | 0.01 mm |

Positions with a node transform now stay float64 until the centroid is subtracted (`zup_positions`,
`centred`), as the pure Python reader always did and as `finalize_payload`'s comment said. Tiles without a
node transform are untouched, to the bit. It dates from the first direct reader (19 October 2026). The 78
tiles wider than 400 m (up to the whole Earth) keep what float32 can hold at their size: up to 0.16 m.
Before and after close-ups on the Pantheon, and every other way a large coordinate comes in:
[Coordinate precision](/dev/gltf-to-blender#coordinate-precision).

### Fast reader vs glTF importer

A report said that only plain glTF tiles take the fast reader, and that Draco and meshopt tiles go through
Blender's glTF importer. With cesium-native that is not how it is built: cesium-native decodes Draco,
meshopt, KTX2 and SPZ, and `native_mesh.extract_mesh_payload` reads what it decoded. A tile goes to a GLB
and `bpy.ops.import_scene.gltf` only when that reader gives up (lines, for one). Counted on public tilesets,
streamed in Blender 5.3 without a window, with the content's extensions read from the files as served:

| Tileset | As served | Fast reader | GLB and importer |
|---|---|---|---|
| An open photomesh | b3dm, plain glTF, JPEG | 100 | 0 |
| swissBUILDINGS3D | b3dm, `KHR_draco_mesh_compression` | 757 | 0 |
| A photogrammetry sample | b3dm, Draco, textured | 46 | 0 |
| A photogrammetry sample | `EXT_meshopt_compression`, `KHR_mesh_quantization`, `KHR_texture_basisu` | 87 | 0 |
| 3D BAG | glb, meshopt, `KHR_mesh_quantization` | **0** | **175** |
| 3D BAG, now | the same | 248 | 0 |

So the report was right for one kind: 3D BAG. Its positions are 16-bit integers that are not normalized
(the node's matrix scales them). cesium-native turns normalized integers into floats; these it leaves, the
binding has no float view of them, and the reader found no positions. It now reads them from the buffer as
they are stored (and gives a tile whose integer UVs it cannot read to the importer, as before, which applies
their texture transform).

The same tiles built both ways on the main thread, alternated tile by tile: the fast reader's payload
through `io.build_tile_from_payload`, and `bpy.ops.import_scene.gltf` on the GLB cesium-native writes back
(what the add-on falls back to). 30 tiles of each tileset, no window, so no redraw in either:

| Tileset | Triangles a tile, median | Fast reader | glTF importer | Ratio |
|---|---|---|---|---|
| Open photomesh (plain glTF, JPEG) | 15,000 | 1.3 ms (0.9 to 8.0) | 138 ms (99 to 175) | 104 |
| swissBUILDINGS3D (Draco) | 7,000 | 1.9 ms (1.0 to 11.3) | 123 ms (30 to 294) | 63 |
| Photogrammetry sample (Draco, textured) | 7,800 | 1.5 ms (0.7 to 20.8) | 53 ms (24 to 76) | 37 |
| Photogrammetry sample (meshopt, KTX2) | 9,700 | 2.0 ms (0.9 to 12.1) | 130 ms (32 to 180) | 67 |
| 3D BAG (meshopt, integer positions) | 66,000 | 3.3 ms (0.6 to 8.6) | 653 ms (39 to 1,538) | 200 |

29 of each 30 fast builds took a pool object (the first one of a tileset is built the long way: it is the
largest time of each row). Both ways give the same mesh: the same number of vertices on every tile compared,
and the same extent to the millimetre, except on 3D BAG, where the importer's objects are 0.2 to 0.6 m off:
Blender keeps an object's matrix in float32, and the importer leaves the node's 6,365 km in it.

### The hand-over: the main thread's turn

Round 9 left 1 to 2 ms of the main thread per tile handed over, and called it the binding's. The binding's
source says where it comes from: `Tileset.load_tiles` lets go of Python's lock, and its
`prepare_in_main_thread` takes it back for each tile. Each time, the main thread queues for the lock behind
the load threads that are in Python preparing other tiles.

The binding cannot hand several tiles over in one call, and on the Python side there was nothing to batch:
the tiles gathered while the view moves are already taken in one list. What the add-on can do is keep the
lock free while the hand-overs last. The main thread takes a turn (`native_backend.main_turn`) around
`load_tiles` and around the builds of gathered tiles; a load thread that is about to prepare a tile, or is
between two steps of one, waits for the turn to end (on an event: waiting lets go of the lock), a quarter of
a second at most.

Google 3D Tiles over Rome without a window: the add-on's own step (`ui.stream_tick`) 20 times a second for
the scene camera, at 3,000, 1,200 then 400 m, each until its view is complete, 30 ms of rest between two
steps for what Blender does there. Seven runs with the turn and seven without, alternated; medians of the
runs (smallest to largest):

| | Without | With the turn |
|---|---|---|
| Wait per tile handed over (`load_tiles` less its Python, per tile; median of a run), all views | 2.83 ms (2.12 to 3.52) | 1.89 ms (1.46 to 2.26) |
| ... at 3,000 m | 2.23 ms (2.12 to 3.06) | 1.82 ms (1.26 to 2.55) |
| ... at 1,200 m | 2.72 ms (1.42 to 2.94) | 1.46 ms (1.21 to 2.07) |
| ... at 400 m | 4.20 ms (2.81 to 5.08) | 2.34 ms (1.89 to 3.05) |
| View complete after, 3,000 m | 26.1 s (18.3 to 29.7) | 24.1 s (21.0 to 45.1) |
| ... 1,200 m | 14.0 s (7.4 to 16.8) | 12.0 s (9.7 to 16.2) |
| ... 400 m | 13.8 s (9.1 to 17.4) | 12.8 s (10.4 to 17.6) |
| The three views in all | 53.0 s (35.8 to 60.3) | 50.4 s (43.5 to 75.9) |
| A build, median of a run | 1.84 / 1.63 / 1.44 ms | 1.70 / 1.51 / 1.53 ms |
| A load thread's time on a tile, waits included | 180 / 137 / 87 ms | 200 / 164 / 132 ms |

2,788 tiles are built in every run. The wait is a third shorter, and the two ranges hardly meet. It is not
gone, and not paid once a step: a load thread in the middle of a tile only stands aside between two steps of
its preparation, and the requests' own Python (the accessor) does not wait at all. The views are complete as
soon: 2.6 s sooner in the median of 53, inside the spread of either side (one run with the turn took 76 s,
with everything in it twice as slow: the machine). So no longer load, which is the rule for work moved
between threads, and it is kept: on, with `native_backend.MAIN_TURN` to switch it off.

These runs have no window. In a window the runs could not be told apart that night: its steps came once a
second whatever the code (the code of `a65eea2` too), with two other Blender windows in use on the same
graphics card. Worth measuring again in a window on a quiet machine.

### 3dtiled lean buildings

3dtiled serves the Overture Maps buildings of the whole Earth (`https://3dtiled.iconem.com/buildings/tileset.json`).
`lean=1` in the query drops the normals, the feature ids and the attribute table: 16 bytes a vertex instead of
32. `lean=normals` drops the normals and keeps the ids and the table. Since the night of 4 December the
server also welds a lean tile's vertices: 40 % fewer (the walls of a building share their corners). Without
normals, the load thread marks the edges sharper than 50 degrees (`native_mesh._topology`, the same edges as
Blender's `set_sharp_from_angle`), so it has more to do. Blender's main thread has less: no custom normals to
set, and fewer vertices. So the question was which side wins.

Streamed without a window, as in the hand-over runs above: the add-on's own step 20 times a second for the scene
camera, over Paris and over Manhattan, at 600 m 45 degrees down and then at 250 m looking ahead, each until
its view is complete. Each run started with an empty private cache (cold), then a second run read the cache it
had filled (warm). Plain and lean tiles were alternated run after run, 7 runs a side, *Read feature metadata*
off. Medians of the runs, smallest to largest. A tile's build is `_build_native_tile` on the main thread. Its
load is everything its load thread does once the tile is downloaded, from cesium-native's decoding to the
hand-over arrays:

| Per tile | Paris, plain | Paris, `lean=1` | Manhattan, plain | Manhattan, `lean=1` |
|---|---|---|---|---|
| **Main thread: build**, cold | 1.17 ms (0.99 to 1.44) | **0.78 ms** (0.70 to 0.87) | 1.16 ms (1.09 to 2.36) | **0.76 ms** (0.75 to 0.85) |
| ... warm | 1.12 ms (0.99 to 2.26) | **0.77 ms** (0.68 to 0.97) | 1.15 ms (1.10 to 1.65) | **0.75 ms** (0.70 to 0.86) |
| Main thread: wait at the hand-over, cold | 0.40 ms (0.31 to 0.44) | 0.35 ms (0.29 to 0.43) | 0.27 ms (0.26 to 0.49) | 0.28 ms (0.26 to 0.32) |
| **Load thread**, cold | 6.3 ms (5.6 to 7.5) | 5.6 ms (5.2 to 7.7) | 6.2 ms (6.1 to 15.7) | 6.3 ms (6.1 to 7.8) |
| ... warm | 20.4 ms (17.4 to 49.7) | 29.5 ms (26.0 to 36.0) | 13.9 ms (11.9 to 19.4) | 27.1 ms (25.7 to 29.9) |
| ... of which edges and sharp edges, cold / warm | 2.4 / 4.9 ms | 3.9 / 14.8 ms | 2.8 / 4.1 ms | 4.8 / 13.8 ms |
| ... of which normals, cold / warm | 1.2 / 4.5 ms | none | 1.2 / 3.0 ms | none |
| Builds of both views (264 and 259 tiles), cold | 528 ms (490 to 691) | 349 ms (326 to 391) | 395 ms (378 to 864) | 276 ms (266 to 321) |
| Both views complete, cold | 44.7 s (41.8 to 48.5) | **37.3 s** (34.3 to 52.0) | 44.7 s (39.2 to 49.1) | **40.2 s** (33.6 to 43.2) |
| ... warm | 23.7 s (23.1 to 27.9) | 22.4 s (22.1 to 23.1) | 23.2 s (23.1 to 25.6) | 22.8 s (22.6 to 23.2) |
| Disk cache afterwards | 772 MB | 344 MB | 585 MB | 269 MB |

With `transform=meshopt` on both sides, the same seven runs: a build takes 0.81 ms where it took 1.06 (Paris)
and 0.76 where it took 1.11 (Manhattan); cold views complete in 35.0 s against 36.9 and in 33.7 s against 41.8;
the cache holds 148 MB against 237 and 126 against 193. With *Read feature metadata* on, `lean=normals` against
the plain tiles, 5 cold runs a side: a build takes 1.16 ms (1.00 to 1.18) against 1.47 (1.35 to 2.01) over Paris
and 1.11 (1.01 to 1.22) against 1.45 (1.40 to 1.55) over Manhattan. The load thread takes 23 and 26 ms a tile
against 18 and 17, and the views complete in 39.1 s against 43.6 and in 35.9 s against 43.1.

Where the load thread's time goes, one thread, nothing else in Python: 18 tiles of both cities as served, each
read by cesium-native, made into the add-on's payload and built into a Blender mesh, 9 rounds with the variants
alternated. Sums over the 18 tiles of each tile's median:

| One thread, 18 tiles | Plain | `lean=1` | Plain, meshopt | `lean=1`, meshopt |
|---|---|---|---|---|
| Vertices (triangles: 1.37 M on every side) | 2.48 M | 1.46 M | 2.48 M | 1.46 M |
| On the wire / decoded | 26.6 / 99.9 MB | 16.6 / 39.9 MB | 10.8 / 23.7 MB | 5.9 / 11.9 MB |
| Main thread: build | 40.7 ms | 32.7 ms | 40.8 ms | 33.1 ms |
| Load thread: cesium-native's reading (C++) | 51.6 ms | 22.0 ms | 104.0 ms | 43.4 ms |
| Load thread: the payload (Python, numpy) | 229.4 ms | 259.7 ms | 291.9 ms | 291.3 ms |
| ... of which edges, and sharp edges for lean | 115.1 ms | 212.9 ms | 119.5 ms | 216.6 ms |
| ... of which normals | 41.3 ms | none | 58.4 ms | none |
| ... of which centring the positions | 30.4 ms | 17.0 ms | 33.2 ms | 18.6 ms |
| Load thread in all | 281 ms | 282 ms | 396 ms | 335 ms |

Sharp edges are the lean tile's extra work. On the plain tiles' own arrays, `_topology` takes 112 ms for the
edges alone and 201 ms with the sharp edges. So in a lean tile about half of the 213 ms is sharp edges: face
normals for every triangle, then one comparison for each edge that two faces share (1.31 M of the 2.77 M edges;
454,000 of them come out sharp). Alone, in one thread, it is offset by what goes away: the normals, and the
work cesium-native and the centring do on 40 % fewer vertices. In the streamed runs the load threads prepare tiles
side by side and wait for Python's lock. Cold, they wait for the downloads too, and a lean tile costs about the
same. Warm, tiles come off the disk faster than the threads prepare them, and `_topology`'s numpy calls wait
longer for the lock: 30 ms a tile instead of 20 over Paris. The main thread hardly waits longer for it
(0.92 ms at the hand-over against 0.91 over Paris, 0.98 against 0.82 over Manhattan), and the views are
complete as soon.

Can the sharp edges be skipped? No. The same stills over Paris in EEVEE, plain, `lean=1`, and `lean=1` with no
edge marked sharp. The face-corner normals Blender shades with, compared with the plain tiles' on 30 tiles
(10.8 M corners):

| | `lean=1` | `lean=1`, no sharp edges |
|---|---|---|
| Corners off by more than 10 degrees | 5.3 % | 68 % |
| ... more than 30 degrees | 0.09 % | 61 % |
| Pixels off by more than 8 / 255, oblique / close view | 0.56 / 0.43 % | 6.8 / 8.1 % |

With sharp edges a lean tile looks like the plain one. The corners that differ are on round and many-sided
buildings, whose facets meet at less than 50 degrees: they shade smooth instead of faceted, which looks
better if anything. Without sharp edges every building is shaded like a pillow, and long roofs show dark
smears. Now that the vertices are welded, the sharp edges are what keeps a wall flat (since 6 December flat
shading does, see [below](#lean-buildings-shaded-flat)).

So the add-on asks for lean tiles (`aggregate.buildings_url`): `lean=1` while *Read feature metadata* is off,
`lean=normals` while it is on. Only a 3dtiled server's `/buildings/tileset.json` gets it, and only when its
query does not say `lean` already (`lean=0` keeps the full tiles). Ticking *Read feature metadata* changes the
URL, and the stream starts again with the feature ids. The main thread builds each tile about a third sooner.
The load threads spend about as long on it cold and longer warm. Views are complete 4.5 to 7.4 s sooner cold,
and the cache is less than half the size.

Earlier the same night, before the server welded the vertices, the lean tiles had as many vertices as the plain
ones, and every wall its own. Three runs a side gave no clear gain then. A build took 1.15 ms against 1.29
over Manhattan (and varied too much over Paris to say). The load threads took 20 % longer to twice as long. The
views were complete in about the same time: 46.0 s against 45.7 over Paris, 42.7 against 46.6 over Manhattan.

### Lean buildings shaded flat

A day later the sharp edges went: a tile without normals and without a texture is now shaded flat, as glTF
asks, and the load thread works out only its edges. On the 18 tiles, one thread, `_topology` takes 107 ms
instead of 193, a tile's whole payload 151 ms instead of 235, and Blender needs 6.2 ms instead of 24.9 to
work out the normals it shades with (it does that at the first draw, on the main thread). Streamed, the load
thread's CPU time per tile drops from 4.6 to 3.1 ms over Paris cold. The stills match the plain tiles to the
pixel. The measurements, the rule for textured tiles, and whether to copy normals a tile gives: [glTF to
Blender, "Normals and shading"](/dev/gltf-to-blender#normals-and-shading).

So the edge step did not cost more because of the welded vertices. Finding the edges takes about 106 ms
either way (the sort is over the 4.12 M face corners, welded or not). The extra 86 ms was the sharp-edge pass,
which ran only because the normals were gone: face normals for every triangle (55 ms), the angle at each edge
two faces share (20 ms), counting faces per edge (8 ms). Shaded flat, the pass does not run. Blender does not
split the welded vertices again either way: the sharp marks, or the flat faces, do that job.

**Welding, with flat shading.** It is still worth it. Against the plain tiles: 1.46 M vertices instead of
2.48 M, a tile built in 0.74 ms instead of 0.96 over Paris (0.78 against 1.03 over Manhattan), 3.1 ms of load
thread CPU instead of 4.4 (3.8 against 5.3), a cache of 344 MB instead of 772 (269 against 585), views
complete in 37.7 s instead of 44.3 cold (37.0 against 42.2). Flat shading does not care which faces share a
vertex, so welding costs nothing in look.

**Meshopt for 3dtiled streams.** With `transform=meshopt` on the lean tiles, 5 runs a side alternated: views
complete in 33.5 s instead of 37.2 over Paris cold (29.6 to 35.0 against 35.2 to 40.6), 33.7 instead of 37.8
over Manhattan; warm, in 21.9 s against 22.0 and 22.4 against 22.3. The cache holds 148 MB instead of 344 and
126 instead of 269. A tile's build is the same (0.72 against 0.78 ms); its load thread takes 0.9 ms more cold
for the decoding (4.7 against 3.8 ms). The server's side, timed on 36 tiles of four towns asked for the first
time (each answer is kept, so the first request is the cold one): the first byte of a meshopt tile comes 2 ms
later than of a plain one (median; -58 to +89), and of a lean one 1 ms sooner; warm, both in 27 to 28 ms.
The compression costs the server nothing measurable, and a lean meshopt tile is 400 kB on the wire against
1,044 kB.

On an aggregate set's member, Dresden's LoD2 buildings through 3dtiled's I3S stream (`lean=1`, 5 runs a
side): 8.5 s instead of 12.4 cold (8.1 to 8.9 against 11.2 to 12.9), 1.7 s warm both ways, a cache of 34 MB
instead of 118. That stream converts every request again (`cache=none`): meshopt adds 15 ms to its first
byte (59 against 43 ms) and the whole answer comes sooner (82 against 182 ms, plain).

So meshopt is the default for the add-on's 3dtiled buildings since 6 December (`aggregate.buildings_url`
asks `transform=meshopt` next to `lean`, unless the query says `transform`). An aggregate set
cannot have it from the add-on alone: its tileset hands out its members' URLs as they are, and neither
`transform` nor `lean` is passed on to them (checked on `opendata`, `cities` and `buildings-3d`). In `cities`
26 of 58 members are 3dtiled `/stream` URLs that could take them (a 27th goes through `/proxy`, which gets nothing); the 31 others are the producers' own
tilesets, which 3dtiled does not touch. An aggregate entry can now ask for them (*Pass Stream Settings to
Members*, with *Compression*: `aggregate.forward_url` puts `lean` and `transform` on the aggregate's
request); they reach the members once the server adds them to the `/stream`, `/convert` and `/buildings`
URLs it hands out, which a 3dtiled branch does (not deployed yet).

**`lean` beyond the buildings.** The `/stream` members take `lean=1` (3dtiled has it for every mesh stream
since 4 December). What their tiles carry, plain: New York's buildings (I3S) no normals, three vertices a
triangle; Dresden's buildings normals in a wrong frame (see the page above); Brest's photomesh smooth normals
and a texture, three vertices a triangle. `lean=1` welds them: 2.7 to 4.5 times fewer vertices for the
buildings, 1.8 times for the photomesh, and 1.9 to 4.6 times fewer bytes on the wire (Dresden 1,619 kB to
354, New York 1,518 to 356, Brest 1,759 to 910). The buildings then shade flat; the photomesh loses its
normals for the smooth shading split at 50 degrees, as Google's tiles have. Worth it for the building
streams, and worth trying on photomeshes; it needs the aggregate to pass `lean` on, as for meshopt.

### What is left

- The hand-over still costs 1.5 to 2.3 ms a tile. Handing several tiles over in one call is the binding's
  to do.
- A load thread still spends 90 to 200 ms on a tile over Rome for a few milliseconds of work: the wait for
  Python's lock, which only fewer and larger numpy calls, or the same work in C++, would shorten.
- Sharp edges of a mesh without normals, and the range of a number column (above). Sharp edges are now about
  half of a lean building tile's load time (3dtiled lean buildings, above): fewer numpy passes over the face
  normals would make warm streams cheaper on the load threads.

## Tile materials from a template

The first textured tile of a tileset gets its material built node by node and dressed by every setting
that is on (clip, color correction, terrain blending). A copy of it is kept. Each later tile starts from a
copy of that copy (0.2 ms) and takes its own image. The settings still run on it and find their nodes in
place. Voxels, tiles with metadata, and scenes with Shared shader nodes, X-ray or Shadeless are built the
long way, and so is every tile when *Tile materials from a template* is off (LOD / Streaming > Viewport
Performance; also in Preferences > Developer). Point tiles, splat tiles and tiles without a texture have
templates of their own, and a tileset's raster overlays have their nodes in its templates.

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

**Measured again on 8 December 2026** (add-on at `efbdb66`, official Blender 5.3.0, the same laptop, one
window in front, session unlocked, no other Blender; 1.5 GB of video memory was already taken by other
programs). The script of the first measurement was lost, so this is a new one and its numbers do not compare
with the 150 and 100 above: Google 3D Tiles over Rome, the view at 3,000, 1,200 and 400 m for 40 s each,
again and again for 20 minutes, with the 3D view asked to redraw 20 times a second. Counted per 30 s, median
(lowest to highest):

| Minutes | Redraws per 30 s | Event-loop lag, median of each 30 s | Memory (working set) | Video memory, whole GPU |
|---|---|---|---|---|
| 0 to 5 (loading) | 86 (53 to 406) | 199 ms (4 to 427) | 7.0 GB (4.6 to 7.4) | 3.7 GB (3.4 to 3.9) |
| 5 to 10 | 80 (55 to 106) | 238 ms (178 to 358) | 7.4 GB (6.8 to 7.8) | 3.5 GB (3.4 to 3.9) |
| 10 to 15 | 71 (56 to 126) | 276 ms (137 to 322) | 7.7 GB (7.1 to 8.1) | 3.4 GB (3.3 to 3.8) |
| 15 to 20 | 80 (67 to 110) | 228 ms (162 to 333) | 7.9 GB (7.2 to 8.2) | 3.4 GB (3.3 to 3.9) |

- **No slowdown over the 20 minutes shows**: the last five minutes redraw as often as minutes 5 to 10, and
  the spread within each five minutes is wider than any difference between them.
- Memory still grows, by about 0.9 GB between the first and the last five minutes. Datablock counts are
  level: 2,344 objects from minute 2, one step to 2,424 at minute 11, 3,180 then 3,260 images.
- The viewport is slow all along on this walk: under 3 redraws a second with 1,000 to 2,200 tiles in the
  view layer and the 4 GB of video memory nearly full. Whether the full video memory is the cause was not
  tested. One 30 s count reached 406 redraws, with 936 tiles shown.
- The 30 s counts straddle the 40 s views, so the three heights are not told apart.

### To test: do other kinds of tilesets slow down or fill the memory?

Done on the evening of 8 December 2026: see [the six walks](#measured-six-walks-of-14-minutes) below. What
follows is the plan as it was written that morning.

The walk above is one tileset, Google 3D Tiles: meshes with one JPEG texture each, in a tree cesium-native
unloads by itself. It says nothing about the others, and the 0.9 GB of growth it shows is not explained.
Three kinds are worth the same 20 minutes each, for these reasons:

- **Point clouds** (3dtiled COPC and Potree streams, 3D Tiles `pnts`): no texture, but large vertex
  attribute arrays, and tiles are added on top of their parents (`ADD` refinement) instead of replacing
  them, so far more tiles stay loaded at once.
- **Meshes through 3dtiled** (I3S and glTF 1.0 converted on the way, the aggregate sets): many datasets
  under one tileset, each with its own Empty, materials and images; a walk across them opens tileset after
  tileset, where the Google walk stays in one tree.
- **Other photomeshes** (Lyon, Helsinki, a share link): larger textures per tile than Google's, so the video
  memory fills sooner; whether a full video memory is what keeps this walk under 3 redraws a second is not
  tested either.

How: the same script with another library entry and three view distances that fit the dataset, alone on the
machine, the window in front, the session unlocked; one line per 30 s with redraws, event-loop lag, working
set, video memory and datablock counts. A leak shows as memory or datablock counts that keep rising while
the same three views repeat; a slowdown as redraws falling between minutes 5 to 10 and 15 to 20 by more than
the spread inside each. Run it once with the video memory free at the start, to tell the two apart.

How the redraws are asked: a timer tags the 3D view for redraw 20 times a second, and Blender draws when it
gets to it. Left alone, Blender redraws only when something changes (a tile arrives, the view moves), so a
count without the tags measures how often tiles arrive as much as how fast the viewport is. The tags make
the count a measure of what the viewport can do; they do not make it faster, and the event loop still
lagged 230 ms (median) behind the timer.

**Also to look at, noted on 8 December 2026:** Blender windows left open on Google 3D Tiles, zoomed in over
Paris, stalled while panning that morning. The Wi-Fi then gave 3.5 to 6.5 Mbit/s (two 25 MB downloads, at
0.4 and 0.8 MB/s), on a machine that was otherwise idle (CPU at 1 %, 10 GB of memory free, disk idle), and a
headless load of the same place had 636 tiles in after three minutes without being complete. The slow
network may be all of it. It is not shown: nothing was measured in those windows. Repeat on a fast network,
in a window, panning a kilometre at a time, before concluding either way.

### Measured: six walks of 14 minutes

The evening of 8 December 2026, add-on at `3054884`, official Blender 5.3.0, the same laptop (4 GB of video
memory), one window in front, session unlocked, no other Blender, 0.5 to 0.7 GB of video memory taken by
other programs before each start, 12 GB of memory free, and a network at about 84 Mbit/s (20 MB in 1.9 s),
against 3.5 to 6.5 Mbit/s that morning. One Blender per walk, one after the other, 14 minutes each instead
of 20 to fit the evening. The 3D view is asked to redraw 20 times a second, so 600 per 30 s is the most a
count can be, give or take the timer. Three distances of 40 s each repeat every 2 minutes, so memory is
compared at the same point of each round. Redraws per 30 s: median (lowest to highest) of each third of the
run.

| Walk | Redraws per 30 s: first, middle, last third | Memory (working set) after loading, then at the end | Video memory, whole GPU, at the end | Tile objects |
|---|---|---|---|---|
| Google 3D Tiles over Rome, 3,000, 1,200 and 400 m (that morning's walk) | 492 (360 to 1,124), 512 (324 to 585), 443 (321 to 592) | 5.4 GB at minute 3, 5.5 to 5.7 GB at the end | 3.4 GB | 1,230 to 1,788 |
| Google 3D Tiles over Paris, the view at 400 m sliding 1.5 km each way at 25 m/s | 216 (135 to 695), 378 (159 to 614), 611 (234 to 657) | 4.6 GB at minute 1, 5.0 GB at the end | 3.1 to 3.4 GB | 780 to 1,270 |
| A photomesh as 3D Tiles (Strasbourg 2022), 3,000, 1,200 and 400 m | 650 (609 to 895), 612 (591 to 673), 637 (598 to 671) | 5.75 GB at the closest view of round 2, 5.82 GB at the last | 3.7 GB | 211 to 315 |
| Meshes through a 3dtiled aggregate set (`cities`, over Helsinki), the same distances | 762 (621 to 920), 769 (611 to 902), 796 (596 to 889) | 4.28 GB at the closest view of round 1, 4.31 GB at the last | 3.1 GB | 199 to 269 |
| Splats through 3dtiled (a city capture, 259 million splats), 1,400, 560 and 175 m | 606 (545 to 805), 600 (560 to 629), 593 (554 to 633) | 3.73 GB at the closest view of round 2, 3.82 GB at the last | 2.7 to 2.8 GB | 119 to 155 |
| A point cloud through 3dtiled (one 1 km COPC tile of a national LiDAR), 1,700, 700 and 220 m | 620 (601 to 715), 621 (598 to 624), 620 (592 to 624) | 1.48 GB at minute 1, 1.48 GB at the end | 2.3 GB | 18 |

- **No slowdown over time in any of the six.** The last third redraws as often as the first, within the
  spread. The Paris walk gets faster as it goes: the first passes load the strip, the later ones find it
  loaded.
- **No leak shows in 14 minutes.** Memory rises while tiles load, then repeats round after round at the same
  values: 0.03 GB more at the end for the aggregate set, 0.07 GB for the photomesh, 0.09 GB for the splats
  over six rounds, none for the point cloud. Datablock counts are level after the first rounds in all six
  (objects, meshes, materials and images each reach their count by minute 3 and stay there; one step of 32
  on the Paris walk at minute 10).
- **The slow viewport of that morning was the machine, not the walk.** The same Rome walk gave 80 redraws
  per 30 s in the morning and 440 to 510 in the evening, with the event loop 3 ms behind the timer (median)
  instead of 230 ms. In the morning the video memory held 3.7 of 4 GB from the start and the network was
  slow; in the evening it started at 0.5 GB. Which of the two did it is not separated. The morning's
  0.9 GB of growth did not repeat: 0.2 GB between minute 3 and the end.
- **Panning over Paris did not stall** on this network: the slowest 30 s had 135 redraws, the longest pause
  of the event loop was 2.0 s while the strip first loaded, and 0.2 to 0.5 s in the last third. That fits
  the slow Wi-Fi as the cause of the stalls seen that morning; it does not prove it, since the video memory
  was also free this time.

Not shown by these runs:

- The point cloud walk is too light to conclude from: 18 tiles, 1.5 GB. A point cloud of hundreds of tiles
  got its own run the next morning: see [below](#measured-a-heavier-point-cloud).
- One dataset per kind, 14 minutes each. A walk across many datasets of an aggregate set, opening one after
  the other, was not done: this one stayed over one city.
- With the video memory nearly full at the start (the morning's state), none of the five other kinds was
  run.
- **Two runs loaded nothing.** The first Paris run and the first Rome run of the evening stayed on
  *Streaming…* for their 14 minutes with no tile at all, while the one-minute trials 15 minutes before and
  the reruns after them loaded normally, and the four other walks in between were fine. No error was kept:
  the console output was not saved. The numbers above are the reruns. The script now records the backend's
  last error, so a repeat would say why.

  What a test on 9 December adds: when the first request of a tileset fails (tried with a key Google
  refuses, which answers 400), the add-on shows exactly this. The error goes to the console only, the panel
  keeps *Connecting…* or *Streaming…*, the error count stays at 0, and the stream waits for good. So the two
  empty runs fit a first request to Google that failed or never answered; why it would have, twice in one
  evening and not in the runs around them, is still not known. Google's answers kept in the HTTP cache do not
  explain it: the root tileset is not kept past its request. Since that day the entry shows the error and the
  tileset is started again every 15 s, so such a run would now say why and would likely recover by itself.

### Measured: a heavier point cloud

The morning of 9 December 2026, the same script and laptop, add-on code as the evening before, one window in
front, session unlocked, no other Blender, 0.2 GB of video memory taken before the start. The network was
not measured that morning. A colour aerial point cloud of a city district as 3D Tiles (Tokyo Chiyoda), the
view at 2,070, 690 and 210 m, 40 s each, for 14 minutes.

| | First third | Middle third | Last third |
|---|---|---|---|
| Redraws per 30 s, median (lowest to highest), 600 the most | 550 (346 to 780) | 562 (518 to 596) | 539 (525 to 594) |

- 837 tile objects and 19.8 million points from minute 2 to the end.
- Memory (working set): 3.8 to 4.0 GB from minute 2, 3.90 to 3.94 GB in the last two minutes. It repeats
  round after round, as does the video memory (2.9 to 3.4 GB for the whole GPU).
- No slowdown and no leak in 14 minutes.
- **What this run does not exercise:** the same 837 tiles stayed loaded at the three distances, so it
  measures drawing a loaded cloud, not loading and unloading one. A cloud too large to hold at once was not
  walked.
