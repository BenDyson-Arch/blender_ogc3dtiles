---
title: "Libraries and local files"
description: "Local and network tilesets, the disk cache, tileset libraries, copying a tileset into the project"
---

## Local files and network shares

The URL field of an entry takes any of:

- a URL;
- a plain path: `C:\data\site\tileset.json`, `\\nas\share\site\tileset.json`;
- a path relative to the .blend: `//tilesets/site/tileset.json`.

The folder button next to the field opens Blender's file browser; type `\\server\share` in its path
field to reach a share. With *Relative Path* ticked it stores a path relative to the .blend.

With *Cache files on network shares* ticked in the add-on preferences (off by default), files on a
network share go through the [disk cache](#disk-cache): the add-on checks each file's date and size
and reads it from the share again only when it changed, so revisiting a tileset on a slow NAS is
fast. Files on a local disk are always read directly. For heavy use, copy the tileset into the project
(below).

A drive letter mapped to a share (`Z:`) is stored as the share itself, whether the path was browsed to,
typed or pasted, so the entry also works on a computer that maps the share to another letter. *Mapped drives as UNC* in the preferences turns that
off.

## Disk cache

Downloads are kept in a cache on disk, so coming back to a place is fast. The add-on preferences
hold:

- **Cache folder**: by default `%LOCALAPPDATA%\blender_ogc3dtiles\cache`. Keep it on a local disk.
- **Cache size cap** (GB): the least recently used downloads are dropped when the first stream of a
  session starts, or with the brush button.

What to expect:

- A download is kept only when its server allows caching.
- Google Photorealistic 3D Tiles use addresses that change with every session, so they are downloaded
  again in a new session.
- The cache holds what was downloaded (tilesets, tiles, imagery), not Blender meshes.

## Tileset libraries

A library is a JSON file listing tilesets ready to stream, with their URLs and keys. Keep a personal
one, share a team one on the NAS: the preferences take several files, separated by `;`.

- The **bookmark button** under the tileset list adds an entry from a library, through a search box.
  It can show only meshes, point clouds, splats or voxels, or only the tilesets of tilesets (*3dtiled Aggregate*).
- With no library file chosen yet, the bookmark button and *Save to library* open a small message
  with a button to the add-on preferences, where the file is picked or created.
- **Save to library**, the bookmark button at the end of the entry's URL row, writes the selected entry under its name: URL, type, ion id and token, SSE, its
  overlays and their keys. An entry of the same name is replaced.
- **Edit ... in a text editor**, in the preferences, opens a library file in the program your system
  opens `.json` files with.

A .blend keeps the URL of an entry once added, so it still opens if the library changes.

The picker also lists a few public entries that need no library file, after yours: the *Demo samples* below,
and the open-data and photomesh [3dtiled aggregate sets](/features/several-tilesets#a-3dtiled-aggregate-set).

### Demo samples

One public tileset of each kind the add-on streams, under *Demo samples* in the picker. None needs a key or
a token, and each is published under a licence that allows reuse with attribution: the credit to give is in
the entry's notes, with a link to the licence. The one exception is Google's, last in the list: its URL ends
in `key=YOUR_API_KEY`, to replace with your own Map Tiles API key. Until you do, Start stops with *Replace
YOUR_API_KEY in the URL with your Map Tiles API key* and sends no request.

| Name | Type | Publisher | Licence |
| --- | --- | --- | --- |
| Brandenburg photomeshes (25 towns) | City photomeshes, a tileset of tilesets | LGB Brandenburg | [dl-de/by-2-0](https://www.govdata.de/dl-de/by-2-0) |
| Helsinki photomesh 2024 | City photomesh | City of Helsinki | [CC BY 4.0](https://hel.fi/3d) |
| Spain urban cores, PNOA 3D | Large-area textured mesh, 3D Tiles 1.1 | IGN España | [CC BY 4.0](https://www.ign.es/web/politica-datos) |
| 3D BAG buildings LoD2.2 | 3D buildings, untextured, with attributes | 3D geoinformation (TU Delft), 3DGI | [CC BY 4.0](https://docs.3dbag.nl/en/copyright/) |
| Temple of Bel, Palmyra | Heritage scan, Potree 2 point cloud streamed by 3dtiled | Open Heritage 3D | [CC BY 4.0](https://openheritage3d.org) |
| Dublin city LiDAR 2015 | Aerial LiDAR, COPC streamed by 3dtiled (implicit octree) | NYU | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| Tokyo Chiyoda colour point cloud | Aerial LiDAR in colour (pnts, Draco), through 3dtiled's proxy | Tokyo Metropolitan Government | [CC BY 4.0](https://www.geospatial.jp/ckan/dataset/tokyopc-23ku-2024) |
| Tower Gaussian splats | Gaussian splats (KHR_gaussian_splatting, SPZ) | CesiumJS sample data | [Apache-2.0](https://github.com/CesiumGS/cesium/blob/main/LICENSE.md) |
| Instanced boxes, i3dm | Instanced tileset (i3dm) | CesiumJS sample data | [Apache-2.0](https://github.com/CesiumGS/cesium/blob/main/LICENSE.md) |
| GeoTOP Amsterdam voxels | Voxels (implicit octree) | Bedrock, from TNO's GeoTOP | [CC0 1.0](https://data.overheid.nl/dataset/36979-bro-geotop--gtm-) |
| Google Photorealistic 3D Tiles | Photorealistic mesh of the world, your key | Google | [Map Tiles API policies](https://developers.google.com/maps/documentation/tile/policies) |

The two clouds 3dtiled converts carry no CRS of their own, so their URLs say where they are. Dublin's COPC file
has no WKT: it is in the Irish Grid, and `&crs=EPSG:29902` tells 3dtiled (as its own Flai set does). The Palmyra
scan is a Potree octree in a local frame (an empty `projection`): `&lon=&lat=` puts it at the temple, as
3dtiled's Open Heritage set does, but not turned to match imagery, and at height 0. The Tokyo bucket answers
only the Tokyo viewer, so the entry reads it through 3dtiled's `/proxy`. The Cesium samples are read from a
tagged CesiumJS release on GitHub, so they do not change.

Brandenburg and Spain show nothing from far away, since their root tiles are empty parents: set the scene
origin on a town first (Search, or a Custom origin), for example Blankenfelde-Mahlow (52.3334, 13.4271) or
Almería (36.8388, -2.4611). An entry cannot carry a starting view.

The ten that need no key load in Blender 5.3; a view of one completes in 0.3 s to 10 s.

<details>
<summary>Load timings</summary>

Headless Blender 5.3.0 (`blender -b`, the camera as the view, default Max SSE), cesium-native backend, an empty
disk cache for each run, 7 December 2026 (Palmyra, Dublin and Tokyo measured again with their new URLs the same day). Three runs each: median, then the range. *View complete*: until
nothing is left to load for the view, redraw not included. The camera frames what the first tiles cover (up to
50 km away); for Brandenburg and Spain it is 400 m from one town (Blankenfelde-Mahlow, Almería), since from far
away only empty parent tiles show.

| Name | First tile | View complete | Tiles |
| --- | --- | --- | --- |
| Brandenburg photomeshes | 0.7 s | 5.7 s (5.1 to 6.3) | 234 |
| Helsinki photomesh 2024 | 1.1 s | 7.7 s (7.5 to 8.1) | 254 |
| Spain urban cores, PNOA 3D | 1.1 s | 5.1 s (2.6 to 5.1) | 162 |
| 3D BAG buildings LoD2.2 | 1.0 s | 9.8 s (9.1 to 12.3) | 194 |
| Temple of Bel, Palmyra | 2.6 s | 2.8 s (2.4 to 2.9) | 5 |
| Dublin city LiDAR 2015 | 0.8 s | 2.0 s (2.0 to 2.3) | 25 |
| Tokyo Chiyoda colour point cloud | 4.5 s | 9.2 s (9.0 to 11.5) | 87 |
| Tower Gaussian splats | 0.8 s | 0.8 s (0.8 to 1.0) | 1 |
| Instanced boxes, i3dm | 0.3 s | 0.3 s (0.3 to 1.0) | 1 |
| GeoTOP Amsterdam voxels | 1.0 s | 3.1 s (3.0 to 5.9) | 73 |

The Yamanashi cloud this list had first (pnts, 34 x 54 km) took 62 s (19 to over 240) for about 3,200 tiles
seen whole; Tokyo's Chiyoda ward replaced it. Google's entry is not timed: it needs a key.

</details>


A library can also hold raster overlay presets, in an `overlays` list next to `tilesets`. They show
in the list the bookmark button of the overlays opens, with a search box: that is the place for overlays that need a key.

```json
{
  "version": 1,
  "tilesets": [
    {"name": "My site", "kind": "TILESET", "url": "https://example.com/site/tileset.json",
     "group": "Sites", "content": "MESH"}
  ],
  "overlays": [
    {"name": "Google satellite", "kind": "GOOGLE", "key": "YOUR_KEY", "layer": "satellite"}
  ]
}
```

## Copy into project

*Copy Tileset into Project* downloads the selected tileset, as files, into a folder, by default
`//tilesets/<name>` next to the .blend. Without a crop that is the whole tileset, every level of detail,
which is why it is no longer a button of the panel: find it in the operator search (F3). To keep what is on
screen in the .blend, use [Freeze](/features/rendering#freeze-and-export) instead.

- **Crop** to the bounding box of an object. A flat object crops its footprint at any height.
- **Finest error** stops at a level of detail, given as a geometric error in metres.
- A second run resumes and skips the files already there.
- **Stream the copy** points the entry at the copy when it is done.

Keys and share-link tokens are never written into the copy. Cesium ion assets work. Google tiles
work too, but Google's terms forbid storing them offline: keep such copies to tests.

## Details

- cesium-native reads local files through `file:` URLs: `file:///C:/x/tileset.json`, and
  `file:////nas/share/x/tileset.json` with four slashes for a share. Plain paths are converted when
  the stream starts.
- The cache is cesium-native's sqlite cache of HTTP responses. A response is stored when it carries
  `Cache-Control: max-age`, a future `Expires`, or an `ETag` / `Last-Modified`. curl's `file:`
  responses carry none of these, so the add-on serves files on a share itself, with an `ETag` made of
  the modification time and size; the cache asks again with it each time, and an unchanged file is
  not read. The binding keeps at
  most 4096 responses. sqlite locking over SMB is unreliable, and the cache keys include share-link
  tokens: two more reasons to keep it local.
- A library file is re-read just before *Save to library* writes it, and replaced atomically.
- A copy follows external tilesets. Implicit tilesets (quadtree or octree) are written as explicit
  ones; S2 volumes and subtree metadata are not supported. The copy's `export.json` records only the
  scheme, host and file name of the source.
