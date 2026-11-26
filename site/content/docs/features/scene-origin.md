---
title: "Scene origin"
description: "Where the Blender origin sits on the globe, and how to move it to a place by name"
---

3D Tiles are positioned on the globe; Blender works best near its own origin. The **Scene Origin**
panel says which point of the globe the Blender origin stands on. Every tileset shares it, with X to
the east, Y to the north, Z up, in metres.

| Mode | The origin is |
|---|---|
| **Auto** | The centre of the first tileset of the list that is ticked, visible (its eye in the list) and has a place. A tileset further down, a hidden one and a global one (Google, a terrain layer, the bare globe) wait up to 10 s for those before them to say where they are. A later Start keeps it when the new tileset is within *Reuse within* km of it (10 km by default); otherwise the scene is re-centred. |
| **Keep current** | Never moved once set. |
| **Custom** | The latitude, longitude and height you type. |
| **Search place** | A place found by name. |
| **Dataset** | The centre of a dataset of a [tileset of tilesets](/features/several-tilesets#a-tileset-of-tilesets), picked by name. |

The origin is saved in the .blend. *Reset Origin* forgets it.

![Google Photorealistic 3D Tiles in Cycles, the scene origin on Notre-Dame de Paris](/img/origin_notre_dame.jpg)

![Origin on Tokyo Tower](/img/origin_tokyo.jpg)

![Origin on the Colosseum](/img/origin_colosseum.jpg)

![Origin on the Grand Canyon, from Yavapai Point](/img/origin_grand_canyon.jpg)

## Precision

Blender keeps the three fields in single precision: at longitude 150 the step between two
representable values is about 1.5 x 10^-5 degrees, up to 0.7 m on the ground. The add-on
therefore keeps the exact origin in a scene property (`ogc3dtiles_origin`, three doubles) and
places tiles and cameras from it. It is written whenever the add-on picks an origin (Auto, Search
place, a local tileset, a [BlenderGIS georeference](#blendergis-georeference)) and whenever you edit a
field.

A value typed in a float field is rounded before the add-on sees it. To set an exact origin, use
the **Paste** field under the three: `latitude, longitude[, height]`, any separator, full
precision. The three fields then show the rounded values and the scene property holds the exact
ones. The scene property only counts while it rounds to the fields, so a .blend saved by an older
version, or a field changed by a driver, falls back to the fields.

## BlenderGIS georeference

[BlenderGIS](https://github.com/domlysz/BlenderGIS) keeps a scene's georeference in custom properties of
the scene: `SRID` (the map projection, such as `EPSG:7856`), `crs x` and `crs y` (where the Blender origin
is in that projection). Other add-ons use the same keys. In that frame Blender units are the projection's
units, +Y is grid north, not true north, and distances are those of the map, not of the ground.

When the scene has these keys, Scene Origin shows **Use Scene Georeference (BlenderGIS)**, ticked by
default, and one line saying what it does: the SRID, the rotation and scale applied, and the library used,
or why nothing is applied.

- At Start the scene origin goes to `crs x`, `crs y`, whatever the mode, on the ellipsoid: Z is the
  height above the ellipsoid, as everywhere in the add-on.
- Each tileset's Empty gets one transform that takes it into the projection: a rotation about Z (the grid
  convergence, about 1.5° near the edge of a UTM zone), a horizontal scale (the projection's scale factor
  and the height's) and an offset. It is fitted, by least squares, over the tileset's bounding volume, or
  over the 2 km around the origin when the tileset is larger than that (Google, a terrain, a city).
- Tiles keep streaming under the Empty as before; the transform stays. Changing the keys moves the origin
  and restarts the stream there; unticking the box takes the transform off.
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

The other way round, when the scene has no `SRID`, `crs x` or `crs y`, every origin the add-on sets is
also written as `latitude` and `longitude`, so other tools know where the scene is. BlenderGIS shows such a
scene as georeferenced in part (no projection yet); choosing a projection in its GeoScene panel computes
`crs x` and `crs y` from them.

## Search a place

![Search place: origin on the Basilica di San Pietro (ground 62 m + geoid 48 m), WGS84 globe with OpenStreetMap](/img/place_search.jpg)

Set the mode to *Search place*, type a place, press Enter and pick one of the results. The origin
moves there and a running stream restarts around it. It is the quickest way to look at a spot of a
worldwide tileset: Google Photorealistic 3D Tiles, or the WGS84 globe with imagery.

The origin is put on the ground, so the ground sits near z = 0.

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
