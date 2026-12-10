---
title: "Scene origin"
description: "Where the Blender origin sits on the globe, and how to move it to a place by name"
---

3D Tiles are positioned on the globe; Blender works best near its own origin. The **Scene** panel,
first in the sidebar, says under Start / Stop which point of the globe the Blender origin stands on. Every tileset
shares it, with X to the east, Y to the north, Z up, in metres.

Under Start / Stop the panel has the origin:

- **Origin**, a dropdown with where it comes from: **Scene Georeference** (when the scene has one set by
  another tool), **First Tileset**, **Place**, **Dataset** or **Coordinates**. A choice that would move the
  origin asks first. The button beside it is **Reset Origin**;
- under it, always shown, the chosen source's own fields: *Reuse Within (km)*, the place search, the
  dataset field, the pasted coordinates, or the georeference's details. Until the origin is set, a grey
  line says so (*Not set: the first tileset sets it*); once it is written as the scene's georeference, a
  grey line gives its CRS (*Scene georeference: EPSG:32633*);
- **Coordinates**, folded: the origin's latitude, longitude and height, the 3D cursor's, the cursor in
  ECEF (metres from the centre of the Earth), and how the east, north and up axes map onto Blender's
  X, Y and Z;
- **Origin Options**, folded: **Origin at 3D Cursor** and **Origin to Sun Position**;
- **Globe Navigation (beta)**, folded: see [Globe navigation](/features/beta).

| Source | The origin is |
|---|---|
| **Scene Georeference** | Shown when the scene has one: see [below](#blendergis-georeference). |
| **First Tileset** | The centre of the first tileset of the list that is ticked, visible (its eye in the list) and has a place. A tileset further down, a hidden one and a global one (Google, a terrain layer, the bare globe) wait up to 10 s for those before them to say where they are. A later Start keeps it when the new tileset is within *Reuse within* km of it (10 km by default; the field is in the Globe Navigation section while Globe Navigation is on); otherwise the scene is re-centred. *Reuse Within (km)* shows under the dropdown. |
| **Place** | A place found by name. |
| **Dataset** | The centre of a dataset of a [tileset of tilesets](/features/several-tilesets#a-tileset-of-tilesets), picked by name. |
| **Coordinates** | The coordinates you paste: latitude, longitude[, height], or easting, northing in a projected CRS (*Paste In*). The exact *Latitude*, *Longitude* and *Height* fields under it hold the current origin, so switching from another source keeps it where it is. |

The origin is saved in the .blend. **Reset Origin**, the button beside the dropdown, forgets it: the next Start re-centres on the first
tileset, and writes the scene's georeference there.

**Origin at 3D Cursor** (in *Origin Options*) puts the origin where the 3D cursor is: its position becomes the latitude,
longitude and ellipsoid height of the exact fields, and the view keeps looking at the same place. The
cursor goes back to 0; once the scene has the georeference the add-on wrote, Z is the height, so the
cursor keeps its Z and the georeference is written again at the cursor. A running stream restarts there. Place the cursor on a tile with Shift+Right-click, for instance to
render a spot far from the first origin without the precision loss of large coordinates.

![Google Photorealistic 3D Tiles in Cycles, the scene origin on Notre-Dame de Paris](/img/origin_notre_dame.jpg)

![Origin on Tokyo Tower](/img/origin_tokyo.jpg)

![Origin on the Colosseum](/img/origin_colosseum.jpg)

![Origin on the Grand Canyon, from Yavapai Point](/img/origin_grand_canyon.jpg)

## The sun of a date and a time

Blender's own [Sun Position](https://extensions.blender.org/add-ons/sun-position/) extension places a Sun
light from a latitude, a longitude, a date and a time. **Origin to Sun Position**, in *Origin Options*, gives it the scene origin: latitude, longitude, and north along +Y, which is how the tiles are laid
(X east, Y north, Z up). It enables the extension when it is installed and not enabled, and adds a Sun
light when the scene has none.

The date and the time are then set in *World Properties > Sun Position*. The time is the local time of the
place, with the *UTC Zone* field beside it (and *Daylight Savings*): for a time in UTC, leave UTC Zone at 0.
The button does not guess the time zone.

![World Properties > Sun Position open beside the Église de la Trinité, Paris, above the rose window (EEVEE, the sky lights the scene but is not seen): location from the scene origin, date and time below](/img/sun_position_trinite.jpg)

![The same façade at 9:00 and at 17:00 on 21 June, Cycles in the scan's own colours](/img/sun_trinite_morning_afternoon_color.jpg)

![The same, with a clay material](/img/sun_trinite_morning_afternoon.jpg)

A day of it, frame by frame, is on the [Videos](/guide/videos) page.

The sun is right for the origin. A scene is a few kilometres wide at most, where the sun's direction changes
by less than a hundredth of a degree.

## Precision

Blender keeps the three exact fields (under the *Coordinates* source) in single precision: at longitude 150 the step between two
representable values is about 1.5 x 10^-5 degrees, up to 0.7 m on the ground. The add-on
therefore keeps the exact origin in a scene property (`ogc3dtiles_origin`, three doubles) and
places tiles and cameras from it. It is written whenever the add-on picks an origin (First Tileset, Place,
Place, a local tileset) and whenever you edit a field.

A value typed in a float field is rounded before the add-on sees it. To set an exact origin, use
the **Coordinates** source and paste `latitude, longitude[, height]`, any separator, full
precision. The three fields then show the rounded values and the scene property holds the exact
ones. The scene property only counts while it rounds to the fields, so a .blend saved by an older
version, or a field changed by a driver, falls back to the fields.

## BlenderGIS georeference

[BlenderGIS](https://github.com/domlysz/BlenderGIS) keeps a scene's georeference in custom properties of
the scene: `SRID` (the map projection, such as `EPSG:7856`), `crs x` and `crs y` (where the Blender origin
is in that projection). Other add-ons use the same keys. In that frame Blender units are the projection's
units, +Y is grid north, not true north, and distances are those of the map, not of the ground.

When the scene has these keys, the Scene panel offers **Scene Georeference** in its dropdown, chosen by
default. The lines under it say who set it (*Set by BlenderGIS*, *Set by GeoTools* for a GeoTools CRS project,
which keeps its CRS in the same keys), the rotation and scale applied and the library used. When nothing can
be applied a line says why, in red.

- At Start the scene origin goes to `crs x`, `crs y`, on the ellipsoid: on the ellipsoid: Z is the
  height above the ellipsoid, as everywhere in the add-on.
- Each tileset's Empty gets one transform that takes it into the projection: a rotation about Z (the grid
  convergence, about 1.5° near the edge of a UTM zone), a horizontal scale (the projection's scale factor
  and the height's) and an offset. It is fitted, by least squares, over the tileset's bounding volume, or
  over the 2 km around the origin when the tileset is larger than that (Google, a terrain, a city).
- Tiles keep streaming under the Empty as before; the transform stays. Changing the keys moves the origin
  and restarts the stream there; choosing another source than *Scene Georeference* takes the transform off.
- A move, turn or scale you give the Empty by hand is kept: the add-on only replaces its own transform,
  which it records on the Empty (`ogc3dtiles_georef_fit`).
- Globe Navigation leaves the scene origin where it is meanwhile (it does not re-anchor).

On a synthetic site in GDA2020 / MGA zone 56 at 150.06° E, where the convergence is 1.47°, tile vertices
compared with their map coordinates:

| | 100 m site | 1 km site |
|---|---|---|
| Same origin, no transform | 1.0 m median, 2.3 m max | 10 m median, 19 m max |
| Fitted transform | 0.12 mm median, 0.43 mm max | 8 mm median, 23 mm max |

What is left is Earth curvature: the add-on's flat east-north-up frame falls away from the map by
d² / 2R, so one transform per tileset suits sites of a few km. A transform per tile, and heights above
sea level (GeoScene Z as orthometric, through the EGM96 grid, plus a per-scene offset), are later steps.

The projection maths needs a library:

1. [pyproj](https://pyproj4.github.io/pyproj/), when it is installed in Blender's Python;
2. else BlenderGIS's own reprojection, when that add-on is enabled and can work offline: with GDAL
   installed, or for the projections it computes itself (WGS84 UTM zones `EPSG:326xx` / `327xx` and Web
   Mercator `EPSG:3857`). For any other projection BlenderGIS would ask the MapTiler web service; the
   add-on does not, and says so;
3. else nothing is applied: the tiles are placed as without the keys.

`SRID` takes the forms BlenderGIS reads: `EPSG:nnnn` or another `AUTH:code`, a bare EPSG number, or a
proj4 string. Compound codes such as `EPSG:7856+5711` are refused, as BlenderGIS refuses them, and so are
projections in degrees.

## One scene georeference

The scene has one georeference: BlenderGIS's keys `SRID`, `crs x`, `crs y`, with `latitude` / `longitude`.
GeoTools, BlenderGIS and this add-on all follow it when it is there.

**When the scene has one**, the add-on follows it: *Scene Georeference* is the source by default.

**When it has none**, the add-on writes one as soon as it sets its own origin (First Tileset, Place, Coordinates,
Dataset), all five keys at once, without asking: writing the keys moves nothing in Blender. Other tools
that read the scene's georeference (BlenderGIS, GeoTools) then place their data on the same spot:

- `SRID`: the WGS 84 UTM zone holding the origin, `EPSG:326xx` north of the equator, `EPSG:327xx` south,
  with the grid's exceptions (zone 32 widened over south-west Norway, zones 31, 33, 35 and 37 over
  Svalbard). There is no UTM zone beyond 84° N or 80° S: nothing is written there;
- `crs x` / `crs y`: the origin in that zone;
- `latitude` / `longitude`: the origin.

The *Origin* dropdown keeps the source that set it (a place stays *Place*), a grey line under it reads
*Scene georeference: EPSG:32633*, the scene origin goes to `crs x` / `crs y` on the ellipsoid, and each tileset gets its fitted transform into the zone, as for a BlenderGIS georeference. When a
georeference is replaced, its `SRID` is kept when the new origin lies in that CRS's area of use, else the new
origin's UTM zone is used.

Heights: in this frame Z is the absolute height, taken as the height above the WGS84 ellipsoid until the
vertical datum step. So once the scene has a georeference, tiles sit at their own height (the ground at Z =
its ellipsoidal height, a few hundred metres up in many places), not around Z = 0 as without one, and a height
entered under *Coordinates* or found by a place search is shown but not used for the origin.

A georeference set by anything else (BlenderGIS, GeoTools, keys typed by hand, a GeoTools anchor, or
`latitude` / `longitude` left alone by another tool) is never written over: choosing another origin than
the scene's georeference moves the add-on's origin and leaves the keys as they are, and the Scene panel
says so. The add-on only replaces the georeference it wrote itself, when you move the origin (which asks
first, see below). It never writes `latitude` / `longitude` without `SRID`, `crs x` and `crs y`: that half
reference makes BlenderGIS mark the scene broken. The computation needs pyproj, or BlenderGIS
enabled (its own maths covers WGS 84 UTM). With neither, nothing is written, and the Scene panel says why.

### Asked first

Moving the origin moves things relative to the Earth. So when streamed tiles are on screen, other objects
are in the scene (a camera, a light and Blender's untouched startup cube do not count), or the scene already
has a georeference, these ask first:

- **Scene Georeference** and **First Tileset**, when they would move the origin;
- a place picked under **Place**;
- coordinates pasted under **Coordinates** and a dataset picked under **Dataset**: what you enter waits
  under **Move Origin Here…**, right under the dropdown (the × next to it forgets it);
- **Start**, when it would move the origin the add-on already wrote as the scene's georeference.

Choosing *Place*, *Coordinates* or *Dataset* moves nothing by itself, so it
does not ask; the place, coordinates or dataset does. The dialog says how far
the origin moves on the Earth, for example:

> The scene origin moves 43 km on the Earth.
> Objects keep their Blender coordinates, so existing models move by the same distance relative to the Earth.
> Streamed tiles reload at the new origin.
> The scene's georeference is written in EPSG:32632.
> Other tools that use the scene's georeference will follow it, so data they placed before, and tilesets
> published from this scene, may no longer line up.

A first origin never asks: nothing moves from anywhere, and writing the georeference with it moves nothing
either. In an empty scene with no georeference nothing is at stake, and nothing asks. A script calling the
operators gets no dialog: there, the georeference the add-on wrote is not replaced (the Scene panel says so),
unless the operator is called with `confirmed=True`.

## GeoTools anchor

A GeoTools project in *Anchor* placement keeps its place as an anchor latitude, longitude and ellipsoidal
height (`scene.geotools`), and writes no GeoScene keys. When the scene has no keys and such an anchor, Scene
Origin offers it as **Scene Georeference** (the line under it: *Set by GeoTools
(GeoTools anchor point)*): the scene origin goes to the anchor. Its heading and scene offset are not applied
(the details say so when they are not zero), and nothing is
written to the scene. This is a stopgap while GeoTools still has Anchor projects; it counts as a georeference
already there, so the add-on asks before writing one.

## Search a place

![Search for a Place: origin on the Basilica di San Pietro (ground 62 m + geoid 48 m), WGS84 globe with OpenStreetMap](/img/place_search.jpg)

Choose **Place** in the *Origin* dropdown, type a place and press Enter: the results show under the field.
Pick one and the origin moves there, a running stream restarts around it, and the results close, the field
keeping the name of the place. It is the quickest way to look at a spot of a
worldwide tileset: Google Photorealistic 3D Tiles, or the WGS84 globe with imagery.

The origin is put on the ground, so the ground sits near z = 0.

## Dataset

A tileset that gathers other tilesets gives each of them a named Empty (cesium-native backend). Click
**Dataset** in the dropdown, then the field: it lists the datasets loaded so far in this session, and typing
filters them. Pick one and the origin goes to its centre, at its height plus the Empty's Location Z; a
running stream restarts there. A dataset far from the
view has not loaded yet, so it is not in the list until you have been near it.

Each tileset streamed in the session is listed too, under its name in the tileset list, with its root's
centre: a plain tileset can be picked the same way, and the view then frames it from three times its
radius (1.5 km for a dataset).

## Terrain tiles and geoid grid

The add-on preferences list a *Terrain tiles* address and a *Geoid grid* address. Both are only used
by the *Place* source:

- the **terrain tiles** give the height of the ground at the place found, above sea level;
- the **geoid grid** converts that height above sea level into the height above the ellipsoid, which
  is what 3D Tiles use.

The geoid is not applied to any tileset: each is shown where it says it is. Which sources count heights
from the ellipsoid and which from sea level is on
[Heights and colors between tilesets](/features/height-references#height-references).

They are not terrain to display. To show terrain, add a *Quantized-mesh terrain* or a Cesium ion
entry: see [Raster overlays](/features/raster-overlays).

## Details

- Places come from [Photon](https://photon.komoot.io), which searches OpenStreetMap. Only the text you
  type is sent to it. Its public instance answers "503 Service Temporarily Unavailable" now and then: the
  add-on asks it a second time, then asks [Nominatim](https://nominatim.openstreetmap.org), OpenStreetMap's
  own search, and the status line says so (`6 place(s), from Nominatim (Photon did not answer)`). Nominatim
  gives each place in its local name only.
- The ground height comes from an elevation tile (by default the AWS open-data Terrain Tiles), plus
  the EGM96 geoid height, which turns a height above sea level into the height above the ellipsoid
  that 3D Tiles use. The geoid grid is a 2 MB file, downloaded once into the cache.
- The four addresses are in the add-on preferences; a self-hosted Photon works the same, and an empty
  *Fallback Geocoder* turns the fallback off.
