---
title: "Nodes: Material Shader"
description: "The shared shader group, a tile's own material, back faces"
---

Every tile keeps its own material, with its own texture: there is no single material for all tiles.
What they share are node groups placed inside each material, in this order:

tile texture (or vertex colour) → `OGC3D Metadata` (*Color tiles by*) → `OGC3D Relight`
(*Shared shader nodes*) → Material Output

Editing a shared group changes every tile at once. *Open a tile's material*, at the bottom of the
panel, shows the material of the active tile, or of the first one found. Here a point tile with a
raster overlay, clipping, metadata colours and the shared shader nodes:

![A tile's own material](/img/nodes_tile_material.jpg)

Raster overlays have no group of their own: their nodes are in each tile's material.

## Presets

A row of buttons at the top of the *Nodes: Material* panel sets the look of every tile at once:

| Preset | What you get |
|---|---|
| **Lit** (default) | Tiles shaded by the scene's lights. |
| **Shadeless** | Every tile's colours as they are, without any light. See [below](#lighting-with-your-own-lamps). |
| **X-ray** | Every tile as an [X-ray](/features/point-clouds#x-ray) in its own colours: points, splats and [meshes](/features/point-clouds#x-ray-on-meshes), rooms and far walls showing through. |

The button of the look in use stays pressed. With X-ray, its settings show under the presets: **Tint**
(0: every tile in its own colours, 1: one colour for all, anything between mixes the two) and its colour,
**Strength** for points, splats and meshes alike, and for meshes a **Meshes** checkbox (ticked by
default; untick it to keep mesh tiles opaque) and *Mesh edges*.

The *Shared shader nodes* checkbox sits above the presets. Ticking it goes back to *Lit*, the look
those nodes are made for; X-ray can be chosen again afterwards and works with them.

## Shared shader nodes

Tick **Shared shader nodes** to put the `OGC3D Relight` group on every tile. Photogrammetry carries
its own lighting in its textures; the group lets you mix that baked light with Blender's lamps, lift
shadows, change saturation, or replace the photo with a clay colour.

![OGC3D Relight](/img/nodes_relight.jpg)

The node button opens the group to edit it by hand. Its Value nodes are also available as sliders:

**Material controls.** The Relight sliders, gold transfer and X-ray (faces turned to the
  viewer fade out) included, in the Nodes: Material panel. Albedo strength and saturation run
  from -1 to 2. Off, the buttons remain and the shared `OGC3D Relight` node group is where to edit
  these values.

### Why the sliders are scene properties, not group inputs

A node group can have inputs, and it is tempting to drive every tile through them. An input's value is
kept on each material's own copy of the group node, so setting it for 1,000 tiles is 1,000 writes into
1,000 node trees, and Blender (5.3, EEVEE) goes through each material again: 2.7 to 4 s for one slider
move. A Value node inside the shared group is one write, and Blender still goes through every material
that uses the group.

The sliders of *Color correction* and *Terrain blending* are therefore custom properties of the scene
(`ogc3d_...`), which the groups read with Attribute nodes; what differs per tile, such as its part in the
blending, is a custom property of the tile's object. They play the
part of uniforms: a write touches no node tree, and 1,000 tiles follow in 0.04 to 0.12 s. Your own groups
can read them the same way: an Attribute node, type *View Layer* for a scene property or *Object* for one
of the tile's object.

## Lighting with your own lamps

![Albedo Strength at 0: clay, the geometry shaded by a sun lamp and a sky](/img/shader_clay.jpg)

![Albedo Strength 1, Baked Light 1: the photogrammetry texture as captured](/img/shader_albedo.jpg)

![Baked Light lowered: the photo albedo mostly lit by the scene's sun and sky](/img/shader_relit.jpg)

In Rendered shading the tiles are lit by three things, and two of them are not your lamps:

- **Baked Light** (0.5 by default) makes that share of the material emit its own colour, as
  photogrammetry already carries its light;
- the **world**: the add-on brightens Blender's default dark world once, when the scene has no sun;
- your **lamps**.

For lamps only, set *Baked Light* to 0 and the world's Surface strength to 0 (World properties).

The **Shadeless** preset is the other end: every tile, meshes and points, shows its colours
with no light at all. With the shared shader nodes it sets *Baked Light* to 1 and puts back the value
it had when you pick another look; without them it routes each material's colour to Emission. Tiles that declare
themselves unlit stay as they are either way. The panel also holds
[X-ray for points and splats](/features/point-clouds#x-ray).

Without Shared shader nodes there is no Baked Light: mesh and point tiles are plain lit materials.
One case still emits its colour whatever the lamps: tiles that declare themselves unlit, which
Google Photorealistic 3D Tiles do.

## X-ray

![X-ray on the San Pietro interior mesh: faces turned to you fade, grazing ones stay](/img/shader_xray.jpg)

The **X-ray** slider makes the tiles see-through: faces turned toward you fade out, faces seen at a
grazing angle stay. Walls and outlines then read through each other, which suits interiors and
plan-like views from an orthographic top camera. **X-ray Falloff** sets how fast a face fades as it
turns toward you.

In Material Preview the transparency looks stippled; it smooths out in Rendered shading as samples
accumulate, and in final renders.

This slider needs the shared shader nodes and works on any background: a faded face shows what is
behind it. The **X-ray** presets are another look, [X-ray on meshes](/features/point-clouds#x-ray-on-meshes):
every face adds light, on a dark background, with or without the shared shader nodes.

## Faces

**Faces** sets back-face handling for every tile
material (EEVEE and Cycles): *Force double-sided* (default: clipped or open
meshes show their inside), *Force single-sided*, or *Material setting*,
which restores what the tile declared (glTF `doubleSided`; most
photogrammetry exports are single-sided, which is why tiles used to vanish
from behind), or *Colour back faces*: double-sided, the back faces painted with
one flat colour, chosen beside the menu. The inside of a clipped building or
an open mesh then shows as such. The colour's alpha makes them see-through: 1
opaque, 0 invisible as if culled. The colour sits in the shared `OGC3D Backface`
group, read from scene properties, so a new colour touches no tile material.

## Viewport-region clip

`OGC3D Clip` is the group behind *Clip to viewport region (Alt+B)*, described in
[Clipping](/features/clipping):

![OGC3D Clip](/img/nodes_clip.jpg)
