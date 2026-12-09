---
title: "The sidebar"
description: "Every panel of the 3D Tiles tab, top to bottom"
---

Each section is a panel of its own: boxed, collapsible, and re-orderable with the drag handle in its
header. Blender remembers the order and which ones are folded.

![The sidebar in three columns, as it opens: Google Photorealistic 3D Tiles over an IGN LiDAR HD tile, every box of the entry unticked and folded](/img/sidebar.jpg)

Everything open and in use: clipping by a box, an OpenStreetMap overlay, color correction and terrain blending on
the Google entry, every Nodes section ticked (back faces coloured, the IGN LiDAR classification as the metadata
colour, with its legend), and the Statistics table.

![The whole sidebar unfolded, in five columns](/img/sidebar_expanded.jpg)

| Panel | What is in it |
|---|---|
| **Scene Origin** | First: one line saying where the Blender origin sits on the globe and where it comes from (the scene's georeference, a tileset, a place, typed coordinates, or not set yet), and **Change…**, which opens the choices. The exact coordinates, Origin at 3D Cursor, Origin to Sun Position and Reset Origin are in its folded *Advanced* section. |
| **Tilesets** | At the top, what acts on every tileset: **Start** / **Stop**, with **Freeze** (snowflake) and **Clear All Tiles** (bin) on the same row, and *Max SSE (live)* under it; a tick error or the result of a copy shows above them. Then the tileset list, each entry with its own counts, *visible/loaded/queued*, and the selected tileset's fields. Below: its **Clipping** and its **Raster overlays** (overlays first on a globe, a terrain or an Image Plane), each in a box with the checkbox that switches it on. In the Clipping box the mode comes first, then the list, then the two switches; **Clip to viewport region (Alt+B)** applies to all tilesets. The Raster overlays box starts with an **Opacity** for all its overlays, then *Raster detail px* above the list. |
| **LOD / Streaming** | *Stream for* first, then the settings (Max SSE, concurrent requests), tile bounds, and three folded sections: *Cache*; *Viewport Performance*, with the points / vertices cap; *Statistics*, a table with a row per tileset, the total first, in two blocks: the tiles shown (eye), loaded (tick) and queued (hourglass); then, under a double rule, the vertices (points included), triangles, textures and their megapixels (Mpx) of the tiles shown (counted only while it is open, once a second, from the tiles' own meshes, so discs, splats and scattered objects are not in it; an overlay image shared by many tiles counts once). |
| **Nodes: Geometry** | Shared geometry nodes, demo graphs, relation lines, and a folded *Point Clouds* section: point display, radius, adaptive size. |
| **Nodes: Material** | Shared shader nodes, back-face handling, a button that opens a tile's own material. |
| **Nodes: Metadata** | Read feature metadata, colour tiles by a property, elevation, tile or tileset, voxel display. |
| **Nodes: Compositing** | Beauty compositor nodes with their sliders. |
| **Render** | Stream for the viewport or the scene camera, converged animation. |
| **Coordinate Info** | Origin and cursor coordinates. |

The backend (cesium-native or pure Python) is chosen in the add-on preferences, in the folded *Developer*
section.

## LOD / Streaming

Defaults: Max SSE 8 px, 20 concurrent requests, 4 imports per tick.

**Max points / vertices (M, beta)**, in *Viewport Performance*, caps what is shown, all tilesets together. Over the cap every
tileset is streamed coarser (its SSE is multiplied, and the panel shows by how much) until the view
fits; detail returns when there is room. 0, the default, means no cap. The coarsest tiles of a tileset
are always shown, so a cap below their size cannot be met.

*Viewport Performance* holds Imports / tick and the build time while navigating: how much tile building
each step of the viewport loop does. Renders wait for every tile whatever they are.

*Cache*, open by default, holds the disk cache, and:

- with cesium-native, its cache size in MB. This is memory for tiles that are loaded but no longer
  shown; it is not a cap on what is shown.
- with the pure Python backend, Max Tiles, foveation, detail falloff and max distance.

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
