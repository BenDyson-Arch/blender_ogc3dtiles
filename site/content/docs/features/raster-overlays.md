---
title: "Raster overlays"
description: "Imagery draped on tiles: OpenStreetMap, Esri, IGN, your own WMTS or WMS, Google, Bing"
---

![Raster overlays: OpenStreetMap draped on Google Photorealistic 3D Tiles over the Colosseum at opacity 1 and 0.5, and a top view](/img/raster_overlays.jpg)

A raster overlay drapes a map or an aerial image on a tileset, the way Cesium for Unreal and Unity
do. It needs the cesium-native backend.

## Add one

1. Select a tileset in **3D Tiles**, open **Raster Overlays**, the section under it in the Data panel, and
   tick *Drape on* followed by the tileset's name.
2. Press the **bookmark button** under + / - and pick a preset (type a few letters to narrow the list down),
   or press **+** and fill in a source.

   ![The overlay library with "bing" typed in its search box: two presets left](/img/overlay_library_search.png)

3. Press Start. If the tileset is already streaming, the overlay appears at once.

| Preset | Key |
|---|---|
| OpenStreetMap | none |
| Esri World Imagery | none |
| IGN orthophotos, France (WMTS or WMS) | none |
| Natural Earth II (TMS), Cesium's low-resolution world, levels 0 to 2 | none |
| Venice 1729, Allmaps (XYZ), the map of the Image Plane below | none |
| Google Map Tiles, Bing Maps | yours, in [Preferences > Tokens and Keys](/guide/installation#tokens-and-keys), or the overlay's own *Token Override* |

Your own sources: a URL template with `{z}/{x}/{y}`, TMS, WMTS, WMS, a Cesium ion imagery asset, Bing
Maps, Google Map Tiles. A template pasted from a browser, with `%7Bz%7D` for `{z}`, works as it is. A
template can also hold `{q}` (or `{quadkey}`), the Bing quadkey of the tile, and a range of subdomains such as
`{0-3}` or `{a-c}`: `https://ecn.t{0-3}.tiles.virtualearth.net/tiles/a{q}.jpeg?g=15000`.

## Adjust it

- **Opacity** is live.
- **Opacity** at the top of the box is the opacity of all the entry's overlays at once: it multiplies each
  overlay's own Opacity. Live too.
- Ticking or unticking an overlay is live. To apply an edited URL, untick it, then tick it again.
- Several overlays stack in the order of the list.
- **Raster detail px**, just above the list (4 by default), sets how sharp the imagery of the tileset's overlays
  is: higher is coarser, with far fewer downloads. See below. It applies to every overlay of the tileset.
- The images are saved in the .blend, so a saved scene keeps its drape.

## How the imagery level is chosen

For each geometry tile, cesium-native estimates how many pixels the tile covers on screen at the moment
it is replaced by its children: its size on the ground x the tileset's *Max SSE* / its geometric error.
It divides that by *Raster detail px* and picks the imagery level whose texels come closest to that
count, within the overlay's *Min level* and *Max level*.

So one imagery texel covers about *Raster detail px* screen pixels on the tile being shown, wherever you
look from:

- **Raster detail px** is what sets the sharpness on screen: 1 for a texel per pixel, 4 for a texel per
  4 pixels (the default), higher for blurrier imagery and fewer downloads.
- **Max SSE** changes which geometry tiles are shown. A higher value shows coarser tiles, and each gets
  imagery as many times finer, so the sharpness on screen stays about the same; what changes is the number of
  tiles and the imagery requests that go with them.
- **Max level** caps it: past the finest level the server has, the imagery stops getting sharper.

Each image is cut to the rectangle of its geometry tile, so its size in pixels says little: a 10 m land-cover
map at level 14 gives a terrain tile 200 m wide an image of about 32 x 47 pixels, which is all the data has.

(cesium-native v0.59: `RasterOverlayUtilities::computeDesiredScreenPixels`,
`QuadtreeRasterOverlayTileProvider::computeLevelFromTargetScreenPixels`.)

## Scatter on colours

Scatter on colours is a beta feature: tick **Scatter on colours** under *Beta features* in the add-on
preferences to show it.

An overlay can serve as a mask: tick **Scatter on colours (mask)**, the folded section under the overlay's settings
(unticked by default), and every tile that gets the overlay also gets objects where the overlay shows the colour of a class. Trees on the forest class of a
land-cover map, low shrubs on its rangeland, for instance. Tiles streamed later are scattered too, and a finer
image of the overlay replaces the coarser one on each tile.

The mask does not need to be seen. Stream the land cover with *Opacity* 0 and an aerial or satellite overlay
above or below it in the list: the tiles show the aerial image, the objects follow the land cover. The
scatter reads the mask's own image, not the colour the tile ends up with.

![Above Lake Annecy: Esri aerial shown, Esri 10 m land cover hidden at Opacity 0 and used as the mask. Two classes: trees (dark cones) on the forest class, rangeland (small brown cones) on the meadows](/img/scatter_classes.jpg)

Ticking the box adds one class, the trees of Esri's land cover. **+** adds another, **−** removes the selected
one. Each class has its own settings:

| Setting | What it does |
|---|---|
| Colour | The mask colour of the class. Pick it with the eyedropper over the overlay in the viewport (with its Opacity above 0 while you pick). The default is the trees class of Esri's 10 m land cover (53, 130, 33). |
| Tolerance | How far from the colour a pixel may be (distance in RGB, 0 to 1.7). |
| Density | Objects per square metre: 0.004 is one per 250 m². |
| Max | At most this many on one tile, whatever its area, so far and coarse tiles get no more than near ones. |
| Object, Size | The object to scatter (a cone 12 m tall, in a darker shade of the class colour, when empty), and its scale. Each copy varies from 0.6 to 1.4 times the size and turns at random. |
| Stand | **Up** (the default): the objects stand along the scene's +Z, as trees do on a slope. **Along Normal**: perpendicular to the surface under them. |

Each tile gets one Geometry Nodes modifier per class, *Scatter* followed by the overlay's id and the class
number, all using the shared group *OGC3D Scatter*: edit it to change what is instanced or how. The classes
of a tile use different random seeds. With no overlay set to scatter, streaming does nothing more.

Measured on Cesium World Terrain over Lake Annecy, the Esri aerial shown and the land cover hidden, two
classes (trees, and rangeland at 0.01 per m²): 843 tiles scattered with 306,000 objects in the first view,
1,087 tiles and 496,000 objects after turning round. Unticking the box removed every modifier.

Esri's land cover colours, for the classes: trees (53, 130, 33), rangeland (239, 207, 168), crops
(255, 219, 92), built area (237, 2, 42), water (26, 91, 171).

A land-cover overlay to try, Esri's 10 m map from Sentinel-2 (a URL template overlay, *Max level* 14):

```
https://ic.imagery1.arcgis.com/arcgis/rest/services/Sentinel2_10m_LandCover/ImageServer/exportImage?bbox={westDegrees},{southDegrees},{eastDegrees},{northDegrees}&bboxSR=4326&imageSR=3857&size={width},{height}&format=png&f=image
```

## Water from vector data

An overlay of type **GeoJSON** takes a GeoJSON file or URL and has cesium-native draw it into imagery
(`GeoJsonDocumentRasterOverlay`): polygons filled, lines and polygon outlines stroked, transparent elsewhere.

- **File / URL**: a path or an http(s) address. The folder button at its right picks a `.geojson` or `.json`
  file from disk.
- **Fill** is the colour the polygons are filled with, **Stroke** the colour of the lines (LineStrings) and
  of the polygons' outlines. Both are white by default. Each has an opacity (the A of the colour picker): a
  swatch then shows a checkerboard in its right half. A fill at 0.5 lets what is below show through at half
  strength, as the overlay's own *Opacity* does.
- **Line width** is the width of the lines and outlines on the ground, in metres (4 m by default). Type a
  unit for a larger one: `20 km` for a country seen from space. A line thinner than a texel of the raster
  hardly shows, so a width in metres that suits a city is invisible on a continent. 0 draws no line and no
  outline.

Changing them restarts the overlay. They are saved in the .blend and in libraries.

![Japan's polygons from a GeoJSON on the WGS84 globe over Natural Earth II: fill blue at opacity 0.5, the relief showing through, stroke red, 20 km wide](/img/geojson_fill_stroke.jpg)

Its alpha is a clean mask, sharp at any distance, for:

- **Water** (an experiment, with no control in the sidebar yet: set `overlay.water = True` from Python). Every tile the overlay reaches gets the shared group
  *OGC3D Water* between its surface and the material output: a glossy surface with waves (noise as a bump,
  IOR 1.33) where the mask is 1. It works at Opacity 0, so the lake can keep the aerial image's colour below
  its reflections. Edit the group to change the water of every tile at once (colour, wave scale and height).
- **A scatter class**: the same mask drives Scatter on colours, with white as the class colour.

![Lake Annecy from 90 m above the water: with the OSM lake as a water mask (top), and the aerial image alone (bottom). EEVEE with ray tracing, the tiles still loading](/img/water_annecy.jpg)

For OpenStreetMap water, export the polygons from [Overpass Turbo](https://overpass-turbo.eu) (Export >
GeoJSON), or fetch one lake as a polygon from Nominatim (`format=geojson&polygon_geojson=1`). Tested on Lake
Annecy (the lake's OSM polygon, 64 KB) over Cesium World Terrain with the Esri aerial: 2,318 tile materials got
the group, and setting it back to False removed it from all of them.

The file is read once, when the overlay starts, so it suits a lake, a river or a district, not a country.
Vector tiles (MVT, PMTiles, MLT) can't come through cesium-native yet
([issue 1377](https://github.com/CesiumGS/cesium-native/issues/1377)), and nothing turns vector data into
geometry (extruded buildings, roads as curves).

## On point clouds and splats

Point clouds take overlays too: each point shows the map under it, seen from above, on walls as on
roofs. It costs 8 bytes more per point. Gaussian splat tiles do not take overlays.

## A globe or a terrain to drape on

![WGS84 globe entry with the OpenStreetMap overlay ticked live, over Rome](/img/globe_osm.jpg)

When there is no 3D Tiles content where you look, add a tileset entry of another type:

- **WGS84 globe**: a bare globe, subdivided as the camera gets closer.
- **Quantized-mesh terrain**: the `layer.json` URL of a terrain server, such as
  [swisstopo's](https://3d.geo.admin.ch/ch.swisstopo.terrain.3d/v1/layer.json). For Cesium World
  Terrain, use a Cesium ion entry.

Both cover the whole world, so give the scene an origin first: *Enter Coordinates*, or *Search for a Place*, in
[Scene origin](/features/scene-origin).

### A terrain server on your own machine

Any server that answers with a `layer.json` works, one on your own machine included. Here the Terrain
service of the [3D Tiled](https://github.com/Iconem/3dtiled-to-3dtiles/releases) local middleware serves the Mapterhorn elevation data as quantized-mesh on
`http://127.0.0.1:3400`. The entry is a *Quantized-mesh terrain*, and two *URL template* overlays from the
same service are draped on it: a sky-view factor shading at 62% opacity over a hypsometric tint. The scene
origin was put on the Matterhorn with *Search for a Place*.

![Blender with the Matterhorn streamed as terrain from a local quantized-mesh service, shaded by two raster overlays; the window of the local service is beside it, its Terrain tab showing the source and its address](/img/terrain_local_service.jpg)

## An Image Plane: imagery on its own

![A georeferenced 18th-century map of Venice on an Image Plane 40 m above Google Photorealistic 3D Tiles: where the map has no data the plane is see-through and the lagoon, the islands and the mainland of Google's tiles show](/img/image_plane_venice.jpg)

**See it in the [Allmaps viewer](https://viewer.allmaps.org/?url=https%3A%2F%2Fannotations.allmaps.org%2Fmaps%2F9d7b7a5682e89f4d)
or in [Terrain Viewer](https://terrain-viewer.iconem.com/?zoom=14.93&lat=45.4364&lng=12.3331&showHillshade=false&showRasterBasemap=true&overlayBasemapIds=custom-basemap-allmaps-9d7b7a5682e89f4d&splitRatio=0.449).**
The map is the *Nuova Pianta dell'Inclita Città di Venezia* of the Thüringer Universitäts- und
Landesbibliothek Jena ([IIIF manifest](https://collections.thulb.uni-jena.de/api/iiif/presentation/v2/HisBest_derivate_00016950/manifest)),
georeferenced in Allmaps. The overlay's URL is Allmaps' tile server, which serves the warped map as an XYZ template:
`https://allmaps.xyz/{z}/{x}/{y}.png?url=https%3A%2F%2Fannotations.allmaps.org%2Fmaps%2F9d7b7a5682e89f4d`.

An entry of type **Image Plane** is a surface that only carries its raster overlays: a georeferenced historical
map served as an XYZ template, an orthophoto, a GeoJSON mask. It needs no URL; its overlays box comes first,
open, with one empty overlay to fill. Where none of its overlays has imagery (outside a map's outline, a
transparent pixel, a raster not loaded yet) the plane is see-through, so it can lie over Google 3D Tiles or a
terrain. A tile the server answers 404 for shows the imagery of the tile above it, enlarged, when there is one
(cesium-native's choice): Esri World Imagery past its last level over the ocean shows its coarser ocean, not
holes.

- **Flat** (the default) lays the plane on the plane tangent to the Earth at the
  [scene origin](/features/scene-origin): it is Blender's ground. **Ellipsoid** bends it with the Earth,
  raised by the origin's height so that both meet at the origin. Over 100 km the flat plane stands about 800 m
  above the ellipsoid.
- **Height** raises the plane by that many metres. It is the Z of the plane's root Empty (a driver), so the
  plane moves at once, with no reload, and Height can be keyframed. The button at its right is
  *Match Height to Terrain*: it puts the plane on the terrain that streams, through Height.
- **Area** (west, south, east, north, in degrees), a box, folded at first, that only shows when an overlay
  needs it: where the
  overlays without an extent of their own (URL templates, Cesium ion, Bing, Google, WMS) are limited to.
  **From View** fills it with the ground the 3D view sees; a corner of the view above the horizon stops 50 km
  away. Without an area such an overlay covers the world: the plane streams everywhere, and the server may
  answer 404 outside its map, which is fine.
- The plane's tiles are only loaded over the **union of its overlays' footprints**: the area for those
  without an extent, the features' extent for a GeoJSON, the bounding box of a TMS's `tilemapresource.xml`,
  the layer's `WGS84BoundingBox` in a WMTS server's capabilities. A footprint that is the whole world (IGN's
  orthophotos, which include the overseas territories) gives way to the area, and the Area box shows.
- A GeoJSON overlay on a plane draws its features in its own colours: a blue fill at 0.45 opacity over the
  map, an orange stroke 15 m wide, for instance.

  ![An Image Plane over Venice with the 1729 map and a GeoJSON overlay on top: two polygons filled in blue at 0.45 opacity, the map showing through, their outlines and two lines in orange, 15 m wide](/img/image_plane_geojson_styled.jpg)

- A [clip box](/features/clipping) clips the plane like any tileset. Keyframe the box's location and the map
  is revealed as the box slides over it.

Changing the shape, the area or the scene origin starts the plane again: its tiles come back from the HTTP
cache. Height does not.

How it is made: the plane is cesium-native's WGS84 globe, whose quadtree gives the level of detail, and
cesium-native sizes each raster from the tile's size on screen, so the imagery is finer than the triangles. A
`RasterizedPolygonsTileExcluder` keeps the tiles inside the footprints. The load threads press each tile's
vertices onto the plane, at height 0, after cesium-native has computed its overlay texture coordinates, so the imagery stays
where it belongs. The plane's material feeds the union of its overlays' alphas to the shader's Alpha
(*Dithered* render method, transparent shadows), and tests that the overlay coordinates fall inside the raster,
so a raster that covers part of a tile is not stretched past its edge. Its tiles come from the tile pool, with
a material template of their own.

**A coarser mesh.** cesium-native makes every tile of the globe a grid of 24 x 24 vertices, whatever its
size. The load threads keep fewer of them when the imagery stays in place: a city-sized tile becomes 4
vertices and 2 triangles. The overlay coordinates are cesium-native's own at the vertices kept. Between them
the GPU interpolates them in straight lines, so the imagery may shift where the true coordinates bend (Web
Mercator does, with latitude; flattening a big tile onto the plane does too). The add-on checks every vertex
it drops and keeps the error under half a texel of the finest raster a tile can get (2,048 texels across). On
the Ellipsoid and the bare globe, it also keeps the surface and the tile edges that close, so big tiles at low
levels keep more vertices and neighbouring tiles show no cracks. A flat plane has no cracks: all its tiles lie
at height 0. The bare WGS84 globe gets the same coarser mesh.

![The Venice map on an Image Plane in wireframe: 576 vertices a tile before, 4 vertices a tile now; the imagery is the same](/img/image_plane_coarse_mesh.jpg)

Measured over Venice (the map on a flat plane, Material Preview, 40 s from Start, the same view): the 270 tiles
all load either way. The 98 tiles shown hold 392 vertices instead of 56,448; 4 vertices a tile (median; 49 at
the 90th percentile, the bigger tiles). The bare globe with Natural Earth II, 25 s: the same 1,510 tiles, 852
shown, 12,977 vertices instead of 490,752. A tile's build on Blender's main thread does not change (0.48 ms
against 0.40, medians): its cost is the object, not the vertices. In the load threads the check costs 0.4 to
0.9 ms of numpy a tile; waiting for Python's lock, a tile spends 8 to 10 ms there on a plane and 35 to 41 ms
on a globe (medians), against 4 to 5 ms with the full grid.

Is it worth it? Measured again with and without ([Performance](/dev/performance#round-9)): on a plane the
views are complete as soon either way. On a bare globe a view is complete about half a second later with the
coarser mesh (2.2 to 2.9 s after a move instead of 1.7 to 2.2 s), and Blender's update after each step is 5
to 12 ms instead of 8 to 36 ms. It stays on by default. **Globe and Image Plane tiles on a coarser mesh**, in
the add-on preferences under *Developer*, turns it off: tiles then keep cesium-native's grid.

Measured over Venice before the coarser mesh (Google 3D Tiles and the plane, Material Preview, 3,674 plane tiles of 576 vertices):
the build of a plane tile on Blender's main thread is 0.75 ms (median; 0.51 to 1.76 ms from the 10th to the
90th percentile), 3,668 of them from the pool; the plane's material step adds 0.001 ms. Pressing a tile in a
load thread takes 0.4 ms of numpy. Limits: the tiles are selected from the ellipsoid's bounding volumes, so far
from the origin a flat plane may be culled or refined a little early or late; the plane needs *Direct mesh*
(the default) and the cesium-native backend.

## How it works

cesium-native projects each tile onto the overlay's tiling scheme, adds a set of texture coordinates
to the tile (`_CESIUMOVERLAY_<n>`), and streams the raster tiles that cover it at a resolution
matching the tile's size on screen. The add-on makes each raster a Blender image and adds, in the
tile's material, a *UV Map, Mapping, Image Texture, Mix* chain over the tile's own colour. For point
clouds the coordinates are computed per point, in the overlay's own projection, so the cloud's
coordinate system does not matter.

Terrarium and Terrain-RGB elevation rasters are not terrain sources in cesium-native.
