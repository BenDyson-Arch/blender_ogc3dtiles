---
title: "Scene origin"
description: "Where the Blender origin sits on the globe, and how to move it to a place by name"
---

3D Tiles are positioned on the globe; Blender works best near its own origin. The **Scene Origin**
panel says which point of the globe the Blender origin stands on. Every tileset shares it, with X to
the east, Y to the north, Z up, in metres.

| Mode | The origin is |
|---|---|
| **Auto** | The centre of the first tileset of the list that is ticked, visible (its eye in the list) and has a place. A tileset further down, a hidden one and a global one (Google, a terrain layer, the bare globe) wait up to 10 s for those before them to say where they are. A later Start keeps it when the new tileset is within *Reuse within* km of it (10 km by default; the field is in the Globe Navigation section while Globe Navigation is on); otherwise the scene is re-centred. |
| **Custom** | The latitude, longitude and height you type. The fields hold the current origin, so switching from Auto keeps it where it is. |
| **Search place** | A place found by name. |
| **Dataset** | The centre of a dataset of a [tileset of tilesets](/features/several-tilesets#a-tileset-of-tilesets), picked by name. |

The origin is saved in the .blend. *Reset Origin* forgets it.

**Origin at 3D Cursor** puts the origin where the 3D cursor is: its position becomes the latitude, longitude
and ellipsoid height of the *Custom* fields, the cursor goes back to 0 and the view keeps looking at the same
place. A running stream restarts there. Place the cursor on a tile with Shift+Right-click, for instance to
render a spot far from the first origin without the precision loss of large coordinates.

![Google Photorealistic 3D Tiles in Cycles, the scene origin on Notre-Dame de Paris](/img/origin_notre_dame.jpg)

![Origin on Tokyo Tower](/img/origin_tokyo.jpg)

![Origin on the Colosseum](/img/origin_colosseum.jpg)

![Origin on the Grand Canyon, from Yavapai Point](/img/origin_grand_canyon.jpg)

## The sun of a date and a time

Blender's own [Sun Position](https://extensions.blender.org/add-ons/sun-position/) extension places a Sun
light from a latitude, a longitude, a date and a time. **Origin to Sun Position**, at the bottom of the
panel, gives it the scene origin: latitude, longitude, and north along +Y, which is how the tiles are laid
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

Blender keeps the three fields in single precision: at longitude 150 the step between two
representable values is about 1.5 x 10^-5 degrees, up to 0.7 m on the ground. The add-on
therefore keeps the exact origin in a scene property (`ogc3dtiles_origin`, three doubles) and
places tiles and cameras from it. It is written whenever the add-on picks an origin (Auto, Search
place, a local tileset) and whenever you edit a field.

A value typed in a float field is rounded before the add-on sees it. To set an exact origin, use
the **Paste** field under the three: `latitude, longitude[, height]`, any separator, full
precision. The three fields then show the rounded values and the scene property holds the exact
ones. The scene property only counts while it rounds to the fields, so a .blend saved by an older
version, or a field changed by a driver, falls back to the fields.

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
running stream restarts there. A dataset far from the
view has not loaded yet, so it is not in the list until you have been near it.

Each tileset streamed in the session is listed too, under its name in the tileset list, with its root's
centre: a plain tileset can be picked the same way, and the view then frames it from three times its
radius (1.5 km for a dataset).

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
  type is sent to it. Its public instance answers "503 Service Temporarily Unavailable" now and then: the
  add-on asks it a second time, then asks [Nominatim](https://nominatim.openstreetmap.org), OpenStreetMap's
  own search, and the status line says so (`6 place(s), from Nominatim (Photon did not answer)`). Nominatim
  gives each place in its local name only.
- The ground height comes from an elevation tile (by default the AWS open-data Terrain Tiles), plus
  the EGM96 geoid height, which turns a height above sea level into the height above the ellipsoid
  that 3D Tiles use. The geoid grid is a 2 MB file, downloaded once into the cache.
- The four addresses are in the add-on preferences; a self-hosted Photon works the same, and an empty
  *Fallback Geocoder* turns the fallback off.
