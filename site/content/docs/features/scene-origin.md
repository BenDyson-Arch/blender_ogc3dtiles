---
title: "Scene origin"
description: "Where the Blender origin sits on the globe, and how to move it to a place by name"
---

3D Tiles are positioned on the globe; Blender works best near its own origin. The **Location**
panel, first in the 3D Tiles tab, says in one line which point of the globe the Blender origin stands on:
*EPSG:7856 · BlenderGIS*, *EPSG:32633 · from this add-on*, *Centred on the first tileset*, a place name, or
the origin itself (in the scene's CRS when it has one, else latitude and longitude). Hover it for the details.
Every tileset shares the origin, with X to the east, Y to the north, Z up, in metres.

The scene has [one georeference](#one-scene-georeference), shared with other tools: when it has one, the
add-on follows it; when it has none, the origin the add-on picks becomes it.

**Change…** opens one choice:

| Choice | The origin is |
|---|---|
| **Use Scene Georeference** | The georeference the scene has: [BlenderGIS's keys](#blendergis-georeference), a GeoTools CRS project (the same keys), one this add-on wrote, or a [GeoTools anchor](#geotools-anchor). Shown, and chosen by default, whenever one is found. Nothing is written to it while it is followed; a *Details* fold says where it comes from. |
| **Centre on First Tileset** | The centre of the first tileset of the list that is ticked, visible (its eye in the list) and has a place. A tileset further down, a hidden one and a global one (Google, a terrain layer, the bare globe) wait up to 10 s for those before them to say where they are. A later Start keeps it when the new tileset is within *Keep Within (km)* of it (10 km by default); otherwise the scene is re-centred. |
| **Search for a Place** | A place found by name; until one is picked, the first tileset centres it. |
| **Enter Coordinates** | What you paste or type, in latitude / longitude or in a projected CRS (below). The fields hold the current origin, so switching from Centre on First Tileset keeps it where it is. |

Centre on First Tileset, Search for a Place, Enter Coordinates and Origin at a Dataset set the add-on's own
origin; it then becomes the scene's georeference (see below), and Location shows *Use Scene Georeference*.

Under *More*: **Origin at a Dataset** (the centre of a
dataset of a [tileset of tilesets](/features/several-tilesets#a-tileset-of-tilesets), picked by name),
**Show As** (latitude / longitude, the scene's CRS, or another EPSG code: display only), **Reset Origin**,
and the 3D cursor's latitude, longitude and height.

The choice is stored as before, so older files keep their origin: the first four are the *Auto*,
*Search place*, *Custom* modes and the *Use Scene Georeference* box; *Dataset* is under *More*. A scene saved
on *Keep current* (gone: Enter Coordinates does the same) comes back without a mode: pick one.

## Enter Coordinates

**In** picks what you type: latitude / longitude (WGS84), the scene's CRS (BlenderGIS's `SRID`, or a GeoTools
project's CRS; latitude / longitude when it has none), or another CRS as an EPSG code. The paste field takes
the whole origin at once, at full precision:

- latitude / longitude: `-27.4698, 153.0251`, `27.4698° S, 153.0251° E`, `S 27.4698 E 153.0251`,
  `27°28′11″S 153°01′30″E`, with an optional height. Any minus sign works (U+2212 and the dashes too), N / S /
  E / W go before or after each number, and the letters can put the longitude first. A minus sign *and* S,
  two latitudes, 60 minutes or more, or minutes without degrees are refused with the reason, rather than
  guessed;
- a CRS: `easting, northing[, height]`, converted to latitude / longitude with pyproj, or with BlenderGIS's
  own maths for WGS84 UTM and Web Mercator when pyproj is missing (never its web service). Without either,
  only latitude / longitude can be entered, and a line says a CRS needs pyproj.

*Exact Values* has the fields one by one, at full precision: latitude and longitude, or easting and northing,
and the height. Heights are metres above the WGS84 ellipsoid; the vertical datum is a later step. The CRS of
*In* is only a way to enter the origin: the scene's georeference is written in the scene's CRS or a UTM zone
(below), never in the one typed here. When something is at stake, what you enter waits under **Move Origin
Here…**, which asks first (below).

The origin is saved in the .blend. *Reset Origin* forgets it.

![Google Photorealistic 3D Tiles in Cycles, the scene origin on Notre-Dame de Paris](/img/origin_notre_dame.jpg)

![Origin on Tokyo Tower](/img/origin_tokyo.jpg)

![Origin on the Colosseum](/img/origin_colosseum.jpg)

![Origin on the Grand Canyon, from Yavapai Point](/img/origin_grand_canyon.jpg)

## GeoTools anchor

A GeoTools project in *Anchor* placement keeps its place as an anchor latitude, longitude and ellipsoidal
height (`scene.geotools`), and writes no GeoScene keys. When the scene has no keys and such an anchor, Location
offers it as **Use Scene Georeference** (*GeoTools anchor · lat, lon*): the scene origin goes to the anchor.
Its heading and scene offset are not applied (the Details say so when they are not zero), and nothing is
written to the scene. This is a stopgap while GeoTools still has Anchor projects; it counts as a georeference
already there, so another choice asks before writing one.
## The sun of a date and a time

Blender's own [Sun Position](https://extensions.blender.org/add-ons/sun-position/) extension places a Sun
light from a latitude, a longitude, a date and a time. **Origin to Sun Position**, under Location > *More*, gives
it the scene origin: latitude, longitude, and north along +Y, which is how the tiles are laid
(X east, Y north, Z up). It enables the extension when it is installed and not enabled, and adds a Sun
light when the scene has none.

The date and the time are then set in *World Properties > Sun Position*. The time is the local time of the
place, with the *UTC Zone* field beside it (and *Daylight Savings*): for a time in UTC, leave UTC Zone at 0.
The button does not guess the time zone.

The sun is right for the origin. A scene is a few kilometres wide at most, where the sun's direction changes
by less than a hundredth of a degree.

## Precision

Blender keeps the three fields in single precision: at longitude 150 the step between two
representable values is about 1.5 x 10^-5 degrees, up to 0.7 m on the ground. The add-on
therefore keeps the exact origin in a scene property (`ogc3dtiles_origin`, three doubles) and
places tiles and cameras from it. It is written whenever the add-on picks an origin (Centre on First Tileset, Search for a Place, a
local tileset, a [scene georeference](#blendergis-georeference)) and whenever you edit a field.

A value typed in a float field is rounded before the add-on sees it. To set an exact origin, use
the paste field of *Enter Coordinates* (above), at full precision. The three fields then show the rounded values and the scene property holds the exact
ones. The scene property only counts while it rounds to the fields, so a .blend saved by an older
version, or a field changed by a driver, falls back to the fields.

## BlenderGIS georeference

[BlenderGIS](https://github.com/domlysz/BlenderGIS) keeps a scene's georeference in custom properties of
the scene: `SRID` (the map projection, such as `EPSG:7856`), `crs x` and `crs y` (where the Blender origin
is in that projection). Other add-ons use the same keys. In that frame Blender units are the projection's
units, +Y is grid north, not true north, and distances are those of the map, not of the ground.

When the scene has these keys, Location offers **Use Scene Georeference**, chosen by default, and says
*EPSG:7856 · BlenderGIS* (or *EPSG:… · GeoTools* for a GeoTools CRS project, which keeps its CRS in the same
keys). The rotation and scale applied and the library used are in the line's tooltip and in *Details*, and
when nothing can be applied the line says why, in red.

- At Start the scene origin goes to `crs x`, `crs y`, whatever the mode, on the ellipsoid: Z is the
  height above the ellipsoid, as everywhere in the add-on.
- Each tileset's Empty gets one transform that takes it into the projection: a rotation about Z (the grid
  convergence, about 1.5° near the edge of a UTM zone), a horizontal scale (the projection's scale factor
  and the height's) and an offset. It is fitted, by least squares, over the tileset's bounding volume, or
  over the 2 km around the origin when the tileset is larger than that (Google, a terrain, a city).
- Tiles keep streaming under the Empty as before; the transform stays. Changing the keys moves the origin
  and restarts the stream there; another choice in Location takes the transform off.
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

**When the scene has one**, Location follows it: *Use Scene Georeference* is chosen by default, nothing to
tick.

**When it has none and the add-on sets its own origin** (Centre on First Tileset, Search for a Place, Enter
Coordinates, Origin at a Dataset), the add-on writes a full one, all five keys at once:

- `SRID`: the WGS 84 UTM zone holding the origin, `EPSG:326xx` north of the equator, `EPSG:327xx` south,
  with the grid's exceptions (zone 32 widened over south-west Norway, zones 31, 33, 35 and 37 over
  Svalbard). There is no UTM zone beyond 84° N or 80° S: nothing is written there;
- `crs x` / `crs y`: the origin in that zone;
- `latitude` / `longitude`: the origin.

The summary then reads *EPSG:32633 · from this add-on*, the scene origin goes to `crs x` / `crs y` on the
ellipsoid, and each tileset gets its fitted transform into the zone, as for a BlenderGIS georeference. When a
georeference is replaced, its `SRID` is kept when the new origin lies in that CRS's area of use, else the new
origin's UTM zone is used.

Heights: in this frame Z is the absolute height, taken as the height above the WGS84 ellipsoid until the
vertical datum step. So once the scene has a georeference, tiles sit at their own height (the ground at Z =
its ellipsoidal height, a few hundred metres up in many places), not around Z = 0 as without one, and a height
typed in *Enter Coordinates* or found by a place search is shown but not used for the origin.

The add-on never writes `latitude` / `longitude` without `SRID`, `crs x` and `crs y`: that half reference
makes BlenderGIS mark the scene broken. Versions up to 0.6.9-preview.10 wrote it; such a scene counts as
having keys already, so the add-on asks before completing them. The computation needs pyproj, or BlenderGIS
enabled (its own maths covers WGS 84 UTM). With neither, nothing is written, and Location's details say why.

### Asked first

Moving the origin, or writing over a georeference, moves things relative to the Earth. So when streamed
tiles are on screen, other objects are in the scene (a camera, a light and Blender's untouched startup cube
do not count), or the scene already has a georeference, these ask first:

- **Use Scene Georeference** and **Centre on First Tileset** in Location;
- a place picked in **Search for a Place**;
- **Enter Coordinates** and **Origin at a Dataset**: what you enter waits under **Move Origin Here…** (the ×
  next to it forgets it);
- **Start**, when it would write a georeference.

Search for a Place, Enter Coordinates and Origin at a Dataset move nothing by
themselves, so choosing them does not ask; the place, coordinates or dataset does. The dialog says how far
the origin moves on the Earth, for example:

> The scene origin moves 43 km on the Earth.
> Objects keep their Blender coordinates, so existing models move by the same distance relative to the Earth.
> Streamed tiles reload at the new origin.
> The scene's georeference is written in EPSG:32632.
> Other tools that use the scene's georeference will follow it, so data they placed before, and tilesets
> published from this scene, may no longer line up.

In an empty scene with no georeference nothing is at stake, and nothing asks. A script calling the operators
gets no dialog: there, a georeference already in the scene, or one in a scene with other objects, is not
written (Location's details say so), unless the operator is called with `confirmed=True`.

## Search a place

![Search place: origin on the Basilica di San Pietro (ground 62 m + geoid 48 m), WGS84 globe with OpenStreetMap](/img/place_search.jpg)

Set the mode to *Search place*, type a place, press Enter and pick one of the results. The origin
moves there and a running stream restarts around it. It is the quickest way to look at a spot of a
worldwide tileset: Google Photorealistic 3D Tiles, or the WGS84 globe with imagery.

Without a scene georeference the origin is put on the ground, so the ground sits near z = 0. When the add-on
writes the place as the scene's georeference (above), Z is the ellipsoidal height and the ground sits at its
own height; the view is pointed there.

## Dataset

A tileset that gathers other tilesets gives each of them a named Empty (cesium-native backend). Set the
mode to *Dataset* and click the field: it lists the datasets loaded so far in this session, and typing
filters them. Pick one and the origin goes to its centre, at its height plus the Empty's Location Z; a
running stream restarts there. A dataset far from the view has not loaded yet, so it is not in the list
until you have been near it.

## Terrain tiles and geoid grid

The add-on preferences list a *Terrain tiles* address and a *Geoid grid* address. Both are only used
by *Search place*:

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
  type is sent to it.
- The ground height comes from an elevation tile (by default the AWS open-data Terrain Tiles), plus
  the EGM96 geoid height, which turns a height above sea level into the height above the ellipsoid
  that 3D Tiles use. The geoid grid is a 2 MB file, downloaded once into the cache.
- The three addresses are in the add-on preferences; a self-hosted Photon works the same.
