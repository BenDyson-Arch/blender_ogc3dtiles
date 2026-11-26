---
title: "The sidebar"
description: "Every panel of the 3D Tiles tab, top to bottom"
---

Each section is a panel of its own: boxed, collapsible, and re-orderable with the drag handle in its
header. Blender remembers the order and which ones are folded. Only what gets tiles on screen is open
at first; the rest is folded, and what depends on your computer is in the add-on preferences.

![The sidebar in three columns](/img/sidebar.jpg)

| Panel | Open | What is in it |
|---|---|---|
| **OGC 3D Tiles** | yes | Status, Start / Stop, Freeze, Clear (all tiles), **Max SSE**. The gear in its header opens the add-on preferences. |
| &nbsp;&nbsp;Stream For | no | Which view selects the tiles: the 3D viewport, the scene camera, a chosen camera or the cameras of a collection. The header shows the current choice. |
| **Tilesets** | yes | The tileset list, and the selected tileset's type and URL. |
| &nbsp;&nbsp;Tileset Options | no | Its own **Tileset Max SSE**, **Save to Library**, **Match Height to Terrain**; *Advanced* holds its token override. |
| &nbsp;&nbsp;Raster Overlays | no | Imagery draped on the tileset (cesium-native). |
| &nbsp;&nbsp;Dataset Markers | no | An Empty and a dot per dataset of a tileset of tilesets. Shown only for such a tileset. |
| &nbsp;&nbsp;Clipping | no | Clip volumes, and **Clip to Viewport Region (Alt+B)**, which applies to all tilesets. |
| &nbsp;&nbsp;Color Correction | no | Gamma, gain, exposure, **Match Colors**. |
| &nbsp;&nbsp;Terrain Blending (Beta) | no | On background tilesets, with the beta preference on. |
| **Scene Origin** | yes | Where the Blender origin sits on the globe. The latitude, longitude and height fields show in *Custom* mode; the other modes show the origin on one line. |
| &nbsp;&nbsp;Globe Navigation (Beta) | no | Moving around a whole planet. |
| **Nodes: Geometry** | no | Shared geometry nodes; point display and radius (shown once point tiles are loaded, or before any tile is). |
| **Nodes: Material** | no | Shared shader nodes and looks, back faces, a tile's own material. |
| **Nodes: Metadata** | no | Read feature metadata, colour tiles by a property, voxel display. |
| **Nodes: Compositing** | no | Beauty compositor nodes with their sliders. |
| **Render** | no | Converged animation and its wait times. |
| **Advanced** | no | Tile bounds, Hide Relation Lines, Auto origin's *Reuse Within*, the pure Python backend's traversal settings. *Coordinate Info* is folded inside. |

The child panels have their checkbox in the header, like Blender's own, and a number on the right when
they hold something (overlays, clip volumes, datasets).

## In the add-on preferences

*Edit > Preferences > Add-ons > OGC 3D Tiles*. These are per computer and per user, so they are not
saved in the .blend:

- **Performance**: *Build Tiles with Geometry Nodes (PLY)* (experimental), *Direct Mesh*, *Imports per
  Tick*, *Build ms While Navigating*, *Max Points / Vertices (M)*, *Concurrent Requests*, the
  cesium-native cache in MB, and with the pure Python backend *Max Tiles per Tileset*.
- **Cache, Local Tilesets, Libraries**: *Disk Cache* and its bin, the cache folder and size cap,
  network shares, library files.
- **Tokens and Services**: the *Cesium ion Token*, the *Google Maps API Key* and the *Bing Maps Key*
  used by every tileset and overlay whose own field is empty; the place search and terrain services.
- **Beta Features**, then **Developer**, folded: the backend (cesium-native or pure Python), the wheel
  source, the backend comparison.

Older .blend files keep the values they saved for the performance settings, unused: the preferences'
values apply. Tokens saved in a .blend still work; a *Move to Preferences* button takes them out of it.

Defaults: Max SSE 8 px, 20 concurrent requests, 4 imports per tick. See
[LOD / Streaming](/features/lod-streaming) for what each does.

## The four node rows

*Shared shader nodes*, *Shared geometry nodes*, *Beauty compositor nodes* and *Color tiles by* work the
same way:

- the checkbox creates the node group when missing and puts it on every tile, loaded or streamed
  later. Unticking takes it off and keeps the group in the file, so hand edits survive;
- the node button opens the group pinned in a node editor (an existing one, or the 3D viewport split
  in two);
- the arrow menu resets the group to the add-on's default nodes, or deletes it.

The other node groups have the same node button next to their setting: the point display, splat
tiles, the voxel display, a tileset's clipping volumes and the viewport-region clip.
