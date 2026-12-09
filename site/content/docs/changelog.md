---
title: "Changelog"
description: "What changed, newest first"
---

Dates are those of the commits. Versions are the tags on the Releases page; *Unreleased* is on the
main branch and not in a release zip yet.

## Unreleased

- **Library: Iconem's public projects.** A new entry under *3dtiled aggregate sets*, *3dtiled Iconem public
  projects* (set `iconem-public`): the heritage sites scanned by Iconem whose projects are public on
  app.iconem.com, 99 datasets in 24 projects on 9 December 2026 (Leptis Magna, Sudan, Iraqi Kurdistan,
  Armenia, Amphipolis, Damascus, Carthage, the Sacré-Cœur). Most are Potree point clouds the 3dtiled server
  streams as 3D Tiles. © Iconem.
- **A camera's lens shift is followed.** A stream that follows a camera loaded the tiles of the frame around
  the optical axis, whatever *Shift X* and *Shift Y* said: with a shift of half a frame, a third of the
  render had no tiles (63 % of the frame covered on a photomesh seen from 500 m; 58 % with the shift on Y;
  53 % with an orthographic camera). The frame is now the shifted one, for perspective and orthographic
  cameras: 100 % covered in the same four cases. Changing the
  shift now also makes the stream select again. See [Rendering](/features/rendering#lens-shift).
- **Library: *3D Tiles only* now streams each mesh from its producer's own server.** *3dtiled photomeshes
  worldwide, 3D Tiles only* asks the 3dtiled server for `direct=1`, its new parameter: the server gives the
  list of datasets, and every tileset and tile is fetched at the producer's address, with no proxy, repair
  or conversion in between (before, 93 of the 195 3D Tiles meshes came through the server's proxy). Left
  out: the other formats, the old tilesets with glTF 1.0 tiles, four hosts that want a key or a referrer,
  and the tilesets the server's own check found malformed, which only stream well through its repair (28 of
  the 195: 27 that refine from much farther than they should, and Basel 3D-Luftbild 2026, which only shows
  from very close). That leaves 167 meshes on 63 hosts on 9 December 2026. Streamed that way over Bochum, all 134 tiles
  came from the producer's host.
- **A tileset whose first request fails says so, and is tried again.** With a refused key, a wrong address
  or a server that is down, the panel stayed on *Connecting…* or *Streaming…* for good and the error went to
  the console only. The entry now shows the error icon and a line such as *Did not load: HTTP 400 (refused,
  check the key or the address)*, the status line says the same when nothing else streams, and the tileset
  is started again every 15 s, as a start that fails at once already was. The address is never shown: its
  query can hold a key. Checked without a window with a key Google refuses; not seen in a window.
- **Measured: a heavier point cloud, no slowdown and no leak** (837 tiles, 19.8 million points, 14 minutes,
  9 December 2026). See [Performance](/dev/performance#measured-a-heavier-point-cloud).
- **Measured: no slowdown and no memory leak over 14 minutes on six kinds of tilesets** (Google 3D Tiles
  over Rome and panning over Paris, a photomesh, a 3dtiled aggregate set, splats, a point cloud), on
  8 December 2026. The slow viewport of that morning's walk was the machine's state: the same walk redraws
  five to six times as often with the video memory free and a fast network. Not covered: a walk across many
  datasets, a full video memory. Two Google runs loaded no tile and were run
  again; the cause is not known. See [Performance](/dev/performance#measured-six-walks-of-14-minutes).
- **Blender's Allow Online Access is honoured.** While *Preferences > System > Network > Allow Online
  Access* is off, the add-on reaches no server on the internet: **Start** refuses the entries that need one
  and names them, and place search, the library's dataset counts and the wheel download are not asked. The
  first panel says so in red, with an **Allow Online Access** button that turns that Blender switch on (its
  tooltip says so). Files on disk and servers on
  this computer still work. **If your tilesets stop starting after this update, that switch is off in your
  Blender:** turn it on. See [Installation](/guide/installation#allow-online-access).
- **Markers for the datasets not loaded yet are on by default**, so a set's dots and footprints show from
  far away as soon as it starts. A tileset already in a scene keeps the setting it had.
- **Frame Selected (Globe) is out of the View menu.** It stays in the Globe Navigation panel and on
  Numpad period.
- **Globe Navigation: the planet no longer gets squashed.** After some twenty moves the Globe could come out
  stretched along one axis, then twice as much at every further step, and *Reset Globe* only helped for a
  while. Blender keeps an object's three scale factors in single precision, so they differ in their seventh
  digit, and levelling the Globe after each move squared that difference. The Globe's matrix is now kept a
  rotation with one scale whenever it is written. Reproduced and checked in a test of 50 moves, and on a
  Globe in Blender 5.3; not yet over a long session by hand.
- **Search place: a second try, then Nominatim.** Photon's public geocoder answers "503 Service Temporarily
  Unavailable" now and then, and the search failed with it. The add-on now asks Photon twice, then
  OpenStreetMap's Nominatim, and the status line says which one answered. *Fallback Geocoder* in the
  preferences holds its address; empty turns it off.
- **Footprints: a line says why outlines are missing.** Outlines are drawn for the datasets that have an
  Empty, which without *Also the datasets not loaded yet (beta)* means the loaded ones only: on a large set
  seen from far away, none. The box now says `12 of 108 outlines: tick the box below for all`, or *This set
  gives no footprints* when the server sent none (a set made from a manifest of links, for one).
- **The slowdown over a long session no longer shows.** In November the viewport lost a third of its
  redraws over 20 minutes on Google 3D Tiles over Rome. Measured again on 8 December on the same walk, the
  last five minutes redraw as often as minutes 5 to 10 (80 per 30 s both, with 20 redraws asked a second).
  Which change removed it is not known, and the first measurement's script is lost, so the two counts do not
  compare. Other kinds of tilesets were not measured: see
  [Performance](/dev/performance#not-explained-yet).
- **Library: the *3D Tiles only* cut of the worldwide photomeshes is back as its own entry**, first as
  `photomeshes-world` with `format=3dtiles&upgrade=0` on 8 December 2026 (the 3D Tiles, without the old ones
  with glTF 1.0 tiles the server converts), then with `direct=1` the day after: see above.
- **Library: the worldwide photomeshes in two halves by size.** The 3dtiled server now splits its
  `photomeshes-world` set at 50 km, as terrain viewers do. *3dtiled photomeshes worldwide, under 50 km*
  (`photomeshes-world-small`, 1,404 meshes on 8 December 2026) and *3dtiled photomeshes worldwide, 50 km and
  wider* (`photomeshes-world-large`, 17) replace *3dtiled city photomeshes worldwide* and its *3D Tiles only*
  cut (the cut came back as an entry, see above). A mesh of unknown size is in the small half. A scene saved with the old entries keeps working: the whole set is still served.
- **Names from a schema kept in its own file.** The `NAME` semantic that names a dataset's Empty or a tileset
  was only read from a schema inside the `tileset.json`. A schema behind `schemaUri` is now fetched too, once
  per session, when the tileset uses metadata. The `tileset.json` waits for it, 8 s at most; without an answer
  the names fall back to `name`, as before. Checked in Blender 5.3 on a local test tileset, not on a public one.
- **Library: heritage sites.** *3dtiled heritage sites, meshes* joins the 3dtiled aggregate sets: 35
  georeferenced meshes of monuments and archaeological sites on 7 December 2026 (Giza, Palmyra, Pompeii, Rapa
  Nui, Kyoto from old air photos), with a few point clouds. Most licences are not stated: check each one.
- **Vertical off: Reset Globe is the advised button.** The red *Vertical off* warning in the first panel
  now sits beside *Reset Globe* instead of *Reset Vertical*, and the Globe Navigation panel highlights
  *Reset Globe* while the vertical leans. It puts the Globe back at the scene origin, 1:1, +Z up, from any
  view; *Reset Vertical* stays in the Globe Navigation panel for levelling without moving the picture. See
  [Beta features](/features/beta).
- **Ready for `use_nodes` going away.** Blender 5.x deprecates `use_nodes` on materials, worlds and
  scenes (always on) and announces its removal in 6.0. The add-on no longer reads or sets it where it is
  missing. Not run on a 6.0 build yet.
- **Frames rendered before their tiles had loaded are listed.** A frame that reaches *Max wait* was only
  named in the system console. The Render panel now lists them in red (`Max wait reached on 2 frames`,
  `1 (14 tiles), 3 (settling)`) for F12, Ctrl+F12, the command line and *Render converged animation*,
  which also ends on a warning instead of "Rendered n frames", and whose console line was missing. A
  command-line render prints the list once more after its last frame. The list is cleared when the next
  render starts. See [Rendering](/features/rendering#animations-that-wait-for-their-tiles).
- **Dataset footprints.** A tileset of tilesets that gives each dataset's extent on the ground
  (`extras.footprint`, a GeoJSON polygon in degrees, with `extras.heights` when known, as 3dtiled's aggregates
  now do) gets an amber outline per dataset next to its dot: a few pixels wide at any distance, on the
  ellipsoid at the dataset's lowest height (0 when that is padded beyond -500 to 9,000 m), its long edges following the curve of the Earth, gone behind the
  globe and faint behind tiles, and moving with the dataset's Empty. **Footprints** in *Markers - datasets
  locations* turns them off. The dots stay, for every dataset. Built once and again only on a change: 0.1 ms
  of each redraw for 1,000 datasets. The dots, too, now catch up within a second when a dataset's Empty is
  moved or hidden, even if nothing else redraws the view. See [Several
  tilesets](/features/several-tilesets#a-tileset-of-tilesets).
- **3dtiled set sizes from the server.** The built-in 3dtiled sets no longer carry a dataset count in their
  name: the sets grow. When the library picker opens, it asks the server in the background, once a session,
  for `/aggregate/demo.json` (every set's size in one request) and, for an entry with filters (`format=`,
  `max_km=`), the set's `index.json`. Rows show the count when it came, in front of the name (`(1,031) 3dtiled
  city photomeshes worldwide`), tooltips the count by format, and
  an aggregate entry's panel the same (asked once a session per set); offline, no count. Nothing is asked
  while Blender draws.
  The *3D Tiles only* entry is now a cut of `photomeshes-world` (`format=3dtiles`, 227 meshes on 7 December)
  instead of `open`: nothing is converted on the way. See [Several
  tilesets](/features/several-tilesets#a-3dtiled-aggregate-set).
- **Demo samples in the library picker.** Thirteen public tilesets, one or more of each kind, need no library
  file, key or token: photomeshes of Brandenburg's towns, Helsinki, Lyon (2023), Luxembourg (2020) and Lille
  (2020 and 2016), Spain's urban cores (IGN), the 3D BAG buildings, Dublin's LiDAR (a COPC file streamed by
  3dtiled, placed with `&crs=EPSG:29902` since it carries no CRS), a colour point cloud of Tokyo's Chiyoda ward
  (through 3dtiled's proxy; it replaces Yamanashi's, a minute to load), Cesium's splat and i3dm samples, and the
  GeoTOP voxels of Amsterdam. The b3dm of Lyon, Luxembourg and Lille 2016 hold glTF 1.0, which cesium-native
  does not read: their entries go through 3dtiled's `3dtiles-tools` upgrade route, which rewrites each tile as
  glTF 2.0 on the fly (the server keeps each rewritten `tileset.json` for an hour, as for its streamed clouds, but
  not the tiles, so a first view takes longer). Heritage scans in a local frame
  are not among them; the 3dtiled Open Heritage 3D set (441 scans, *local frames* in its name) is a built-in
  aggregate entry, and its notes, the row's tooltip, start with *Not georeferenced*. One more, Google Photorealistic 3D Tiles,
  holds `key=YOUR_API_KEY` in its URL: Start refuses it with a message in the panel, and sends no request, until
  the placeholder is replaced by a key. Each is under a licence that allows reuse (CC BY 4.0, Licence Ouverte
  2.0, dl-de/by-2-0, CC0, Apache-2.0); the credit, and a town to set the origin on, are in its notes. See
  [Demo samples](/features/libraries-and-local-files#demo-samples).
- **An entry's notes stay in sight.** A tileset added from a library keeps the entry's notes (content, licence,
  credit): an info button beside **Type** in its **Properties** shows them as its tooltip, and in a popup on a
  click. They are saved with the scene and copied by Copy Setup.
- **Per-instance feature ids read from the tile.** An instanced tile's feature ids and table are those its
  node's `EXT_instance_features` names, with the binding's new `Node.ext_instance_features` (fork branch
  `batch/bindings`, not in a wheel release yet). Older wheels keep the guess (one property table, the first
  `_FEATURE_ID_n` or the instance index). See [glTF to Blender](/dev/gltf-to-blender#instancing).
- **3dtiled buildings: meshopt by default.** The buildings of a 3dtiled server are now asked for with
  `transform=meshopt` next to `lean`: views complete 3.7 s sooner from an empty cache over Paris, and the cache
  is less than half the size (148 MB against 344), for 0.9 ms more of decoding a tile on the load thread. A
  query that says `transform` is kept (`transform=` with nothing: uncompressed). See
  [performance](/dev/performance#lean-buildings-shaded-flat).
- **3dtiled aggregate: stream settings for the members.** An entry of type *3dtiled aggregate* can ask for its
  members' tiles compressed (**Compression**: *Meshopt* or *Original*) and, with **Lean Tiles (Buildings)**,
  lean (by what the scene reads; for untextured buildings, not photomeshes) with **Pass Stream Settings to
  Members**, off by default. They go on the aggregate's request and only have an
  effect if the 3dtiled server forwards them to the members it streams itself. The library filter is named
  *3dtiled Aggregate*; saved files and libraries are unchanged. See [Several
  tilesets](/features/several-tilesets#a-3dtiled-aggregate-set).
- **New built-in 3dtiled sets.** The library picker's public sets: `open` now holds 2,402 datasets, and two photomesh sets join it: `photomeshes-world` (1,031 city meshes) and `cities`
  (58 meshes their agencies publish). Three sets outside `open` join them, with a licence note:
  `restricted-meshes` (54 I3S meshes), `splats-world` (146 splat tilesets), `japan-pointclouds` (109 colour
  point clouds, CC BY 4.0) and `vendor-meshes` (320 vendor demo meshes), and `pointclouds-world` (401 point
  clouds, a cut of `open`). These sizes are those of 7 December 2026: the picker now asks the server for them
  (see below).
- **Composites of instanced tiles on the fast path.** A tile with several instanced nodes, or instanced
  nodes beside plain ones (a cmpt of an i3dm and a b3dm, or of two i3dm), went to Blender's importer: one
  object per instance. It is now one mesh drawn by Geometry Nodes, a part per instanced node and one for the
  plain nodes: 7.8 ms on the main thread for Cesium's `Composite` sample where the importer took 39 ms, the
  b3dm placed exactly. An instanced tile may now hold 4 million instances, up from a million (measured: 0.27 s
  of build, 1.6 GB at the peak). Found on the way, in cesium-native: a composite's b3dm `RTC_CENTER` also
  moves its i3dm instances, on both paths. See [glTF to Blender](/dev/gltf-to-blender#instancing).
- **Instanced tiles draw every instance.** i3dm tiles (3D Tiles 1.0) and glTF content with
  `EXT_mesh_gpu_instancing` (1.1) showed their first instance only on the fast path: one box of 25 on
  Cesium's samples. Each instance is now placed in double precision and drawn with Geometry Nodes, one mesh
  for the whole tile: 0.13 ms more on the main thread for 1,000 instances, 0.44 ms for 10,000, where Blender's
  importer took 0.23 s and 17 s. Per-instance metadata (i3dm batch tables, `EXT_instance_features`) colours
  and ramps like a mesh's. See [glTF to Blender](/dev/gltf-to-blender#instancing).
- **Coordinate precision.** Every way a large coordinate reaches Blender was checked, and is listed in
  [glTF to Blender](/dev/gltf-to-blender#coordinate-precision), with close-ups of the Pantheon before and after
  round 10's fix. One more path is fixed: a tile that goes to Blender's glTF importer (lines, for one) kept a
  Google node translation of 4,600 km in a float32 object, 0.28 m off (median, simulated), up to 0.81 m; that
  translation now moves into the tile's matrix in double precision: 0.1 mm. Found in cesium-native, not reported (3D Tiles 1.0
  formats): pnts `RTC_CENTER` and quantized pnts and i3dm positions are rounded to float32 (0.20 m, up to 0.35 m).
- **Tiles without normals and without a texture shade flat**, as glTF asks: 3dtiled's lean buildings, I3S
  building streams. The load thread no longer marks their sharp edges: a building tile's preparation takes a
  third less CPU (3.1 ms against 4.6 over Paris), and Blender works out its shading normals 4 times faster.
  The buildings look the same as the plain tiles, to the pixel. Textured tiles without normals
  (photogrammetry) keep the smooth shading split at 50 degrees. See [glTF to
  Blender](/dev/gltf-to-blender#normals-and-shading).
- **Video: tilt-shift on the Pantheon.** A 20 s orbit over Rome at f/0.001, on [Videos](/guide/videos#clip-pantheon_tiltshift)
  with its settings and timings, and in [Rendering](/features/rendering#tilt-shift-a-city-as-a-model).
- **Docs: upstream requests.** [Upstream requests](/dev/upstream) lists what the add-on needs from the projects
  it builds on (cesium-native, its Python binding, Blender's glTF importer, the 3D Tiles and glTF
  specifications, 3DTilesRendererJS): 6 requests still to open, the 24 we opened that are still open, 31 threads
  of others we commented on or follow, and 49 merged or closed, each with what the add-on does meanwhile. Read
  from GitHub on 4 December.
- **3dtiled buildings: lean tiles.** The Overture buildings of a 3dtiled server (`/buildings/tileset.json`)
  are now asked for without normals: `lean=1` while *Read feature metadata* is off (no feature ids or table
  either), `lean=normals` while it is on. The server welds their vertices (40 % fewer), the load thread marks
  sharp edges, and the buildings look the same. Blender's main thread builds a tile about a third sooner
  (0.77 ms against 1.16 over Paris and Manhattan). Views are complete 4.5 to 7.4 s sooner from an empty cache,
  and the cache is less than half the size. A query that already says `lean` (`lean=0`: the full tiles) is
  kept. See [performance](/dev/performance#3dtiled-lean-buildings).
- **Docs: tilt-shift.** [Rendering](/features/rendering#tilt-shift-a-city-as-a-model): Rome as a model on a
  table with Blender's own depth of field (an Empty on the subject, f/0.001, a camera 500 m up), and how to
  orbit it. A slide in the main deck, with the tile build and glTF to Blender slides from *Under the hood*.
- **Docs: a tileset that pages itself.** [Several tilesets](/features/several-tilesets#a-tileset-of-tilesets)
  explains the 990 km rule, and how a producer marks paging files (`extras.cell`) so they are never taken for
  datasets.
- **Google tiles were 20 cm off, vertex by vertex.** A glTF node can carry a translation, and a Google
  Photorealistic tile's is its place on Earth, 4,600 km over Rome. The reader applied it, then rounded the
  positions to float32 before subtracting the tile's centre: every vertex was moved onto a grid half a metre
  wide, 0.20 m on average and up to 0.38 m (measured on 532 tiles). Positions now stay in double precision
  until the centre is subtracted: under 0.01 mm. Tiles without a node transform are unchanged. See
  [Performance](/dev/performance#positions-were-rounded-too-early-20-cm-on-every-google-tile).
- **3D BAG, and tiles like it, take the fast reader.** Tiles whose positions are stored as plain 16-bit
  integers (`KHR_mesh_quantization` without the normalized flag, which meshopt tilesets such as 3D BAG use)
  were not read by the fast reader and went through Blender's glTF importer: 650 ms of the main thread a
  tile of 66,000 triangles, against 3.3 ms now. Draco, meshopt with normalized attributes and KTX2 tiles
  already took the fast reader (counted on public tilesets). See
  [Performance](/dev/performance#fast-reader-vs-gltf-importer).
- **Tiles are read in fewer passes.** What round 9 did for colours, for the rest: positions, normals,
  triangles, UVs, overlay coordinates, edges, splat rotations and scales, point columns. The same numbers to
  the bit, in a third to a half of the time in the load threads: a tile of 100,000 points 6.5 ms instead of
  17.4, of 128,000 splats 14 ms instead of 36, a mesh tile of 33,000 triangles with normals and overlays 6.3 ms
  instead of 20 (medians). With *Read feature metadata* on, a tile's table no longer costs the main thread
  its JSON text and its columns (3.6 ms and 0.7 to 1.1 ms a column for 1,000 rows), and is read from the
  binding four times sooner. See [Performance](/dev/performance#round-10).
- **A tile's hand-over waits a third less.** cesium-native hands tiles to Blender's main thread one at a time,
  and for each the main thread queued for Python's lock behind the load threads: 2.8 ms a tile over Rome. The
  load threads now stand aside while tiles are handed over and built: 1.9 ms, and the views are complete as
  soon (measured without a window, seven runs each way).
- **The Outliner: the Globe, then the tilesets.** `3D Tiles` now holds two collections: `OGC3D Globe`, with
  the Globe Empty, then `Tilesets`, with every tileset's collection and its Empty. A file from before is put
  in this order at the next Start; the ticks and eyes of the tileset collections, and of the datasets under
  them, are kept.
- **Globe Navigation (beta) folds.** Its section of *Scene Origin* is a fold, closed until asked for. While
  the mode is on, the closed fold's header keeps a button to stop it.
- **The cache warning shows in the first panel.** When cesium-native's cache is too small (the hint of
  *LOD / Streaming > Cache*), the status of *OGC 3D Tiles* says *Cache full: LOD / Streaming*, whether that
  panel is open or folded.
- **A hint when cesium-native's cache is too small.** Under *cesium-native cache MB* (LOD / Streaming > Cache),
  when the cache is full and 20 tiles or more were unloaded in the last 10 seconds as they left the view, the
  panel says so and names the trade: a bigger cache keeps them, for more memory (RAM, not the graphics card)
  and slower updates. The default stays at 512 MB: at 1,024 MB a turning view over Rome still unloads as many
  tiles, Blender's update is a third to a half longer and Blender takes 1.1 GB more. See
  [Performance](/dev/performance#round-9). The first time it shows for a stream, the *Cache* section opens by
  itself, and its header keeps a warning icon while the hint holds; closed again, it stays closed.
- **The coarser mesh of globe and Image Plane tiles is a preference.** *Globe and Image Plane tiles on a coarser
  mesh* (Preferences > the add-on > Developer, on by default). Measured with and without: the same on a plane;
  on a bare globe a view is complete about half a second later with it, and Blender's update after each step
  is 5 to 12 ms instead of 8 to 36. A globe tile's edges are also worked out once now, not twice.
- **Vertex colours converted in fewer passes.** The load thread turns 8 or 16-bit colours into Blender's float
  colours with one copy and one division instead of five passes: 0.66 ms instead of 1.78 for 100,000 points.
- **A page on what is converted between glTF and Blender**, with the cost of each step:
  [glTF to Blender](/dev/gltf-to-blender).
- **Tileset names follow 3dtiled's rule, and are documented.** An entry still named from its URL is renamed
  after the name its `tileset.json` gives itself. The lookup now reads what the 3dtiled project reads, in the
  same order: `asset.extras` (`name`, `title`, `label`, and `builder.name`, which a 3dtiled aggregate writes),
  the top level, `properties`, the tileset metadata, `schema.name`, the first layer, then a description. Generic
  words (`tileset`, `root`, `scene`...) and texts over 80 characters are skipped. A name you typed is never
  touched. See [Several tilesets](/features/several-tilesets#how-an-entry-gets-its-name).
- **The Globe Empty first in the Outliner.** *OGC3D Globe* was listed last in the `3D Tiles` collection, under
  every tileset's collection: the Outliner lists child collections before objects. It now has a collection of
  its own, named like it and kept first. A file from before is put in order at the next Start, and the ticks
  and eyes of the tileset collections are kept.
- **Grab (G) on a tileset of the whole Earth moved it far too fast.** A tileset that pages itself through
  external files as wide as a quarter of the globe (3dtiled's buildings) had each of those files taken for a
  dataset, with an Empty at its centre, thousands of kilometres from its tiles, and the tiles under it. Blender's
  grab moves at the speed of the pivot's depth: 100 pixels of mouse moved that Empty by 24 km, and 78 m for an
  object 770 m away. Such files are no longer datasets (a region wider than 990 km from its centre to a corner):
  the tiles hang under the tileset's root Empty, at the scene origin. Their placement is also exact now: through
  an Empty 3,000 km away it was rounded to 0.25 m.
- **Image Plane and globe tiles on a coarser mesh.** cesium-native makes each tile a 24 x 24 grid of vertices.
  The load threads now keep only the vertices the imagery needs: a city-sized tile is 4 vertices and 2
  triangles. Every dropped vertex is checked: the imagery moves by less than half a texel of the finest raster
  a tile can get, and on the Ellipsoid and the bare globe the surface and the tile edges stay as close (no
  cracks). Over Venice, the 98 plane tiles shown hold 392 vertices instead of 56,448; a bare globe, 12,977 instead of 490,752. The same tiles load in the same time; a tile spends about 17 ms in a load thread (median), most of it waiting for Python's lock. See [Raster overlays](/features/raster-overlays#an-image-plane-imagery-on-its-own).
- **Freeze on an Image Plane keeps the imagery sharp.** The overlay slots read where each raster lies on a
  tile from two properties of the tile object. The frozen copies are new objects without them, so each tile
  showed one texel stretched over it. Freeze now writes these values into each frozen material. It fixes
  overlays on frozen 3D Tiles too.
- **GeoJSON overlay: fill, stroke and line width.** A GeoJSON overlay has a **Fill** colour for its polygons
  and a **Stroke** colour for its lines and polygon outlines, each with its opacity, and a **Line width** in
  metres (type `20 km` for a country), instead of white and 4 m. Three faults are fixed with it:
  - *An opacity turned the colour grey.* cesium-native draws vector data with colours multiplied by their
    opacity (premultiplied alpha) and Blender read them as they were: white at 0.5 showed as grey at half
    strength. The load threads now divide the colour back, so a fill at 0.5 fades like the overlay's Opacity.
  - *Line width did nothing on polygons.* A polygon's outline is a style of its own in cesium-native, empty by
    default: only LineStrings were stroked. The outline now takes the stroke colour and the width.
  - The **File / URL** field has a folder button that picks a `.geojson` or `.json` file from disk.

  Changing a colour or the width restarts the overlay. They are saved in the .blend and in libraries. See
  [Raster overlays](/features/raster-overlays#water-from-vector-data).
- **A line above Scatter on colours.** In an overlay's box, a separator sets the scatter section apart from the
  overlay's own settings.
- **Raster overlays box: an Opacity for all the overlays.** It multiplies each overlay's own Opacity, live.
  *Raster detail px* moved just above the list.
- **Clipping box: the list comes before the two switches** (mode, list, then *Also cut in Solid view and
  exports* and *Clip to viewport region*).
- **Image Plane: the Area box is folded at first.**
- **Scatter on colours is a beta feature**, under *Beta features* in the add-on preferences (off by default).
- **Two overlay presets**: *Natural Earth II (TMS)*, Cesium's low-resolution world as a geographic TMS, and
  *Venice 1729, Allmaps (XYZ)*, the map of the Image Plane page.
- **A tile's build: its last numpy calls moved to the load threads.** A numpy call on an array of some size
  releases Python's lock, and Blender's main thread then waits for a load thread to give it back: three steps
  of a few microseconds of work each took 0.28 and 0.45 ms per tile on average, 0.06 and 0.08 ms now. The
  first corner of each face, two flags the build tests and the tile's matrix with its offset are now prepared
  with the tile's arrays.
  Google 3D Tiles over Rome, two pairs of runs: a tile's build 0.96 and 0.77 ms instead of 1.55 and 1.16
  (medians), the streaming steps 17.6 and 15.1 s instead of 23.3 and 16.0 s per 120 s, each view complete as
  soon or sooner. See [Performance](/dev/performance#the-main-threads-last-numpy-calls).
- **Read metadata: the shared metadata group and the class palettes are written only when they change.** Every
  tile that brought a new class or widened a number's range rewrote thirteen node values, most of them
  unchanged, and both palette images; each write tagged every material of the tileset. Also compared first: the
  two ends of an elevation or tile-value range, the Alt+B clip planes, the values of the Points groups, and a
  point tile's octree inputs.
- **Docs: performance round 8.** Splat tiles with *Shared geometry nodes* measured (they come from the pool:
  1.5 to 1.7 ms per tile instead of 12 to 13); "texel splats" are not a kind of tile (the lists said so by
  mistake: it is mesh tiles whose textures hold metadata); Blender evaluates the scene once per streaming step
  already; how many objects sit idle in Blender's dependency graph during a stream, and how many tiles are
  unloaded and loaded again while the view turns, with what that says about the next steps. Why tiles go
  while the view turns: cesium-native's cache counts the decoded pixels of every JPEG texture, which the
  add-on never reads (590 kB per Google tile, so 512 MB is one view at 1,200 m). Dropping them keeps every
  tile of an orbit, at 16 GB of Blender memory instead of 6.5 and half the redraws: measured, left off
  (`native_mesh.DROP_DECODED_JPEG`). One update per streaming step is credited to Ben Dyson.
- **Image Plane: Height moves the plane with no reload.** The tiles are pressed at height 0 and Height is the
  Z of the plane's root Empty, through a driver: it moves at once and can be keyframed. Shape and area still
  restart the plane.
- **Image Plane panel.** *Follow the ellipsoid* is now **Ellipsoid**. The raster overlays come before
  clipping (also on a globe and a terrain). The area is a foldable box that only shows when an enabled overlay
  has no extent the add-on can read (URL templates, ion, Bing, Google, WMS). No *Save to library* button on a
  plane, and no "overlays below" lines.
- **Ticking Raster overlays or Clipping on an empty list adds a row**: an overlay ready for its URL, a clip row
  ready for its object. The overlay library and + fill these rows rather than adding beside them.
- **Match Height to Terrain is an icon at the right of the height it changes**: *Height offset* in terrain
  blending, *Height* on an Image Plane. Its name stays in the tooltip.
- **Clipping box: the mode comes first**, then the two switches. *Slower: Also cut in solid view/exports* is
  now *Also cut in Solid view and exports*. Measured over Rome (Google 3D Tiles, a clip box, 258 tiles, 3 runs
  each, alternated, twice): loads in 5.7 s with it, 5.3 to 5.5 s without; redraws 1.6 to 4.7 ms longer.
- **Type icons** in the entry's *Type* menu: globe, terrain, 3D Tiles, aggregate, Cesium ion.
- **Empty list hint on one line**, with the + and bookmark icons.
- **Esri World Imagery preset asks for `blankTile=false`.** Past its imagery Esri answers 404 instead of a
  grey "Map data not yet available" tile. cesium-native then shows the coarser tile above, enlarged: over the
  open ocean the plane shows Esri's ocean, not holes.

- **Shared geometry nodes no longer slow a stream.** With the option on, every tile was a new object, and its
  modifier was put first in the stack by an operator that took 15 to 45 ms per tile. These tiles now come from
  the tile pool, and the modifier is moved directly. Google 3D Tiles over Rome with the noise demo, 40 s: 1,470
  and 1,468 tiles built instead of 682 and 732, a tile's build 1.1 ms instead of 14 (medians); a point cloud
  with the height reveal: 1.4 ms instead of 18 to 21. Switching the option on with 260 Google tiles loaded took
  15 to 21 s, and 22 s with 320 point tiles: now 0.01 to 0.03 s. The point settings themselves (Attenuated,
  Per tile, Uniform, Screen pixels, adaptive size, discs, tetrahedra) came from the pool already. See
  [Performance](/dev/performance#shared-geometry-nodes-from-the-pool).
- **Tiles with normal, metallic-roughness and emissive maps from the pool.** 2.2 ms per tile instead of 6 to 7
  on a test tileset made for it; no tileset of the library has such maps.
- **Clip boxes tested in C++ when the binding can.** A cesium-native-python with `BoxTileExcluder` (built from
  the fork, not released yet) tests clip boxes itself: a selection over Rome takes 4 ms instead of 54 to 61 in
  the *cut* modes, 1.3 ms instead of 3.6 to 4.0 in the *keep* modes, where a tile over or under the box is now
  left out instead of loaded and cut. Without the class nothing changes. See
  [Performance](/dev/performance#clip-boxes-tested-by-the-binding).
- **Fixed: the clip box test read a tile's bounding box turned.** The excluder in Python took the tile's half
  axes from the wrong side of the array the binding returns. Over Rome 8 to 37 tiles of 4,300 got another
  answer than the right one: nearly all were loaded and cut when they could be left out; a few could be left
  out wrongly.
- **Image Plane, a new type of entry.** A surface that only carries its raster overlays: a georeferenced map
  from an XYZ template, an orthophoto, a GeoJSON mask. See-through where they have no imagery, it lies flat on
  Blender's ground at the scene origin (with a height) or follows the ellipsoid, and only streams over the union
  of its overlays' footprints: an area typed in or filled *From View* for URL templates, ion, Bing and Google,
  the features' extent of a GeoJSON, the bounding box a TMS or WMTS server declares. Its tiles come from the
  tile pool: 0.75 ms per tile on the main thread (median, over Venice), the pressing onto the plane in the load
  threads. Saved with the file and in libraries. See
  [Raster overlays](/features/raster-overlays#an-image-plane-imagery-on-its-own).
- **No URL field under an empty list.** With no tileset in the list, the sidebar says to add one with + or from
  the library, instead of showing a URL and an ion token field.
- **X-ray, Shadeless, Shared shader nodes and metadata no longer slow a stream.** With one of them on, or
  *Read metadata* or *Color tiles by*, every tile was built the long way: a new object, and a material node by
  node. These tiles now come from the tile pool like the others, as do mesh tiles with vertex colours and tiles
  of up to 16 materials (five is the most in the library's sets, on 1 or 2 tiles of five of them). Over Rome
  in 40 s: 2,601 and 2,524 tiles built in X-ray instead of 1,456 and 1,578, 2,639 and 2,596 with *Shadeless*
  instead of 1,441 and 1,553, as many as without either. A tile's build, medians: 0.55 to 0.66 ms instead of 8.6
  to 9.2; Blender's update after a step 30 ms instead of 63; unloaded tiles are reused. A point tile in X-ray:
  0.65 to 1.0 ms instead of 3.2 to 3.3; a tile of a classified LiDAR tileset coloured by its metadata: 0.8 to
  1.3 ms instead of 3.5 to 4.1. See
  [Performance](/dev/performance#display-modes-and-metadata-from-the-pool).
- **X-ray applied twice no longer blackens tiles.** A tile built while X-ray was on has the X-ray group before
  the terrain blending mix; applying X-ray again linked the group in a loop, and the tile drew black.
- **Measured, not changed.**
  - *The allmaps overlay over Google 3D Tiles* loads as OpenStreetMap does and as no overlay: 2,161 and 2,276
    tiles in 40 s against 2,273 and 2,232, and 2,142 and 2,199. What was slow is in release 0.6.11, 0.5 to
    1.6 ms on the main thread per raster attached, and was fixed by the raster placement above. The server's
    part: 0.5 to 1.3 s for a tile nobody asked for before, and tiles up to 246 KB; the geometry does not wait
    for them.
  - *Making a pool object* costs what a node write costs in Blender: any write into a node of one material
    goes through every material of the file (0.09 ms with 1,000 materials, 0.5 ms with 3,000, 1.6 ms with
    10,000, without the add-on). Pool objects made ahead in idle steps, appended from a file, or written with
    their output unlinked gained nothing.
  - *Blender's update* after one vertex moved: 9 ms with 1,000 plain objects, 28 to 45 ms with 3,000, 150 ms
    with 10,000; a tenth of it when nine objects in ten have `hide_viewport` or are in an excluded collection,
    and all of it when they are hidden by the eye. A script of 60 lines shows it.
  - *A box excluder for the binding* is written as a patch, not built.

  See [Performance](/dev/performance#the-last-long-ways-pool-objects-and-two-costs-that-are-blenders).
- **A clip box that keeps what is inside costs nothing per step.** The tiles outside a box were left out by a
  Python test that cesium-native called for every tile it visited, at every step: 46 to 51 ms per step over Rome
  (the binding gives Python's lock back and forth for each call). In the *keep* modes the box is now an outline
  on the ground that cesium-native tests itself: 5 to 6 ms, as without a clip. A tile over or under the box but
  inside its outline is loaded, and cut. The *cut* modes still need the Python test (about 50 ms per step, a
  quarter less than before); a box excluder in the binding is asked for upstream. See
  [Performance](/dev/performance#the-box-excluder).
- **Raster overlays attach 30 times faster.** Where a raster lies on its tile is kept on the tile object, which
  the material reads, instead of two node values written per raster: 0.03 ms instead of 1.0 ms, 5 to 6 s less
  per minute of loading. Google 3D Tiles with imagery: 2,519 and 2,697 tiles built in 60 s instead of 2,031 and
  2,269. Terrain with imagery: 18.8 s of streaming loop instead of 25.1 for the same tiles.
- **Splat tiles from the pool.** As point tiles: Blender's update after a step takes 10 to 11 ms instead of 22
  to 23 (medians, 975 tiles), a tile's build 2.1 ms instead of 2.8 to 2.9, and unloaded tiles are reused.
- **The Statistics section no longer slows a stream.** Open, it read every shown tile's mesh, materials and
  image sizes again once a second, looking each tile up by name: 340 to 475 ms a second over Rome with 1,700
  tiles shown. A tile's counts are now kept: 1 ms.
- **Measured, not changed.** Blender's own update costs 13 to 22 us per object in its dependency graph for any
  geometry change (38 ms for one mesh edited among 3,000 plain objects, without the add-on): the 27 ms update of
  a clipped Google stream is its 1,500 objects. Requests on threads of their own (Ben Dyson's accessor) fill a
  view sooner with a slow server and *Concurrent Requests* at 64: 16 s instead of 22 at a 300 ms round trip; the
  port is in the code, off. Plain streams do not change: over Rome 4,917 tiles built in 120 s against 4,796 (and 3,712 and 4,074 against 3,389 and 4,071 with the machine in use). See
  [Performance](/dev/performance#clip-boxes-overlay-placement-splats-and-what-an-update-costs).
- **Point clouds and clipped tilesets update twice as fast while they load.** Point tiles and the tiles of a
  tileset clipped with *cut the geometry* now come from the tile pool, like plain meshes: the pool objects
  carry the Points modifier and the tileset's clip group, and such a tile is hidden by the eye. Blender's update
  after a step, medians: 3 ms instead of 6 to 7 on a 320-tile point cloud, 7 to 8 ms instead of 17 to 18 on a
  Potree octree of 752 tiles, 27 ms instead of 64 on Google 3D Tiles with a clip box. A point tile is built
  in half the time (0.65 to 1.0 ms instead of 1.3 to 2.1), a clipped mesh tile in 1.1 ms instead of 4.5 to 5.1,
  and clipped tiles that are unloaded are reused (40 to 97 deleted per run instead of 643 to 748). The tiles
  loaded in the end are the same on point clouds, where drawing the points is the limit. See
  [Performance](/dev/performance#point-tiles-and-clipped-tiles-from-the-pool).
- **A clip reaches the tiles under dataset Empties.** A clip added or changed once tiles were loaded left the
  tiles under a dataset's Empty (a tileset of tilesets, a tileset with nested tilesets) with the clipping of
  before, or none.
- **Overlay slots cost no memory that can be measured.** Terrain with imagery: 6.36 GB with 3,963 tiles
  loaded, against 6.54 GB with 3,589 before the slots; the GPU's memory is the same. See
  [Performance](/dev/performance#the-memory-of-overlay-slots).
- **One Empty above every tileset.** The root Empties of all tilesets ride *OGC3D Globe*, in the `3D Tiles`
  collection, whether or not Globe Navigation is used: moving it moves them all. They follow it through a
  *Child Of* constraint, not as its children, so each root shows once in the Outliner, in its tileset's
  collection; roots parented to the Globe in files from before are moved over on the next Start, in place.

## 0.6.11 (2026-12-01)

- **A fallback 3dtiled server.** *Preferences > Fallback Server*, `http://localhost:3001` by default (the
  3D Tiled desktop app): a 3dtiled aggregate uses it on Start when *3dtiled Server* does not answer within 3
  seconds.
- **Slide decks live in the docs.** The [Slide decks](/guide/slide-decks) page shows each deck in the page,
  as open-slide presents it; a deck's cover opens it in a new tab.
- **Origin at 3D Cursor.** A Scene Origin button turns the 3D cursor's position into latitude, longitude and
  ellipsoid height in the *Custom* fields; the view stays on the same place and a running stream restarts there.
- **Views fill faster, and navigating while tiles load builds twice the tiles.** Three changes to what
  Blender's main thread does around each tile; over Rome (Google, 120 s) 5,091 to 5,499 tiles built instead of
  4,031 to 4,082, 1,000 tiles shown after 23 to 31 s instead of 33 to 35, and with the view turning 5,073 to
  5,466 tiles instead of 2,311 to 2,529. See
  [Performance](/dev/performance#a-tile-pool-the-eye-and-longer-steps).
  - *A tile pool.* A plain textured mesh tile is written into an object, materials and images made
    beforehand, a batch at a time, and a tile that is unloaded gives them back. Blender then no longer
    rebuilds the relations of the whole scene after every step: its update takes 44 to 51 ms instead of 95 to
    100 (medians). A tile from the pool is named `tile 12`; its `tile_url` property says which tile it is.
  - *Tiles hidden by the eye.* Mesh tiles are hidden with the eye of the outliner instead of *Disable in
    Viewports*; *Disable in Renders* follows a second after the stream settles (five at most while it keeps
    changing), before a save, and at once while a render waits for its tiles. Alt+H shows hidden tiles for two
    seconds at most; at Stop and in a saved file hidden tiles go back to *Disable in Viewports*, so Alt+H leaves
    them hidden. Tiles whose mesh, material or image you duplicated with Alt+D or Shift+D are deleted, not
    reused.
    *Preferences > Developer > Tile pool* turns both off.
  - *Longer steps while idle* (Viewport Performance, on): while nobody touches the mouse or the keys and the
    view is at rest, a step builds for as long as Blender took to update and redraw after the last ones, up to
    five times the *Imports / tick* budget.
- **Overlays, terrain, splats and clipped tiles build faster; Ctrl+Z no longer stops a stream.** The paths
  the tile pool left out, each measured on a real stream, old and new code alternated; see
  [Performance](/dev/performance#the-other-kinds-of-tiles-and-what-a-redraw-costs). Over Rome (Google, 120 s):
  5,339 and 5,575 tiles built instead of 4,992 and 5,137, a click waiting 150 ms for the main thread instead of 160 (medians).
  - *Raster overlays as slots.* A tileset's overlays have their nodes in its material template, each material
    with an overlay image of its own that a raster's bytes are packed into: attaching a raster takes 0.9 ms
    instead of 3.0, no longer rebuilds Blender's relations, and tiles with overlays come from the pool. Google
    with an imagery overlay: 2,370 tiles built in 50 s instead of 1,785, Blender's update 40 ms instead of 99
    (medians). Terrain with imagery: 3,749 tiles instead of 2,361, a tile built in 0.52 ms instead of 8.33, the
    three views loaded where they were still loading. A raster shown on several tiles is held once per tile.
  - *Tiles without a texture* (terrain, plain colours) have a material template and come from the pool.
  - *Splat tiles* have a material template, and their attributes are prepared in the load thread: 2.2 ms per
    tile on the main thread instead of 9.1.
  - *Clipping that cuts the geometry*: the material templates are made again when the clip volumes change;
    a tile took 7.9 ms, and takes 3.4.
  - *A tileset of tilesets*: each dataset has a small pool under its Empty. A tile's build takes 2.1 ms
    instead of 3.0 to 3.5; as many tiles are built, the main thread is not the limit there.
  - *Undo during a stream.* With *Undo Steps* above 0, a Ctrl+Z stopped the stream for good ("StructRNA of type
    Scene has been removed" at every step). The stream now puts its tiles back after an undo or a redo: the
    ones the undo took away are built again from what cesium-native holds, without a download. A tileset with
    raster overlays starts again.
  - *F12 keeps the pool.* The render's switch of *Stream for* to the camera emptied it: 812 tiles deleted
    in one run instead of given back.
  - *The pool keeps what it is given*: up to 2,048 objects per kind of tile instead of 384, the ones beyond 192
    parked out of Blender's dependency graph. Over Rome 12 tiles are deleted per run instead of 1,065 to 1,360,
    so `remove_tiles` (150 ms per call, nearly all of it Blender's own removal of each datablock) is hardly
    called. Tiles hidden for 15 s are parked the same way.
  - *While the view moves, tiles are gathered for 150 ms* and built and shown together: with the view turning,
    5,800 to 6,607 tiles are built in 120 s instead of 3,572 to 4,370, a step with its update and redraw taking 120 ms (median) and 290 ms (p90) instead of 96 to 128 and 225 to 301.
  - *Gather tiles for ms* (Viewport Performance, 0): the same with the view at rest. Off by default: it built
    as many tiles and made a click wait longer, since a redraw costs per tile shown (6.5 ms in Material
    Preview with *Instant switches*, 2 ms with *Lighter tiles*) and not per step.
  - *Longer steps while idle* no longer stop when the mouse moves: a click, the wheel or a key still brings the
    short steps back. Counting mouse motion built 8 % fewer tiles for a wait 17 ms shorter (median) when a
    click comes.
  - *The colour correction group* of *Instant switches* is made of Vector Math nodes, 17 instead of 33, for the
    same picture to the last bit: a tile's first draw is 0.7 ms shorter.
- **Less work per tile.** Objects are no longer looked up by name six times per tile (Blender goes through
  the list each time); removing tiles reaches their data from the objects (150 ms instead of 770 to 900 for a
  batch of unloaded tiles); a tile's ECEF matrix is no longer solved back out of its scene matrix; back-face
  flags are written only when they change; the parent inverse is not written at all.
- **Vertex colours on meshes.** A mesh tile's `COLOR_0` now multiplies its base colour or texture, as glTF says;
  it was read only for points. Scans with ambient occlusion baked into grey vertex colours and no texture came
  out flat white.
- **Filter metadata classes.** An eye per class in the Metadata legend, with *All*, *None* and *Invert*: hidden
  classes are cut out of the tiles, and with *Strength* at 0 the others keep their own colours.
- **Scene Origin > Dataset lists every tileset.** A plain tileset had no entry, and the list stayed empty; each
  streamed tileset is now listed by its name, and the view frames it (three times its radius) instead of
  looking from 1.5 km.
- **Globe Navigation button twice as tall**, like Start.
- **Blender's own update measured.** Over Rome it takes twice the time of the tile builds; see
  [Performance](/dev/performance#blenders-update-after-each-batch-of-tiles). A tile's build no longer selects
  or hides an object that does not need it.
- **Tiles build a quarter faster.** A tile's edges, sharp edges, array checks and unit normals are worked out
  in the load thread; the main thread only writes them (Google over Rome: 6.1 to 6.2 ms per tile before, 4.4 to
  4.7 after). Textures reach Blender as files the load thread wrote, loaded without the walk through every
  material that making an image from bytes costs, once the antivirus has seen them. Point tiles get a material
  template, and no longer go through `validate()`. *Decoded textures* (Viewport Performance, and Preferences >
  Developer) hands JPEG textures over as pixels: a faster first draw for about 20 times the memory. See
  [Performance](/dev/performance#moved-to-the-load-threads).
- **Scattered objects stand up.** They stood along each tile's own Z, which a tile's rotation (glTF is Y-up, and
  each tile has its transform) tilted: every cone of a tile leaned the same way. They now stand along the scene's
  +Z, or perpendicular to the surface with the new *Stand: Along Normal*. The scatter section of an overlay is
  folded by default.
- **Temporary texture folders are cleared.** Each stream keeps its tiles' textures in a folder of the system
  temporary directory; a crash or a forced quit left it there, 1.2 GB over a week of tests. A folder now carries
  its Blender's process id, and the first stream of a session removes those of sessions that have ended.
- **Mesh tiles build faster on Windows.** numpy's 32-bit integers were read by Blender one element at a time
  (they report themselves as a C `long`): the corner indices of a 20,000 triangle tile took 2.5 ms, now 0.008 ms.
  That tile's mesh is built in 3.3 ms instead of 5.7. Unsigned properties want unsigned arrays, on every
  platform: each face's first corner (`loop_start`) is written in 0.006 ms instead of 0.9, and the triangles that
  terrain blending reads come 3 times faster. Images no longer get an `alpha_mode` they do not need: each such
  write walks every material of the file. See [Performance](/dev/performance#a-tiles-build-step-by-step).
- **Back faces in a colour.** *Faces* has a fourth choice, *Colour back faces*: double-sided, the back faces
  painted with one flat colour, its alpha for see-through. A new colour touches no tile material.
- **Sidebar:** the point cloud rows of *Nodes: Geometry* are in a folded *Point Clouds* section. A folded
  *Statistics* section, last in *LOD / Streaming*, is a table with a row per tileset, the total first: the tiles
  shown, loaded and queued, then under a double rule their vertices (points included), triangles, textures and
  megapixels, columns headed by icons; it counts only while open. *Nodes: Metadata* is open by default. The status line shows the totals only; each entry of the tileset list shows its own
  visible/loaded/queued. *Save to library* is a bookmark button at the end of the URL row; the "Root:" line and
  two hints (the Globe's Empty, point colours in Material Preview) are gone. The point displays are named after
  what they draw: *Spheres*, *Tetrahedra*, *Discs*. A dataset that blends into a terrain says so under its entry, and an unticked
  *Terrain blending* box no longer says "No other tileset shown to blend".
- **F12 with the stream stopped no longer crashes Blender.** While no stream ran, a timer kept the point sizes
  of the viewport up to date, also during a render: it wrote them into the point node groups while Cycles read
  them, and replaced the camera's point sizes with the viewport's. Blender 5.3 crashed on it. Nothing
  view-dependent is written while a render runs now.
- **F12 with the stream stopped no longer starts it again.** *Stop* keeps its streams for a later *Start*;
  the render's wait for tiles took them for running ones, started them and waited for their tiles before each
  frame (10 s on the Trinité). A stopped scene now renders as it is, at once. Note that "as it is" means the
  tiles chosen for the viewport: on the Trinité from a 2,066 px high viewport, 761 tiles and 8 M points, 20 s
  a frame at 720p, where a running stream picks 143 tiles and 1.6 M points for the camera, 6 s a frame.
- **Nothing redrawn while nothing changes.** A running stream asked for a sidebar redraw 20 times a second even
  with nothing new to show; it now asks only when the status line changes. Point sizes, the beauty compositor
  sliders and point materials loaded from a file are written only when their value changes: each write made
  Blender evaluate the tiles again.
- **Far datasets no longer load through the Earth.** cesium-native has no horizon culling, and its fog culling
  was off: a view looking down at an angle from Paris selected New York and Fort Ticonderoga in the Iconem
  tileset of tilesets, 5,600 km away on the other side of the globe. Fog culling (beyond about 135 km near the
  ground) is now on for perspective views; orthographic frames keep it off.
- **Water surface from a mask** (experiment, from Python only for now): an overlay can mark water, and the tiles
  get the shared *OGC3D Water* group (waves, IOR 1.33) where its alpha is 1, also at Opacity 0. See
  [Raster overlays](/features/raster-overlays#water-from-vector-data).
- **GeoJSON overlays**: a GeoJSON file or URL drawn into imagery by cesium-native, polygons filled, as a mask
  for water, scatter classes or buildings.
- **Normal, metallic-roughness and emissive maps** of glTF materials are wired, and tiles with the same maps
  share a material template.
- **Bugs and work done for nothing, found by a sweep:**
  - a saved .blend said it was streaming when reopened (Start answered "Already streaming", point sizes no longer
    followed the view);
  - with tiles loading and the view still, cesium-native's load queue waited up to 0.5 s at each step: it now
    moves every 0.1 s while tiles are pending;
  - terrain blending skipped a tile that was freed and loaded again under the same name;
  - overlay images stayed in memory after a restart or a removed tileset;
  - following a camera evaluated the whole scene at every step, 20 times a second;
  - the streaming loop kept stepping during F12 renders;
  - property-texture images stayed after their tile, and both they and the terrain blending coverage were
    packed (encoded) at every build: now on save only;
  - opening a sidebar section made the next tiles skip their material template;
  - the Globe rewrote a property at every step.
- **Sidebar:** Cache folded by default; *Reuse within* moved to Globe Navigation, shown while it is active.
- **Scatter on colours** (beta): an overlay can be a mask, and every tile it reaches gets objects where it
  shows the colour of a class: trees on the forest of a land-cover map, shrubs on its rangeland. Each class has
  its colour, object, density and size. The mask can stay hidden (Opacity 0) under an aerial overlay. Tiles
  streamed later get them too. See [Raster overlays](/features/raster-overlays#scatter-on-colours).
- **Raster detail px for the whole tileset**, above the overlay list, for all its overlays. Library entries
  saved with one value per overlay take the finest of them.
- **KTX2 textures with mipmaps show again.** cesium-native hands every mip level over in one buffer, which
  the add-on refused, so such tiles (the Vestibolo of St Peter's, meshopt and KTX2) showed without texture.
  The full-size level is now taken.
- **Raster overlay tiles cost almost nothing on the main thread.** Each overlay image was made there from
  float pixels and packed, which encodes a PNG: 7.5 ms for a 256 px tile, 31 ms at 512 px. It is now
  prepared in a load thread as a TIFF without compression and only packed: 0.06 and 0.17 ms.
- **Views fill 15 to 25 % faster.** While tiles are built and the view is still, the viewport is redrawn at
  most twice a second instead of after every step of the streaming loop: Google Photorealistic 3D Tiles
  over St Peter's filled in 59 to 63 s instead of 69 to 86 s. Blender still redraws at every move of the view.
- **Start / Stop on its own line**, twice as tall, with Clear All Tiles and Freeze below it.
- **Tile materials from a template** is now also in LOD / Streaming > Viewport Performance.
- Docs: KTX2 measured on a real tileset (decode times, video memory), how the imagery level of an overlay
  is chosen, the *Urgent* load group explained and compared with CesiumJS.

- **Blender no longer stalls while tilesets with KTX2 textures stream.** Textures that cesium-native hands
  over decoded were written as PNG before going to Blender, 0.3 to 1.5 s each in a load thread that held
  Python's lock all along, so the viewport waited on every one of them. They now go as TIFF without
  compression (2 ms for a 2048 px texture). On a 5 minute walk through the Iconem datasets over Google 3D
  Tiles, the viewport redrew 52 to 56 times per 30 s before, with gaps up to 2.8 s, and 119 to 120 times
  after; one streaming step in ten took over 1.1 s before, 0.23 s after. Tilesets with JPEG or PNG
  textures (Google) never went through this.
- **Match Height to Terrain compares open ground.** It compared the lowest height of the dataset and of the
  terrain in each ground cell, which is wrong when one of them has faces underneath: the scan of St Peter's,
  in place over Google, was moved up 21 m. Each cell now keeps its highest and lowest height, and the
  offset is read where both agree in both tilesets (one surface). St Peter's reads -0.1 m, Giza +21 m.
- **Tile materials: Lighter tiles or Instant switches** (LOD / Streaming > Viewport Performance).
  Blender goes through a material again each time nodes are added to it, so ticking Color correction
  or Terrain blending on a thousand loaded tiles froze the viewport for 4 to 7 s. With Instant
  switches every tile that loads carries both sets of nodes from the start, doing nothing until a box
  is ticked: on Giza over Google every tick and untick then redraws in about a second or less, where it
  took 5 to 13 s. A tile takes 3 ms longer to build (13.5 ms against 10.2). Instant switches is the
  default; Lighter tiles is the behaviour of before.
- **Tiles with normals build in half the time.** A profile of the tile build, line by line, on a walk
  through the Iconem datasets over Google 3D Tiles: 46 % of it was one call, the one that gives a mesh
  the normals of its tile (about 42 ms on each tile that has normals, a fifth of them). Since Blender 4.5
  normals can be a plain attribute of the vertices, read as it is: same shading, no conversion. A tile
  now takes 13.5 ms to build instead of 19.9, and 19 % more tiles are built in the same time (714
  against 600 per 30 s). Tilesets without normals (Google) are unchanged; Blender 4.2 to 4.4 keep the old
  call.
- **Tile materials from a template.** A textured tile starts from a copy of a finished material of its
  tileset and only takes its own image: 7.0 ms per tile instead of 10.1 on the same walk, the materials
  the same node for node. Off in Preferences > Developer.
- **PNG textures no longer wait on Blender's main thread.** Blender takes 21 ms to read a 1024 px PNG at a
  tile's first draw (a JPEG: 7 ms); such tiles are handed over as the pixels cesium-native decoded, read in
  2 ms.
- **Google Photorealistic 3D Tiles gets no dataset Empties** any more: its first external files passed for
  the datasets of a tileset of tilesets (38 Empties over Rome).
- **Copy Setup takes the viewport's view along**, and Paste Setup restores it with the origin when the list
  is empty.
- **A [Performance](/dev/performance) page** in the docs: where the time of a tile goes, what to change
  when the viewport stutters, how long Blender takes to read a texture by format.
- **Several tilesets share one build budget.** The build time per tick (*Imports per tick*) was given
  whole to each tileset, so two tilesets loading at once held Blender twice as long. The median
  streaming step went from 170 to 125 ms and the viewport from 120 to 147 redraws per 30 s on that walk.
  The mesh arrays are also written as attributes, not through a setter per element: a gain only on large
  tiles (9 ms instead of 19.5 at 33,000 triangles, about 1 ms on the average tile of the walk).
- **Origin to Sun Position** (Scene Origin panel): gives the origin's latitude and longitude to Blender's
  Sun Position extension, north along +Y, and adds a Sun light when there is none. Date and time are set
  in World Properties > Sun Position.
- **Install with updates from Blender.** The releases are a repository Blender reads: add
  `https://github.com/Iconem/blender_ogc3dtiles/releases/latest/download/index.json` once in Preferences
  > Get Extensions > Repositories, and Blender offers each new version.
- **Copy URL gives a whole address** when the tileset of tilesets names its datasets by a relative path.
- **Markers are per tileset.** The checkbox, the dot radius and *Also the datasets not loaded yet* of
  *Markers - datasets locations* were the scene's; each tileset of tilesets now has its own, like
  Clipping and Raster overlays. A scene saved before starts from the defaults.
- **Copy URL of a dataset.** With a dataset's Empty active, the Markers box shows its name and a button
  that copies the address of its tileset.json. It is also the Empty's custom property `ogc3dtiles_dataset`.
- **Match to is a plain list of the other tilesets** again, by name, in place of Blender's object picker.
- **A tile's part in Terrain blending is a property of its object** (`ogc3d_blend_role`), and the
  coverage is placed by a matrix kept in scene properties, not by an Empty the shader points at:
  moving that Empty made Blender go through every tile material again (3 s for 1,400).
- **Sliders of Terrain blending and Color correction no longer freeze the viewport.** Their numbers
  were held in nodes of a shared group, and Blender looks at every material using a group again when
  one of its nodes changes: with 1,000 tile materials, one slider step froze the viewport for 3 to 4 s
  (Blender 5.3, measured), and so did each update of the blend coverage while tiles streamed in. The
  numbers are now custom properties of the scene (`ogc3d_...`) read by Attribute nodes: 0.05 s.
  Ticking a box on a thousand tiles already loaded still takes a few seconds, once.
- **Terrain blending reaches every tile at once.** Ticking the box, or editing one of its settings, now puts
  the blend in all the tiles shown in one go. It was left to the streaming tick, a few tiles at a time: with
  a thousand Google tiles on a scene at rest, 369 had it after 25 s, and Google stayed in front of the
  dataset where it was not done. Tiles that stream in later get it faster too while many wait.
- **The boxes of a tileset, in a new order:** Properties, Clipping, Raster overlays, Color correction,
  Markers, Terrain blending. Markers shows only for a tileset of tilesets.
- **Scene Origin: no more Keep current.** Custom does the same: its fields hold the current origin, so
  switching from Auto keeps it. A scene saved on Keep current comes back without a mode: pick one.
- **Copy Setup and Paste Setup.** Two buttons beside the tilesets list: the whole list as JSON text on the
  clipboard, with the overlays, clips, color correction, blend settings and scene origin, to paste in
  another scene or send to someone. The text holds keys and tokens as they are.
- **A click on the name of a box folds it,** as on a Blender panel header: Properties, Clipping, Raster
  overlays, Color correction, Markers, Terrain blending. The arrow still does too.
- **Match to lists tilesets only:** the root Empty of each other streaming tileset, no longer every tile.
- **Markers stays folded** until you unfold it, ticked or not.
- **Docs site on its own domain:** blender-3dtiles.iconem.com.
- **Docs:** a download button on the home and Installation pages, a sitemap, and a canonical address and
  social tags on every page.

## 0.6.10 (2026-11-26)

- **Icons on the boxes of a tileset.** Raster overlays, Markers, Clipping, Color correction and Terrain
  blending each carry an icon beside their checkbox, as Properties already did.
- **Library search: an Aggregate filter.** Beside Mesh, Points, Splats and Voxels, it keeps only the
  tilesets of tilesets, whatever they hold.
- **Match Colors keeps more contrast.** The gamma is now between the regression slope and the ratio of the
  two spreads. The slope alone reads low when the cells are noisy, and it flattened the colors: on Giza
  over Google the gamma sat at its lower limit, 0.8.
- **Wider panel popups.** Tilesets and Nodes: Metadata opened from a shortcut are wide enough for their
  labels and buttons.
- **Docs home page**: the two deck covers open their slide deck instead of a zoomed picture.
- **Release workflow**: the platform zips wait for the release to exist before they are attached. On 0.6.9
  one repository built them before its release was made and failed there; a rerun attached them.

## 0.6.9 (2026-11-26)

- **Color correction reaches every tile at once.** Ticking the box, or Match Colors on a tileset that had it
  off, now corrects all the tiles the tileset has loaded, shown or not. It used to be left to the streaming
  tick, one tile at a time: 5 of 82 materials after 6 s on a scene at rest, and Match Colors even took the
  correction out again on its next tick. Tiles changed color one by one for a minute.
- **Match Colors no longer burns the light surfaces.** The gamma is the slope of the reference over the
  tileset, cell by cell, between 0.8 and 1.3, and the gain keeps the bright end under the reference's. On
  Giza over Google the old fit gave gain 2.6, 3.0, 3.1 with gamma up to 1.3 and a white site; the new one
  1.45, 1.44, 1.35 with gamma 0.8.
- **Globe Navigation follows Blender's own tools.** A view moved by Shift+B, View Selected, a numpad view or
  the gizmo also moves the scene origin under it and levels the Globe, as after a gesture of the mode.
- **Match Height to Terrain no longer freezes, and no longer reads the far side of the Earth.** A terrain tile
  is now read only where it is under the dataset. On the Autzen point cloud over Cesium World Terrain it
  took 66 s and found nothing; it takes 0.5 s and moves the cloud down 316 m (2.2 s over Google, same
  316 m). Terrain tiles on the other side of the globe lie under every place seen from above and were
  taken as the ground: they are left out, in Match Colors too.
- **Terrain blending: a new tile no longer stalls the view.** The coverage of a tile with large triangles
  took about 1.2 s since the tiles are drawn from their triangles; it takes about 0.25 s.
- **Color correction with raster overlays.** A tile whose color is an overlay (a terrain with imagery) showed
  uncorrected for up to 2.3 s after it loaded; it is corrected as the overlay arrives. **Match Colors** reads
  the overlays of the reference as they are drawn, and only the triangles that reach into the area compared.
- **Match to** is Blender's own object picker: a list with a search, and an eyedropper that takes a tile of
  the reference tileset in the 3D view, or its root Empty in the Outliner.
- **Boxes fold whether ticked or not**, as a Blender panel with a checkbox in its header: the content of an
  unticked box is shown greyed. Ticking a box opens it; boxes start folded.
- **Globe Navigation: the vertical resets itself.** After each move the Globe is levelled at the new scene
  origin, with every 3D view turned with it, so nothing changes on screen and the vertical never leans by more
  than the last few kilometres. *Reset Vertical* worked but the panel kept reading 0.03° off, a rounding
  error: it reads 0.00° now, and the button reports the angle before and after.
- **Globe Navigation: View Selected glides** over 0.3 s, and is also in the View menu and the panel as *Frame
  Selected (Globe)*. Blender's own *View > Frame Selected* moves the view but leaves the world at its scale.
- **Read feature metadata** is under *Property* only, once; its warning is no longer red.
- **Terrain blending: no holes in a dataset.** The coverage of a mesh tile is now always drawn from its
  triangles. A tile with many vertices on a building and a few large triangles on the flat ground beside it
  was drawn from its vertices alone, which left holes there: the dataset faded around them, as at its border.
- **Tilesets list: only the tile counts** on a row. The N or P of the backend and the pause icon are gone
  (the eye and the checkbox already say paused).
- **Properties** of a tileset (type, address, own Max SSE, root) are a box that folds, like the ones under it.
  **Markers - datasets locations** is a box with a checkbox and an arrow, like *Raster overlays* and *Clipping*.
- **Overlay library with a search box**: the bookmark button of the overlays opens a list that narrows down as
  you type.
- **Globe Navigation: numpad period** frames the selection like Blender's View Selected, and brings the world
  back to the scale that fits it. A dataset Empty is framed with its tiles, a marker with its dataset's size.
- **Reload Tiles with their Properties.** Ticking *Read feature metadata* while streaming used to leave
  "No property loaded yet" until Clear All Tiles and Start. A red line now says the tiles on screen were loaded
  without their properties, with one button that loads them again.
- **`max_km`** also leaves out the datasets whose size the server does not know.
- **Release workflow**: the platform zips read the wheel release with the job's token and download with
  retries. Two releases failed on GitHub's limit for anonymous clients and on one failed Blender download.

## 0.6.8 (2026-11-25)

- **Markers - datasets locations.** The two dataset settings have a box of their own in the main panel, always
  shown: *An Empty and a dot per dataset* and *Also the datasets not loaded yet (beta)*. A dot can be clicked:
  it selects the dataset's Empty. A dot behind a tile is drawn faint instead of vanishing as the dataset's
  tiles load, and a hidden dataset or tileset has none.
- **Dataset Empties on the ground.** A dataset whose bounding volume has its centre far above or under the
  ground (country-wide LiDAR in a projected grid: up to 2000 km up) gets its Empty on the ellipsoid there.
- **Terrain blending: no stale hole.** When no dataset is shown any more (hidden, stopped, removed), the terrain
  is whole again; it used to keep the last coverage. A dataset far from the last one gets a new frame.
- **Match to is a list of the other tilesets**, without the tileset itself.
- **3dtiled aggregate: `max_km=20`** in Parameters keeps the datasets up to 20 km wide. Two more public sets
  in the library picker: the open data that is 3D Tiles already, and the open scans up to 20 km wide.
- **Vertical off, in red.** When the vertical leans by half a degree or more after Globe Navigation, the first
  panel says so in red beside *Reset Vertical*, which now works with Globe Navigation off too.
- **A hidden tileset stops streaming.** Closing a tileset's eye in the list pauses it, as unticking it does.
- **URL overlays: `{q}` Bing quadkeys and `{0-3}` subdomain ranges** in a template.
- **Match Colors over the overlap only, in both directions, and to a corrected reference.** The area the two
  tilesets share is what is sampled, so Google can be matched to a small mesh. A reference with its own color
  correction is matched as it looks. Tiles get their color group as they are built. Gamma and Gain are two
  columns of R, G, B.
- **Match Height to Terrain, without terrain blending.** A button on every dataset entry that streams: the
  tileset moves up or down onto the terrain, Google or Bing 3D Tiles under it, by the median difference of
  their lowest heights. In a tileset of tilesets each dataset with tiles shown moves by its own amount. See
  [Heights and colors between tilesets](/features/height-references), which also has a diagram of the height
  references (ellipsoid, geoid, national datums) and what each background measured.
- **Color correction per tileset, and Match Colors.** A box under *Clipping*: exposure, gain and gamma per
  channel, saturation, contrast, in the tile materials. *Match Colors* fills gain and gamma from another
  tileset, sampled where the two overlap.
- **Entry type 3dtiled aggregate.** A set name of a 3dtiled server, or a manifest file that is sent to it on
  Start and answered with a set only the file's holders can open. The public open-data sets are in the
  library picker without a library file. See
  [A 3dtiled aggregate set](/features/several-tilesets#a-3dtiled-aggregate-set).
- **The per-tileset boxes fold.** *Raster overlays*, *Clipping*, *Color correction* and *Terrain blending
  (beta)* (renamed from *Blend datasets into this terrain*) get an arrow once ticked.
- Terrain blending: the settings diagram redrawn, with the two opacities against the distance.
- Fixed: a tileset of tilesets whose datasets span continents was taken for a background by terrain blending,
  so it got the *Terrain blending* box and did not blend into a terrain.
- **Terrain blending (beta): distances from the dataset's size, and Match Dataset Heights to Terrain.** The
  three distances follow the smallest dataset shown unless you untick *Distances from the dataset's size*. A
  button moves every dataset up or down onto the terrain, once. The coverage image follows the tiles at most
  every 3 seconds while navigating.
- **Max SSE in the first panel**, under Start / Stop, Freeze and Clear All Tiles. It is the same setting as in
  *LOD / Streaming*.
- **Terrain blending (beta).** A dataset shown over a globe, a terrain layer, Google or Bing 3D Tiles: the
  background becomes transparent under the dataset, and the dataset's border fades into it. Tick *Terrain
  blending* in the add-on preferences (Beta features), then *Blend datasets into this terrain* on the
  background entry. Live settings: *Dataset fade*, *Terrain inset*, *Terrain fade*, and *Keep terrain below*,
  which only removes the terrain that would poke through the dataset. See
  [Terrain blending](/features/beta#terrain-blending).
- **A hidden dataset stops streaming.** In an aggregate, closing the eye (or unticking) a dataset's collection, or
  closing the eye of its Empty, takes the dataset out of the selection: its tiles go, nothing more of it loads,
  and it comes back when shown again.
- **Dataset names from the `NAME` semantic.** A dataset's Empty is named after the property that carries the
  3D Tiles 1.1 semantic `NAME` in the aggregate's schema, whatever the property is called, before `name`,
  `title`, `scene` and `label`. Only a schema inside the `tileset.json` is read, not a `schemaUri`.
- **Dataset dots: none behind the globe.** A dot is left out when the Earth is between it and the eye.
- Adaptive point size also applies to point clouds under X-ray (it already did; the docs said otherwise).

## 0.6.7 (2026-11-25)

- **Point size: adaptive under finer tiles (beta).** In point clouds that add detail (Potree octrees through
  3dtiled, most LiDAR tilesets), a coarse tile's points now shrink where finer tiles are shown over them, per
  point, as Potree's adaptive size does. On by default in *Attenuated* and *Per tile*; the checkbox
  *Adaptive size under finer tiles*, under the radius fields of *Nodes: Geometry*. See
  [Point clouds](/features/point-clouds#adaptive-size-under-finer-tiles-beta).

- **X-ray on meshes, and one X-ray preset.** *X-ray* now applies to mesh tiles as well as point clouds and
  splats (a *Meshes* checkbox under its settings, ticked by default, leaves them out): every face adds its
  texture colour as light and hides nothing, so rooms, vaults and far walls show through. *Mesh edges* goes from
  a double exposure of the textures (0) to a line drawing of walls and outlines (3, the default). *X-ray Mono* is
  gone: the *Tint* slider does it, from the tiles' own colours (0) to one colour (1). One *Strength* for points,
  splats and meshes. See [X-ray on meshes](/features/point-clouds#x-ray-on-meshes).
- **Nodes: Material.** *Shared shader nodes* comes before the presets, and ticking it goes back to *Lit*.
- **Markers for every dataset of an aggregate (beta).** Under *An Empty per dataset*: an Empty for each dataset
  the aggregate's `tileset.json` lists, before any of its tiles, so *Scene Origin > Dataset* can go to any of them.
  See [Several tilesets](/features/several-tilesets#a-tileset-of-tilesets).
- **Scene origin, Auto: the first tileset of the list.** The origin goes to the first tileset that is ticked,
  visible and has a place, not to whichever answered first. Google, a terrain layer or the bare globe no longer
  fix the origin where the panel had it. The others wait up to 10 s for it.
- **Clipping.** *Keep inside any* is the default mode (it was *Cut inside any*: a tileset saved with clipping
  objects and the mode never touched now keeps what it used to cut; set the mode back once). *Clip to viewport
  region* is the first row of the Clipping box.
- **LOD / Streaming.** *Stream for* first, a *Settings* title over the sliders, and *Advanced* is now *Cache*,
  open by default, with *Viewport Performance* folded after it. *Cameras Along the Animation* is offered for the
  scene camera and a chosen camera too, and samples the chosen one.
- **Color tiles by Property, Elevation, Tile or Tileset.** *Property* is the former *Column*, with a new
  **feature id** entry: one colour per feature (a building, say). *Elevation* colours by height above the
  ellipsoid through the Color Ramp (range from the loaded tiles, or a custom one), in true metres at any world
  scale of the Globe. *Tile* gives every tile a random colour, *Tileset* one colour per tileset or per dataset of
  an aggregate. The last three need no metadata. *Tile* has three values, **Random**, **Level** and **Error**:
  the last two were entries of the property list (*tile level*, *tile error*) and needed *Read feature
  metadata*; a file saved with one of them picked goes back to the first property. Clicking a source ticks
  *Color tiles by*. *All columns as attributes* is now *Keep every property as an attribute*.
- Fixed: *Color tiles by > Tileset* could show every tileset in one colour in the viewport, and close hues for
  different tilesets. Hues are now spread, kept on each tileset's Empty, and the viewport redraws.
- **Datasets of an aggregate: a dot and a collection each.** Every dataset Empty gets a white dot in the 3D
  viewport, of a fixed size on screen (*Dot px* beside *An Empty per dataset*, 5 pixels by default), whatever
  the distance and the Globe scale, so small sites show from space: Blender draws an Empty no larger than a
  kilometre. Every dataset also gets its own collection under the tileset's, with its Empty and its tiles: its
  eye hides one dataset among overlapping ones.
- *Scene Origin* is open by default.
- The *Nodes* panels are in the order Geometry, Material, Metadata, Compositing. *Keep every property as an
  attribute* sits under *Read feature metadata*.
- **Sidebar.** A first panel, *OGC 3D Tiles*, has the status line and Start / Stop, Freeze, Clear All Tiles; the
  list is in *Tilesets* below it. *Max points / vertices* moved to *Viewport Performance*. The per-tileset
  statistics lines (visited, culled, ms per tile) are gone from LOD / Streaming.
- **Copy into project** is no longer a button under the tileset's URL: it downloads the whole tileset. The
  operator stays in the F3 search; Freeze keeps what is on screen.
- **X-ray settings.** *Strength* comes before *Tint*.
- **Nodes: Metadata.** *Color tiles by* is always shown. The voxel settings are a *Voxels* section, shown only
  with a voxel tileset.
- **Globe Navigation.** Typing a world scale resizes the Globe under a view that stays put (it used to move the
  view to match, so nothing seemed to happen). *To 1:1, keeping the view* is on its own row, the labels are beside
  the fields, and *Parent Selection to Globe* comes first.
- Fixed: 3D BAG, and other tiles with `EXT_meshopt_compression` and quantized positions, failed to load
  ("the model has 2 buffers").
- Fixed: Globe Navigation raised "matrix does not have an inverse" after an extreme world scale.
- **Datasets named from their metadata.** In a tileset of tilesets, a dataset's Empty, and so the list of
  *Scene Origin > Dataset*, takes the dataset's `name` from the aggregate's tile metadata when it has one,
  instead of a part of its URL (an identifier, for share links).
- **Globe Navigation: world scale as a multiplier too.** Two fields for the one value: ×0.01 and 1:100.
- Fixed: turning the shared shader nodes on or off while an X-ray look was on brought the tiles back opaque.
- **Sidebar layout.** The first panel is now *OGC 3D Tiles tilesets*. *Globe Navigation (beta)* is no longer a folded
  section: it is open whenever *Scene Origin* is. Its world scale is a number field: type N for 1:N and the world
  zooms about the point the view looks at, the view moving to match. In *Nodes: Material*, the Shadeless and X-ray checkboxes
  are gone, since the presets already set them; the X-ray strength and tint show while an X-ray look is on.
- **New library file:** the file dialog proposes `blender-ogc3dtiles-library.json`.

## 0.6.6 (2026-11-23)

- cesium-native-python: a wheel that is installed but does not load now says so, with the import error, instead of "Not installed"; the full traceback goes to the system console once. Installing from GitHub checks with a real import.
- *Reload* (and the install check) no longer drop an already loaded native module: doing so broke every later import in the session, and the backend read "Not installed" until Blender restarted.
- The add-on loaded before the wheel was installed picks up the native backend without a restart.
- Preferences say which build is installed: packaged (the wheel comes inside the extension, no download button) or Python-only (the wheel is downloaded from GitHub).

## 0.6.5 (2026-11-23)

- **Freeze Tiles** (button next to *Clear All Tiles*): the tiles shown now become plain objects, one per
  tileset and kind (meshes, points, splats), at the detail they have, with clipping volumes applied and
  their own copies of materials and textures. Then streaming stops and the live tiles go, or stay. See
  [Freeze and export](/features/rendering#freeze-and-export).
- **Export Frozen**: frozen tiles to glb or glTF (meshes with their textures, each photo stored once; clouds
  as points with their colours), PLY, or OBJ (meshes with their textures). Blender's exporters with their
  default settings write nothing for a cloud.
- **Material presets** (Nodes: Material panel): Lit, Shadeless, X-ray and X-ray Mono, one click for every
  tile. See [Presets](/features/nodes-material#presets).
- **Stream for: Cameras of a collection.** Every camera of a collection selects tiles at once, each at the
  render resolution, panoramic ones all around: two 360° panoramas, or the cameras *Cameras Along the
  Animation* places on a camera path (how many: the field beside its button), so the detail the whole path
  needs is loaded together (then frozen).
  cesium-native only. See [Several cameras](/features/lod-streaming#several-cameras-at-once).
- **X-ray for point clouds and Gaussian splats** (Nodes: Material panel). Every point adds a little light and
  hides nothing, so walls seen edge-on, vaults and the far side of a building show through, as on a
  radiograph. It is a shared shader group, `OGC3D X-ray`, in front of each point material: points keep the
  shape their display gives them. Splats become points while it is on, since Blender's splat renderer
  ignores materials. Needs a dark background. See [X-ray](/features/point-clouds#x-ray), and the clip on
  the [Videos](/guide/videos) page.
- **Point clouds are shaded by the scene's lights**, as mesh tiles are: sun, lamps, world and shadows act on
  them. Before, their colours were shown without any light. Files saved with an older version are shaded
  the same way when opened. See [Lighting](/features/point-clouds#lighting).
- **Shadeless** (Nodes: Material panel): every tile shows its colours without any light, for scans that carry
  their own. With the shared shader nodes it sets their Baked Light to 1. Off by default.
- The shared shader nodes now work on point clouds too: they took a flat grey instead of the point colours.
- Attenuated point size now stays between 4 and 12 px on screen by default (it was 1 to 3 px), and Screen
  pixels mode draws 4 px points.
- **A moved dataset has a selection of its own.** In a tileset of tilesets, each dataset moved by its Empty
  is selected in a separate pass for a camera moved the other way, limited to that dataset, and the main
  pass leaves it out. Nothing loads any more for the place the dataset was at, and 32 different offsets are
  followed instead of 6. This is how Cesium for Unreal and Unity handle a moved tileset.
- **Globe navigation: Reset Vertical.** The panel shows how far the ground under the view leans from
  Blender's +Z after a long way on the globe, and *Reset* levels it without changing the picture. The
  section is now unfolded in the Scene Origin panel.
- **Tileset libraries**: with no library file chosen, the bookmark button and *Save to library* now open a
  message with a button to the preferences, instead of a line in the status bar. Long names in the picker
  no longer push their row to the left of the others.
- **Installing the backend where Blender's folder is read-only** (Program Files, a system package): the wheel
  now goes to the Blender user folder and the install is checked. Before, it reported a success and the
  backend was still missing after a restart.
- Platform zips for extensions.blender.org start at Blender 5.0.
- **Tile bounds** (LOD / Streaming panel): a wire outline around every visible tile, drawn in the 3D
  view only, in one colour or a random colour per tile. *Tile objects* outlines what each tile
  holds, splats included, which Blender's own Bounds display skips; *3D Tiles volumes* outlines the
  boxes, spheres and regions the tileset declares. See [Tile bounds](/features/lod-streaming#tile-bounds).
- **A clipping object deleted and recreated under the same name cuts again** on point and splat
  tiles. Their clip node group only compared names, so it kept pointing at the deleted object and
  nothing was cut.
- **Slide decks**: the deck now covers tile bounds, colour by tile level, panoramic cameras, the
  Atmosphere preset, X-ray, voxels, files and export, and the datasets tested; a second deck,
  *Under the hood*, shows how the add-on works inside. Both on the
  [Slide decks](/guide/slide-decks) page, which replaces the Slides page.
- **Docs: new screenshots and a [Videos](/guide/videos) page.** The feature pages show the deck's new screenshots
  (Venice, Giza, Geghard, IGN LiDAR classes, the Bayon, Tokyo, the Grand Canyon). The Videos page has short clips,
  most of them rendered frame by frame with the tiles converged. The screenshots and clips are no longer in git:
  they live on the *Media: screenshots* and *Media: videos* releases, and `scripts/docs-media.mjs` pulls them
  before the site and the decks build.

- **An Empty per dataset in a tileset of tilesets** (cesium-native backend). When a `tileset.json` only gathers
  other tilesets, each of them gets an Empty under the tileset's root, at its centre with Z up, and its tiles
  are parented to it. Typing a Location Z on it shifts that one dataset in height (geoid against ellipsoid);
  the offset is kept per dataset URL with the scene. Level of detail and culling follow the offset (without
  that, a 100 m offset under a low camera lost 45% of the splats on screen). See [A tileset of tilesets](/features/several-tilesets#a-tileset-of-tilesets).
- **Scene origin: a *Dataset* mode.** The origin goes to a dataset of such a tileset, picked by the name of
  its Empty.
- A tileset path on a mapped network drive is stored as its share path when typed or pasted too, not only
  when browsed to.
- **Globe navigation: a place search now shows the place.** With the Globe scaled or turned, a search or a new
  scene origin left the view looking at nothing; the Globe now returns to 1:1 at the new origin, and objects
  parented to it keep their place on the Earth. *Re-anchor Scene Origin* is greyed while Globe Navigation is
  off, where it used the view's pivot instead of the ground. A thin frame around the 3D view shows the mode is
  on. See [Globe navigation](/features/beta#globe-navigation).
- **Tiles no longer shade like pillows.** Tiles without normals (Google Photorealistic 3D Tiles, most
  photogrammetry) showed every tile's outline under a light, most of all on flat water: the skirt around
  each tile bent the normals along its edges. Edges sharper than 50 degrees now split the normals.
- **Globe navigation (beta prototype)**, a folded section of the *Scene Origin* panel. The wheel zooms about the point under
  the cursor, middle drag orbits around it, Shift+middle drag grabs the globe; everything else stays Blender's.
  An *OGC3D Globe* Empty carries every tileset, and objects parented to it move with the planet. Far from the
  ground the wheel scales that Empty instead of moving the view (*To 1:1* undoes it before a render). When the
  gestures stop, the scene origin moves under the view and the tiles are placed again in double precision.
- **Blender's own renders wait for their tiles: F12, Ctrl+F12 and the command line.** Before each frame
  renders, the add-on streams for the scene camera and waits until its tiles have loaded, with the Render
  panel's Settle and Max wait. A frame that reaches Max wait says how many tiles were still loading. In
  the window a stream must be running; `blender -b scene.blend -a` (or `-f`) starts one, with the Warm-up.
  See [Rendering](/features/rendering#f12-ctrlf12-and-the-command-line).
- **The render border (Ctrl+B in a camera view) narrows what a camera stream loads**: only the tiles of
  the part that renders, for *Stream for* Scene camera or Chosen camera, and in renders.
- **The Atmosphere preset no longer deletes your World's nodes.** The sky is an `OGC3D Sky` group
  plugged into the World's output, next to the nodes already there, or in a new *3D Tiles Sky* World
  (the world-icon button). The beauty compositor keeps a compositor tree of yours and puts it back when
  turned off.
- **Concurrent Requests** (was *Parallel DL*) now applies to cesium-native too, live: it was only read
  by the Python backend, and cesium-native stayed at 20 loads. The default is 20.
- *Own SSE* is now the checkbox next to **Tileset Max SSE**. *Imports / tick* and *Build ms while
  navigating* are in a folded **Viewport Performance** section of LOD / Streaming.
- **Preferences**: the cesium-native status and install button at the top; labels and fields share a
  row; *Material controls* is the first beta feature; the backend choice, Direct mesh, the wheel source
  and the timing comparison are in a folded *Developer* section. The maintainer and the website come
  from the extension manifest. *Open the 3D Tiles sidebar* is gone: the add-on no longer opens the
  sidebar when Blender starts or a file loads.
- `scripts/build_platform_zips.py` builds extension zips with the cesium-native-python wheel inside, one per
  platform (Windows x64, Linux x64, macOS ARM) and per Python (Blender 4.2 to 5.0, Blender 5.1 and later), the
  form extensions.blender.org needs. They hold no wheel downloader, so their preferences show no Install or
  Reinstall button. The *release extension* workflow can build them and upload them to the platform. The zip
  on the Releases page stays pure Python, with the wheel installed from the preferences. What still blocks a
  listing is in [extensions.blender.org](/dev/extensions-platform).
- Tiles imported through the glTF importer find their shader nodes by type, so they work with
  Blender's *Translate New Data* on.

## 0.6.4 (2026-11-14)

- **Panoramic cameras.** A panoramic camera as *Scene camera* or *Chosen camera* selects tiles all
  around it, at the panorama's resolution: six 90° views of a cube (five for a 180° fisheye), which
  cesium-native selects for together. See [Panoramic cameras](/features/lod-streaming#panoramic-cameras).
- **Tilesets on a network share can be cached**: *Cache files on network shares* in the add-on
  preferences, off by default. Files read from a NAS (`\\server\share` paths and mapped drives) then
  go through the disk cache: each file is read from the share again only when its date or size
  changed, so coming back to a tileset on a slow NAS no longer reads it all over the network. Files
  on a local disk are read directly, as before.
- **Metadata colours survive reopening a .blend.** The columns, class codes and number ranges the
  workers collect lived in memory only: after reopening a saved file the Metadata panel hid its
  legend and ramp, and the next edit coloured a number column with the class palette. They are
  now rebuilt from the file on load, and number ranges are saved with it. Opening another file
  no longer carries the previous file's columns over.
- **No more errors when stopping a stream.** Stopping while tiles were still loading logged a
  burst of "Tried to call pure virtual function IPrepareRendererResources..." messages: the
  add-on dropped its tile preparer before cesium-native had finished with it.

## 0.6.3 (2026-11-13)

- **`EXT_splat_opacity` honoured.** Tilesets from the 3DGS-PLY-3DTiles converter (William Liu)
  looked like soft blobs at coarse levels: the converter grows the splats it merged ("coverage
  boost") before writing SPZ and keeps the source opacity and pre-boost shape in this extension.
  The add-on now undoes the growth and draws the source opacity, see
  [Gaussian splats](/features/gaussian-splats#gltf-extensions-honoured-and-ignored).

## 0.6.2 (2026-11-12)

- **Scene origin in double precision** (issue 7). The latitude, longitude and height fields are
  single precision in Blender, which moved tiles by up to 0.7 m at longitude 150 and kept the
  local-frame height to 0.5 m. The add-on now keeps the exact values in a scene property, set
  whenever it picks an origin or a field is edited, and places tiles and cameras from it. A new
  *Paste* field under the three takes `latitude, longitude[, height]` with full precision, since a
  value typed in a float field is rounded before the add-on sees it.

## 0.6.1 (2026-11-12)

- **Orthographic views** select tiles through cesium-native's orthographic view state: the frame
  extents are passed as they are, the eye stays on the pivot, and tiles behind the pivot are
  selected. The 1 degree camera emulation and its pull-back are gone.
- **Linux**: HTTPS works on every distribution. The curl backend reads certifi's CA bundle instead
  of the Red Hat path built into the manylinux wheel (cesium-native-python issue 9).
- **Start** reuses the live modal instead of stacking a second one, so menus and keys are no longer
  dropped after Stop then Start in a script. Tiles freed and loaded again under the same key no
  longer leave an orphaned object behind.
- **Development**: the add-on no longer carries its Windows patch for cesium-native-python nor its
  own wheel workflow, since upstream merged the build fixes and a cibuildwheel workflow (#3, #4, #5,
  #7). A Screencasts page in the developer docs describes the two video capture workflows.

## 0.6.0 (2026-11-06)

**Streaming and cameras**

- *Stream for* has a third choice, **Chosen camera**: a camera object selects the tiles while you
  navigate the viewport freely. The setting is also in LOD / Streaming.
- Cap on points / vertices shown (beta), and the size of cesium-native's cache.

**Colours and metadata**

- Colour by **tile level**, **geometric error**, or a **random colour per tile**.
- An **opacity per class**: hide the ground of a LiDAR cloud.
- LiDAR classification read from COPC tiles streamed by 3dtiled, with the LAS class names and colours.
- The Color Ramp of number columns is editable in the panel.

**Point clouds**

- Attenuated point size stays between 1 and 3 px on screen by default (it was 2 to 12 px), so
  coarse tiles no longer show as large discs while finer ones load.

**Nodes**

- Every shared node group has the same row: checkbox, node editor button, reset / delete menu.
- **Demo graphs** for the shared geometry nodes: Suzanne on points, noise displacement, height reveal.
- **Atmosphere preset**: a sun, a matching sky and haze in one click.
- Shared shader nodes: sliders with ranges, albedo strength and saturation from -1 to 2, **X-ray**.
- A button opens a tile's own material. Node graphs are laid out in columns when built or reset.
- The beauty compositor switches edges, AO and haze off in a Cycles viewport, which has no passes
  for them, and back on for F12 renders.

**Raster overlays and libraries**

- Overlay **presets** from a bookmark button: OpenStreetMap, Esri World Imagery, IGN orthophotos;
  keyed ones from the library files.
- A button in the preferences opens a library file in your editor.

**Interface**

- Sidebar reorganised: overlays, clipping and the viewport-region clip in boxes of the main panel;
  panels named Nodes: Material, Geometry, Compositing, Metadata.
- A missing cesium-native backend is shown in red at the top, with the install button.
- Geometry cut for Solid view and exports is on by default.
- *Direct mesh* moved to the Developer box of the add-on preferences and applies to both backends
  (off: tiles go through the glTF importer, to compare or work around a tile).

**Tilesets**

- Tilesets without a location keep their own frame.
- Converter output with many empty levels now refines instead of showing nothing.

**Beta**

- Phases from Grease Pencil or Annotate strokes, painted or outlined; Phases in its own sidebar tab.

**Documentation**

- This site, the slide deck, and a shorter README.

## 0.5.1 (2026-11-04)

- **Quantized-mesh terrain** entries.
- Point **intensity** and other number columns on point clouds, with a custom range for the ramp.

## 0.5.0 (2026-11-04)

- **Raster overlays on point clouds**.
- Default Max SSE is 8 px.
- Voxel Volumes on Blender 4.5.

## 0.4.0 (2026-11-04)

- **Clipping**: polygons and boxes, cut or keep, inside any or all; on meshes, points and splats;
  keyframed volumes in renders; tiles fully cut are not downloaded. Switching modes is instant
  (no material or shader rebuild), and *Cut Geometry* also deletes cut faces for Solid view,
  snapping and exports.
- Several imagery overlays sharing a projection now show together instead of replacing each other.
- **Feature metadata**: tables as vertex attributes, colours per class, metadata in textures,
  per-point and tileset metadata.
- **Voxel tilesets**: blocks, volumes, and colouring other tilesets from voxel classes.
- **Local and NAS tilesets**, **tileset libraries** with search and type filters, a cap on the disk
  cache, **copy into project** (Google, ion and implicit tilesets included).
- Uncompressed Gaussian splat tiles.
- Beta: the phases timeline, material controls.
- The sidebar opens on the 3D Tiles tab. MIT licence.

## 0.3.0 (2026-10-22)

- Packaged as a **Blender extension**; the release workflow builds and validates the zip.
- The cesium-native backend installs from a **wheel on a GitHub Release**, no compiler needed.
- **Stream for the scene camera** and the **converged animation** render.
- **Clip to viewport region** (Alt+B) in Material Preview and Rendered; the *Faces* setting.
- **Shared geometry nodes** on every tile.
- One panel per sidebar section, collapsible and re-orderable.

## Before 0.3.0

The add-on started as a prototype in June 2026 and was reworked in October 2026, when this
repository's history begins: the cesium-native backend, raster overlays and the WGS84 globe, several
tilesets at once, Gaussian splat tiles on Blender 5.3, point clouds, the shared shader group and the
beauty compositor.
