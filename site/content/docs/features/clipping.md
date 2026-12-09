---
title: "Clipping"
description: "Cut tilesets with polygons, boxes and the viewport region"
---

Clipping cuts a tileset with Blender objects: remove a block to place your own model, keep only one
site out of a city, drop a detailed scan into a coarser tileset without the two overlapping. It works
on meshes, point clouds and Gaussian splats.

![Google Photorealistic 3D Tiles kept inside a box around the Colosseum](/img/clip_box_colosseum.jpg)

![A horizontal section through the Geghard monastery, Armenia: the interior and exterior point clouds, both streamed through 3dtiled, cut low enough to open the rock-cut halls](/img/clip_geghard.jpg)

## Add a clipping object

1. Draw the shape: a Circle or Plane mesh, a polyline or a closed curve in Top view for an outline,
   or a Cube for a box.
2. Select it, select the tileset in the 3D Tiles list, tick **Clipping** (a fold under the tileset's fields)
   and press **+**. Ticking *Clipping* on an
   entry with no clip object adds an empty row: pick the object in it, or press **+**, which fills it.

In the box the mode comes first, then the list, then the two switches (*Also cut in Solid view and exports*,
*Clip to viewport region*).

Each object is one of:

- a **Clip-polygon**: its outline seen from above, cutting at every height. One object can hold
  several outlines.
- a **Box**: its bounding box, with its location, rotation and scale. It cuts in 3D: the top floors
  of a building, a slab of a point cloud. Cube-like meshes are added as boxes.

Move, rotate, scale or keyframe the object: the cut follows live, without reloading tiles.

## Mode

| Mode | Removes |
|---|---|
| Cut inside any | what is inside at least one object |
| Cut inside all | what is inside every object |
| Keep inside any | what is outside every object |
| Keep inside all | what is outside at least one object |

*Keep inside any* is the default: the usual case is one box or outline around the part to keep. Switching
mode is close to instant.

## Solid view and exports

On mesh tiles the cut is made in the material, which Solid view, snapping and exports do not see.
**Also cut in Solid view and exports** (on by default) also deletes the faces that are entirely
cut. Faces across the boundary stay whole outside Material Preview and Rendered. It costs a little:
Google 3D Tiles over Rome cut by a box (258 tiles, Material Preview) loaded in 5.7 s with it and 5.3 to
5.5 s without (medians of 3 runs, twice), and a redraw took 1.6 to 4.7 ms longer. Untick it if dragging a
box gets slow on a large scene. Point clouds and splats always lose the cut points for real.

## Viewport region (Alt+B)

Blender's clipping region (Alt+B) only cuts in Solid and Wireframe shading; EEVEE ignores it.
**Clip to viewport region**, the third row of a tileset's *Clipping* fold, makes Material Preview and
Rendered honour it too. It is one setting for every tileset, whichever tileset's fold you tick it in. Drag a region with Alt+B to clip, press Alt+B again to clear. It is on by default.

The region comes from the largest 3D viewport, and F12 renders use the region that viewport last had.

## Details

- Tiles entirely cut are not downloaded.
- Clipping objects without a parent are parented to the tileset's root Empty, so they follow it.
- An outline is every closed loop of boundary edges, or every edge of a mesh without faces or of a
  curve. Outlines of more than 64 points are masks made by cesium-native, and moving those does
  reload tiles.
- The viewport-region clip is a Mix Shader to a Transparent BSDF in each tile material, driven by the
  shared `OGC3D Clip` group, into which the add-on copies the viewport's clip planes.
- [The clipping notes](/dev/notes/clipping) explain how it all works, what comes from cesium-native,
  and give measurements.
