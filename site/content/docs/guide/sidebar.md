---
title: "The sidebar"
description: "The four panels of the 3D Tiles tab, top to bottom"
---

The **3D Tiles** tab has four panels, each answering one question. Each is boxed, collapsible and
re-orderable with the drag handle in its header; Blender remembers the order and which ones are folded.
Location and Tilesets are open at first, the rest is folded, and what depends on your computer is in the
add-on preferences. Each panel shows one quiet line or the controls you use most; details are in tooltips and
closed folds, and colour and icons are kept for warnings and errors. The streaming status is not in the sidebar: it is a line of the viewport's info text,
top left (it follows *Overlays > Text Info*, and *Show Status in Viewport* in the preferences).

| Panel | Open | What is in it |
|---|---|---|
| **Location** | yes | *Where is it?* One line, such as *EPSG:7856 · BlenderGIS*, *Centred on the first tileset*, a place name, or the origin's coordinates (in the scene's CRS when it has one). Its tooltip has the details. **Change…** opens the choice under it. |
| &nbsp;&nbsp;Change… | no | One choice: **Use Scene Georeference** (only when the scene has one), **Centre on First Tileset**, **Search for a Place**, **Enter Coordinates**. Only the chosen one's settings show: *Keep Within (km)*, the search box, or *In* (latitude / longitude, the scene's CRS or another EPSG code), the paste field and *Exact Values*. A georeference has a closed *Details* fold. Choices that move the origin ask first when tiles, other objects or a georeference are in the scene ([Scene origin](/features/scene-origin#asked-first)). *More* holds *Keep Current Origin*, *Origin at a Dataset*, *Show As*, *Reset Origin* and the 3D cursor's position. |
| **Tilesets** | yes | *What am I streaming?* Start / Stop, Clear (all tiles), **Detail**, the tileset list, and the selected tileset's type and URL. The gear in its header opens the add-on preferences. |
| &nbsp;&nbsp;Imagery | no | Raster overlays draped on the tileset (cesium-native). |
| &nbsp;&nbsp;Markers | no | An Empty and a dot per dataset of a tileset of tilesets. Shown only for such a tileset. |
| &nbsp;&nbsp;Clip | no | Clip volumes, and **Clip to Viewport Region (Alt+B)**, which applies to all tilesets. |
| &nbsp;&nbsp;Match Colors | no | Gamma, gain, exposure, saturation, contrast, and **Match Colors** onto a reference. |
| &nbsp;&nbsp;Blend with Terrain (Beta) | no | On background tilesets, with the beta preference on. |
| &nbsp;&nbsp;Options | no | Its **Own Detail**, **Save to Library**, **Match Height to Terrain**; *Advanced* holds its token override. |
| &nbsp;&nbsp;Advanced | no | For developers: tile outlines, Hide Relation Lines, the pure Python backend's traversal settings, the scene token of older files. |
| **Appearance** | no | *How does it look?* The look of every tile: **Lit**, **Shadeless** or **X-ray**. |
| &nbsp;&nbsp;Shading | no | **Relight** (the shared shader), Faces, the X-ray settings, *Edit a Tile's Material*. |
| &nbsp;&nbsp;Points | no | How point clouds and splats are drawn, and their size (shown once point tiles are loaded, or before any tile is). |
| &nbsp;&nbsp;Color by Data | no | Colour tiles by a property, the elevation, the tile or the tileset; read feature metadata; voxel display. |
| &nbsp;&nbsp;Compositor Look | no | Edges, ambient occlusion, haze and grade in Rendered shading, and the *Atmosphere* preset. |
| &nbsp;&nbsp;Geometry Graph | no | One Geometry Nodes graph on every tile, and demo graphs. |
| &nbsp;&nbsp;Globe Navigation (Beta) | no | Moving around a whole planet: a viewing aid, so it is the last section of Appearance. |
| **Render & Export** | no | *What do I take away?* Which view the tiles are loaded for, **Freeze**, **Export Frozen**, **Copy Tileset Files into Project**, and renders that wait for the tiles (*Wait for Tiles in Blender Renders*, *Render Converged Animation*). |

The sections of a tileset have their checkbox in the header, like Blender's own, and a number on the
right when they hold something (overlays, clip volumes, datasets).

**Detail** is the maximum screen-space error, in pixels: lower is finer, with more tiles. 16 is the
default, as in CesiumJS. A tileset's *Options > Own Detail* replaces it for that tileset.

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
- *Show Status in Viewport*: the streaming status line of the viewport's info text.
- **Beta Features**, then **Developer**, folded: the backend (cesium-native or pure Python), the wheel
  source, the backend comparison.

Older .blend files keep the values they saved for the performance settings, unused: the preferences'
values apply. Tokens saved in a .blend still work; a *Move to Preferences* button takes them out of it.

Defaults: Detail 16 px, 20 concurrent requests, 4 imports per tick. See
[LOD / Streaming](/features/lod-streaming) for what each does.

## Edit Nodes

Every Appearance section that is a node group has the same header row: *Relight*, *Color Tiles By*,
*Compositor* (Compositor Look) and the Geometry Graph's *On Every Tile*:

- the checkbox creates the node group when missing and puts it on every tile, loaded or streamed
  later. Unticking takes it off and keeps the group in the file, so hand edits survive;
- **Edit Nodes** opens the group pinned in a node editor (an existing one, or the 3D viewport split
  in two);
- the arrow menu resets the group to the add-on's default nodes, or deletes it.

*Points* has its own **Edit Nodes** button, and the other node groups a node button next to their
setting: splat tiles, the voxel display, a tileset's clip volumes and the viewport-region clip.

## Where things moved (from 0.6.9)

| Before | Now |
|---|---|
| OGC 3D Tiles: Start / Stop, Clear, Max SSE | Tilesets: Start / Stop, Clear, **Detail** |
| OGC 3D Tiles: Freeze, Export Frozen | Render & Export |
| Tilesets > Tileset Options (Tileset Max SSE) | Tilesets > Options (**Own Detail**) |
| Tilesets > Raster Overlays / Dataset Markers / Clipping / Color Correction / Terrain Blending | Tilesets > Imagery / Markers / Clip / Match Colors / Blend with Terrain |
| Scene Origin (Mode and its fields) | Location (summary, first in the tab) > Change… |
| Scene Origin: Use Scene Georeference (BlenderGIS) checkbox | Location > Change… > Use Scene Georeference |
| Scene Origin > Globe Navigation | Appearance > Globe Navigation (Beta) |
| Advanced > Auto Origin: Reuse Within km | Location > Change… > Centre on First Tileset > Keep Within (km) |
| Advanced > Coordinate Info | Location's tooltip, and Location > Change… > More (3D cursor) |
| Advanced (tile bounds, relation lines, Python backend) | Tilesets > Advanced |
| Nodes: Material | Appearance (looks) and Appearance > Shading |
| Nodes: Geometry (point display) | Appearance > Points |
| Nodes: Geometry (shared geometry nodes) | Appearance > Geometry Graph |
| Nodes: Metadata | Appearance > Color by Data |
| Nodes: Compositing | Appearance > Compositor Look |
| Render (Stream For, converged render) | Render & Export |
| Performance, cache and tokens | the add-on preferences |
