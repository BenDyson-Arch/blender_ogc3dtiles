---
title: "Several tilesets"
description: "The tileset list: entry types, pausing, hiding, a level of detail per tileset"
---

The main panel holds a list of tilesets. They stream together, around the same scene origin and the
same camera: a drone scan inside the city model around it, a point cloud over a globe with imagery.

## Entry types

| Type | Source |
|---|---|
| **3D Tiles** | A `tileset.json` URL, or a local path. |
| **Cesium ion** | An asset id. The token is the one of [Preferences > Tokens and Keys](/guide/installation#tokens-and-keys), or the entry's own *Token Override*; it is only sent to Cesium ion. |
| **WGS84 globe** | A bare globe to drape imagery on. Its *Raster Overlays* are ticked for you. |
| **Quantized-mesh terrain** | The `layer.json` URL of a terrain server. For Cesium World Terrain, use a Cesium ion entry. |
| **3dtiled aggregate** | Many datasets as one [tileset of tilesets](#a-3dtiled-aggregate-set), built by a 3dtiled server from a set name or a manifest file. |

Ion, globe and terrain entries need the cesium-native backend.

![Entry types: WGS84 globe with an OpenStreetMap overlay, 3D Tiles URL with overlays off, Cesium ion asset](/img/tileset_types.png)

## Working with the list

- **+** adds an entry, **-** removes the selected one. Entries added, ticked or removed while
  streaming are picked up at once.
- The **checkbox** of a row pauses that tileset: nothing more is loaded or unloaded, and what is
  loaded stays.
- The **eye** hides it, as in the outliner, and pauses it as the checkbox does: a hidden tileset loads and
  refines nothing until it is shown again.
- Editing the URL of a running entry restarts it with the new URL.
- Each tileset has a root Empty, `3D Tiles · <name>`, and a collection, `Tiles · <name>`. Move, rotate
  or scale the Empty to place the tileset; streaming follows.
- Every root Empty rides one Empty, *OGC3D Globe*, through a *Child Of* constraint rather than parenting, so
  the Outliner shows a single tree. The `3D Tiles` collection holds two collections: `OGC3D Globe`, with
  the Globe, then `Tilesets`, with each tileset's collection and its root, so the Globe reads as their
  parent. A file saved with the older layout is put in this order at the next Start, with the ticks and eyes
  of its collections kept. The Globe stays where it is unless
  [Globe Navigation](/features/beta) moves it; move it yourself to move every tileset at once.
- Two panels are built the same way: **3D Tiles** (the tileset list, the selected tileset's fields under
  it) and **Raster Overlays** (the selected tileset's overlays, the selected overlay's fields under it;
  *Drape on* followed by the tileset's name switches them all on). What can be switched on is a fold with a
  checkbox in its header, as in Blender's own panels: *Clipping*, *Markers* and *Terrain Blending (beta)*
  in 3D Tiles, *Color Correction* in Raster Overlays. A click on the header's name folds it without
  switching it off.
- The *Type* menu shows each type's icon: a globe for the WGS84 globe, a slope for terrain, an
  array for 3D Tiles, nodes for a 3dtiled aggregate, a link for Cesium ion, a picture for an Image Plane.
- Ticking *Raster Overlays* on an entry with no overlay adds an empty one, ready for its URL; the overlay
  library fills it.
- With an empty list the panel says *Add a tileset first:* with the + and bookmark icons.
- **Match Height to Terrain** and **Color correction** are on
  [Heights and colors between tilesets](/features/height-references).

### Copy the whole list to another scene

Two commands at the bottom of Blender's **Edit** menu, also found by name with F3:

- **Copy 3D Tiles Setup** puts the whole list on the clipboard as JSON text: every tileset with its raster overlays,
  clips, color correction and blend settings, the scene origin, and where the 3D viewport looks from.
- **Paste 3D Tiles Setup** adds the tilesets of such a text to the list, in this scene or on another machine. The
  origin, the shared settings and the view come along when the list is empty. A clip object the scene does not have is
  made again from the copied mesh (up to 100 vertices; a larger one is passed by name only).

The text holds the URLs as they are, keys and tokens included: send it as you would send the library file.

## A tileset of tilesets

![The open datasets of a 3dtiled server over a globe with imagery, seen from 7,500 km: a white dot per dataset, 470 of them, most over Europe](/img/markers_globe.jpg)

A `tileset.json` can be nothing but a tree of grouping tiles whose leaves are other tilesets, one per
dataset: every survey of a city, every dataset of a server. With the cesium-native backend each of
those datasets gets its own Empty under the tileset's root, named after the dataset, and its tiles are
parented to it. The name is the property with the semantic `NAME` in the aggregate's 3D Tiles 1.1 tile metadata (the schema
inside the `tileset.json`, or the file its `schemaUri` points to), else the dataset's `name` there (else `title`, `scene` or `label`), with its
`project` in front, and only without one the last telling part of its URL.

Each dataset also gets:

- **A collection of its own**, under the tileset's, named like its Empty, holding the Empty and the dataset's
  tiles. Its eye in the Outliner hides one dataset among overlapping ones (several surveys of one monument).
  A hidden dataset stops streaming: its tiles go and nothing more of it loads until it is shown again. Closing
  the eye of the dataset's Empty does the same.
- **A white dot** in the 3D viewport, of the **Dot radius (px)** set in *Markers* (5
  pixels by default, 0 for none), the same at any distance and any Globe scale: a site of a few metres shows
  from space. A dot is faint where a tile is in front of it, and gone behind the globe. Only a visible
  dataset has one: hide the dataset, or its tileset, and its dot goes. **Click a dot** to select the
  dataset's Empty (Shift click adds to the selection). Not in renders.
- **Its footprint**, an amber outline a few pixels wide at any distance, when the tileset of tilesets gives
  the dataset's extent on the ground: a GeoJSON polygon in degrees in `extras.footprint` of the tile that
  points to the dataset, with `extras.heights` (`[min, max]` in metres) when known, as 3dtiled's aggregates
  do. The outline lies on the ellipsoid at the dataset's lowest height when that is a ground height (-500 to 9,000 m; root volumes are often padded by kilometres), else at 0, and its long edges are cut
  every 0.05° (about 5 km) so they follow the curve of the Earth. Like the dot, it is gone behind the globe,
  faint where a tile is in front of it, and only drawn for a visible dataset; it moves with the dataset's
  Empty. A dataset without a footprint keeps its dot alone, and a dataset with one keeps its dot too. In a
  nested aggregate (`nest=geodetic`), a dataset gets its dot and outline once the group tile that lists it has
  loaded. Not in renders.

The fold **Markers** of 3D Tiles, shown for a tileset of tilesets under *Clipping*, works like the folds
around it: its checkbox turns the Empties and the dots on, and a click on its name folds it. Its
settings are the tileset's own, like those of *Clipping* and *Raster Overlays*: two tilesets of tilesets
can have dots of different sizes, or one of them none. **Footprints**, ticked by default, turns the outlines
on and off; it shows how many of the datasets have one, and is greyed out when none has. On a tileset that is
not streaming yet, a line says so. An outline is drawn at a dataset's Empty, and a dataset only has one
once a tile of it has loaded: to see every outline from far away, **Also the datasets not loaded yet
(beta)** must be ticked, as it is by default (a tileset added before this change keeps the setting it had).
While some are missing for that reason, a line under *Footprints* says how many show (`12 of 108
outlines: tick the box below for all`). *This set gives no footprints* means the server sent none: 3dtiled
gives them for its own sets, not yet for a set made from your manifest of links.

The outlines of all the datasets of a tileset are one batch, built when a dataset's Empty or the list changes
(looked at once a second) and not otherwise: measured on 1,000 datasets of 48 points each, the first build
takes about 80 ms, later ones 13 to 17 ms, the check for a change 3 ms, and the outlines 0.1 ms of each redraw
(medians, Blender 5.3, Intel i7-12800H, NVIDIA RTX A1000 Laptop).

With a dataset's Empty active, the box shows its name and **Copy URL**: the address of that dataset's own
tileset.json, made whole when the tileset of tilesets gives it as a relative path. The same address is the custom property
`ogc3dtiles_dataset` of the Empty (*Object Properties > Custom Properties*).

The Empty sits at the centre of the dataset's bounding volume, unless that is far off the ground: the box
of a country-wide LiDAR in a projected grid can have its centre hundreds of kilometres up. Above 9 km or
more than 500 m under the ellipsoid, the Empty goes to the ellipsoid on the same vertical.

**A tileset that pages itself is not a set of datasets.** A large tileset can be cut into many `tileset.json`
files, each covering a part of the world: 3dtiled's buildings tileset is a quadtree of such files, the first ones a
quarter of the globe each. They are the same dataset, cut in pages, but nothing in the file says so. Taken for
datasets, each got its own Empty at the centre of its region. For a quarter of the globe, that centre lies
thousands of kilometres from the tiles, deep under the surface, and Blender's grab (G) moves at the speed of
its pivot's distance: 100 px of mouse moved such an Empty 96 km. So a child `tileset.json` whose region is
wider than about 990 km (from its centre to a corner) is not taken for a dataset: its tiles hang under the
tileset's root Empty, and the same grab moves 78 m.

For a tileset you produce: mark the files that are only pages of one dataset with `"extras": {"cell": ...}` on
the tile that points to them (any value). The add-on never takes such a tile for a dataset, whatever its size.

**Also the datasets not loaded yet (beta)**, the second checkbox, ticked by default, makes those Empties at Start for every
dataset the aggregate's `tileset.json` lists, before any tile of it is loaded: a sphere at its centre. The
sphere has the dataset's size, up to a kilometre: Blender draws an Empty no larger, which is what the dots are
for. With markers on, a dataset keeps its sphere once its tiles are in. *Scene > Origin > Dataset* then lists them all, so the origin can go to a dataset on the other side
of the world, and its tiles load there. A marker becomes the dataset's ordinary Empty with its first tile.
Unticking removes the markers no tile took over. It reads the root `tileset.json` only: datasets listed in
a sub-tileset of a very large aggregate get no marker yet. The grouping tiles get none.

- The Empty appears with the dataset's first tile, at the dataset's centre, with its Z along the local
  vertical. Its location, rotation and scale start at zero: what you type there is an offset.
  **Location Z** is a height offset, for a dataset whose heights are above the geoid among others
  above the ellipsoid.
- The offset is kept on the tileset's entry, per dataset URL, and saved with the .blend. It comes back
  after a Stop, a reload, or with a dataset that loads later.
- Level of detail and culling follow the offset. cesium-native only knows where the dataset says it
  is, so a moved dataset is selected for a camera moved the other way. Cesium for Unreal and Cesium
  for Unity do the same for a tileset that was moved: the camera goes into the tileset's frame, the
  tiles stay where they are. Here each moved dataset gets a selection pass of its own, limited to
  that dataset, and the main pass leaves it out: nothing is loaded for the place the dataset is no
  longer at. Measured on two splat datasets side by side, one moved 100 m up or down under a camera
  looking towards the horizon: the moved one shows exactly the tiles a camera moved the other way
  would get, and the other one does not change. Without this, 45% of the splats that should be on
  screen were missing in the same test.
- Datasets sharing the same offset share one pass, and up to 32 different offsets are followed per
  tileset, those of the datasets with most tiles first. A scaled dataset keeps the level of detail
  of its original size.
- The names of the Empties also serve the scene origin: its *Dataset* mode puts the origin at the
  dataset picked by name. See [Scene origin](/features/scene-origin#dataset).
- The checkbox of the *Markers* fold of 3D Tiles turns this off for the tiles
  loaded from then on.
- A tileset that pages its own hierarchy through external files, as Google Photorealistic 3D Tiles
  does, has no datasets and gets no extra Empty.

## A 3dtiled aggregate set

[3dtiled](https://github.com/Iconem/3dtiled-to-3dtiles) is a tile server that can build such a tileset of tilesets on
request, from a list of datasets: 3D Tiles, and Potree or COPC point clouds it converts as they stream. An
entry of type **3dtiled aggregate** asks it for one. Its **Set** field takes either:

- **A set name** the server knows. `opendata` is public: ten photogrammetry meshes of cities on four
  continents. `open` is every open dataset the server lists (2,402 of them on 7 December 2026). The library
  picker (the bookmark button) has them under *3dtiled aggregate sets*, with no library file needed, along
  with a cut of `open`, the scans up to 20 km wide (`max_km=20`). A dataset whose size the server does not
  know is left out with the wide ones: its place is not known either. Three photomesh sets are there too.
  The textured meshes of cities worldwide come as the server's two halves by size:
  `photomeshes-world-small`, the meshes under 50 km on their longer side (1,404 on 8 December 2026), and
  `photomeshes-world-large`, those of 50 km and more (17, regions and countries). A mesh of unknown size is
  in the small half, so the two add up to the whole set, `photomeshes-world` (1,421), which still works as a
  typed set name. Most are I3S layers the server streams as 3D Tiles, and many are not declared open data,
  so check a dataset's licence. The entry *3D Tiles only* keeps the meshes of
  the whole set that are 3D Tiles and streams each from its producer's own server (167 on 9 December 2026):
  with `direct=1` the 3dtiled server gives the list of datasets only, and no tileset or tile passes through
  it, so nothing is proxied, repaired or converted. That leaves out the other formats, the old tilesets with
  glTF 1.0 tiles, the hosts that want a key, and the tilesets the server found malformed, which only stream
  well through its repair (28 that day). `direct=1` goes in **Parameters** for the same cut
  of another set. Two milder cuts keep the server in between: `format=3dtiles` keeps the 3D Tiles, and
  `upgrade=0` leaves out the old ones with glTF 1.0 tiles, which the server converts. The third set is `cities`, the
  meshes their agencies publish (58). Five more sets are listed,
  outside the server's `open` set: `restricted-meshes`, I3S city meshes whose licence limits use (54);
  `splats-world`, Gaussian splat tilesets from ArcGIS Online, not declared open data (146); `japan-pointclouds`,
  colour aerial point clouds of Tokyo, Shizuoka and the Noto peninsula, CC BY 4.0 (109); `vendor-meshes`, demo
  meshes from vendors (Skyline, Maxar and others), not declared open data (320); `heritage-meshes`, georeferenced
  meshes of monuments and archaeological sites, most licences not stated (35); `iconem-public`, the heritage
  sites scanned by Iconem whose projects are public on app.iconem.com, most of them Potree point clouds,
  © Iconem (99 on 9 December 2026). One more cut of `open` is
  listed: `pointclouds-world`, point clouds worldwide, most of them I3S layers from ArcGIS Online (FEMA's,
  Puerto Rico's, Poland's, Spain's; 401). Check a dataset's licence before using it.

  The numbers above are an example: the sets grow, and the add-on does not write them down. When the picker
  opens, it asks the server in the background, once a session, for
  [`/aggregate/demo.json`](https://3dtiled.iconem.com/aggregate/demo.json) (every set the server lists, with
  its size) and, for an entry with filters such as `format=` or `max_km=`, the set's `index.json` with them.
  Each set's row then shows its count in front of its name (`3dtiled aggregate sets / (1,404) 3dtiled
  photomeshes worldwide, under 50 km`), and its tooltip the count by format (`1,404 datasets: 1,180 I3S, 218 3D
  Tiles, 5 Potree, 1 COPC`). The rows of a picker that was open before the answer came show the counts as soon
  as you type in its search field, or the next time it opens; tooltips show them at once. Offline, there is no
  count. An aggregate entry's panel shows the same line under **Parameters**, the breakdown asked for in the
  background the first time the panel shows that set this session.
- **A manifest file**: a JSON list of datasets, kept wherever the team keeps it, a NAS share for one.

  ```json
  {"label": "Our sites",
   "entries": [
     {"url": "https://example.org/a/cloud.js", "format": "potree", "name": "Site A, 2024"},
     {"url": "https://example.org/b/tileset.json", "format": "3dtiles", "name": "Site B"}]}
  ```

  `format` is `potree`, `copc` or `3dtiles`. On Start the file is sent to the server, which answers with a
  set name made of a hash of the entries. The server never lists that set: whoever has the file can open
  it, nobody else can guess it. Sending the same file again gives the same set, so the file is the
  up-to-date source: edit it, and a running entry restarts on the new list. The server keeps a posted set a
  week after its last use; Start sends it again in any case.

![An entry of type 3dtiled aggregate whose set is a manifest file on a network share](/img/aggregate_entry.png)

**Parameters** is more of the server's query, as in a URL: `nest=geodetic` (the default here) or
`nest=mercator` choose how the datasets are grouped, `only=`, `exclude=` and `format=` choose among them.

**Pass Stream Settings to Members** asks the server for the members' tiles compressed as **Compression** says
(*Meshopt*, the default: `transform=meshopt`; *Original*: as the members serve them) and, with **Lean Tiles
(Buildings)**, lean, by what the scene reads (`lean=1`, or `lean=normals` while *Read feature metadata* is on:
no normals, the vertices welded). Lean is for sets of untextured buildings, which then shade flat and build
faster; leave it off for photomeshes, which would lose the normals they carry.

The settings go on the aggregate's request only, and the server passes them on. The add-on cannot add them to
the members' requests itself: cesium-native reads the members' URLs from the aggregate's tileset.json and
fetches them on its own, through its C++ downloader, which Python does not see. Rewriting every request would
need a Python downloader, and slower loading. The server knows which members it streams itself, so it adds
the settings to those: its I3S and point cloud streams (604 of the 722 members `photomeshes-world` had on 6
December, 26 of the 58 of `cities`). The producers' own 3D Tiles never get them, since they would not
understand them. A server that does not forward them ignores them
([3dtiled PR #3](https://github.com/Iconem/3dtiled-to-3dtiles/pull/3) adds the forwarding).
Both are off by default: lean photomeshes lose their normals for the smooth shading split at 50 degrees (see
[glTF to Blender](/dev/gltf-to-blender#normals-and-shading)), and the measurements are in
[performance](/dev/performance#lean-buildings-shaded-flat). A parameter **Parameters** already says (`lean=0`)
is kept.

The server is *3dtiled Server* in the add-on preferences, `https://3dtiled.iconem.com` by default. When it
does not answer within 3 seconds on Start, *Fallback Server* is used instead: by default
`http://localhost:3001`, the tile server of the 3D Tiled desktop app on your computer while the app is open,
which serves the same sets and takes the same manifests. Empty it for no fallback. A manifest's links are
sent to the server in use and to no one else, and are not kept in the add-on or in the .blend, which holds
the file's path. A library entry of this type holds the path too.

## Level of detail

**Max SSE (live)** (at the top of LOD / Streaming) applies to every tileset, live. Lower is finer and heavier. Tick
**Tileset Max SSE** in an entry's folded **Overrides** to give that tileset its own value.

The value is the error a tile declares, in screen pixels, so what a number looks like depends on the
data and on the tool that tiled it:

- on Google Photorealistic 3D Tiles at 8 px, the median triangle edge measured 3.3 px;
- a COPC point cloud that declared more error than its point spacing (1.2 px between points at 3.2 px
  of error) looked fine at 16 to 32 px.

The view that selects the tiles can be another camera than the one you navigate with: see
[Rendering](/features/rendering).

## How an entry gets its name

An entry is first named from its URL: the folder that holds its `tileset.json`, or `tileset 1`, `tileset 2`.
When you press Start and its `tileset.json` has been read, the add-on looks for the name the tileset gives
itself, and renames the entry after it. Its root Empty (`3D Tiles · <name>`) and its collection
(`Tiles · <name>`) follow.

**A name you typed is never touched.** Only an entry that still has the name made from its URL is renamed.
An entry also keeps its name when another entry, Empty or collection already has the new one.

What is read, in this order. The first text of 2 to 80 characters that is not a generic word wins
(`tileset`, `untitled`, `cloud`, `root`, `scene`, `layer`, `default` and `name` are skipped):

1. the property with the semantic `NAME` in the tileset's 3D Tiles 1.1 metadata (the schema inside the
   `tileset.json`, or the file its `schemaUri` points to);
2. in `asset.extras`: `name`, `title`, `label`, then `builder.name` (the name a 3dtiled aggregate gives the
   tileset it builds);
3. at the top level of the file: `name`, `title`, `label`;
4. in `properties`: `name`, `title`;
5. in the tileset metadata (`metadata.properties`): `name`, `title`;
6. `asset.title`, `asset.name`, `schema.name`, then the first of `layers`: `name`, `alias`;
7. a description: `asset.extras.description`, then `description`.

Keys are read in any case (`Name`, `TITLE`). The name is cut at 40 characters. This is the rule the
[3dtiled](https://github.com/Iconem/3dtiled-to-3dtiles) project uses for its own dataset titles, so the same
file gets the same name in both. Most tilesets carry no name: the entry then keeps the one from its URL. Entries
of other types (Cesium ion, Google, a globe, an Image Plane, an aggregate) are not renamed.

## Details

- Two entries with the same name get separate collections (`... - 2`), and the entry is renamed to
  match.
- Share links (`/s/<token>/<asset>.json`) are labelled by the asset, never by the token.
- *Start* discards the tiles a previous *Stop* left on screen.
- Load order: missing ancestors first, then shallow tiles, then by screen-space error weighted toward
  the centre of the view, as CesiumJS does. With the pure Python backend, *Foveation cone* and *Edge
  SSE relax* (Advanced) tune that weighting.
