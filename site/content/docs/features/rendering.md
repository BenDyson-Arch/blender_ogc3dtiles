---
title: "Rendering"
description: "Which camera selects the tiles, animations that wait for their tiles, Cycles, orthographic views"
---

## Which view selects the tiles

**Stream for**, in the LOD / Streaming and Render panels, says which view decides what is loaded and
how fine.

| Stream for | Tiles are selected for |
|---|---|
| **3D viewport** (default) | The view you navigate in. |
| **Scene camera** | The active scene camera, at the render resolution. Scrubbing the timeline re-selects tiles along the camera path. |
| **Chosen camera** | A camera object you pick. |

A panoramic camera selects tiles all around it, see
[Panoramic cameras](/features/lod-streaming#panoramic-cameras).

With *Scene camera* or *Chosen camera* you keep navigating the viewport freely while another camera
does the selecting: step back and see exactly which tiles a shot pulls in, and how detailed they are.
Move or animate that camera and the tiles follow. [LOD / Streaming](/features/lod-streaming) has
more on it, and on Max SSE.

To freeze what is loaded while you look around, untick the tileset's checkbox in the list: nothing
more is loaded or unloaded until you tick it again.

## Animations that wait for their tiles

Blender cannot pause inside a render to wait for tiles: streaming stops while a frame renders, so
*Render Animation* renders whatever happens to be loaded. **Render converged animation**, in the
Render panel, does it the other way round: it steps through the frame range from the scene camera,
waits for the tiles of each frame, then renders it.

| Setting | Meaning |
|---|---|
| **Warm-up s** | Minimum wait before the first frame (10 by default): empty scene, cold cache. |
| **Settle s** | A frame renders once the queue is empty and nothing has changed for this long. |
| **Max wait s** | A ceiling per frame, so one slow tile never stalls the render. |

Frames go to the scene's Output path, one file per frame, with the scene's output settings. ESC
cancels. The sidebar shows the frame, the queue length and how long the scene has been quiet.

A frame that reaches *Max wait* is rendered as it is, and listed: the Render panel then shows, in red,
`Max wait reached on 2 frames` and `1 (14 tiles), 3 (settling)`, the tiles still loading when each was
rendered (*settling*: every tile was in, but the view had not yet been quiet for *Settle*). The operator
ends on the same list as a warning in the status bar. The list stays until the next render starts.
Render those frames again with a longer *Max wait*, or a higher Max SSE.

### F12, Ctrl+F12 and the command line

Blender's own renders wait for the tiles too. Before each frame renders, the add-on streams for the
scene camera as that frame has it, and waits with the same Settle and Max wait. Each frame prints how
long it took, or how many tiles were still loading when Max wait was reached; those frames are listed
in the Render panel as above, and printed once more when the render ends (the last lines of a
command-line render). *Wait for tiles in Blender renders* in the Render panel turns it off.

- **F12 and Ctrl+F12** need a stream that is running. While the render lasts the tiles follow the frame
  being rendered; the viewport's view comes back when it ends.
- **`blender -b scene.blend -a`** (or `-f 12` for one frame) starts streaming itself, with the Warm-up
  before the first frame.

With a render border (Ctrl+B in a camera view), a stream that follows a camera loads only the tiles of
the part that renders.

### Lens shift

A camera's *Shift X* and *Shift Y* move its frame off the optical axis, as a shift lens does to keep
verticals straight. The stream loads the tiles of the shifted frame, for perspective and orthographic
cameras. Checked on 9 December 2026 on a photomesh seen
straight down from 500 m with a 35 mm lens at 1920 x 1080, by casting 576 rays through the frame:

| Camera | Frame covered by tiles before | Now |
|---|---|---|
| No shift | 100 % | 100 % |
| Shift X 0.5 (half a frame) | 63 % | 100 % |
| Shift Y -0.28 (half a frame down) | 58 % | 100 % |
| Shift X -0.35, Shift Y 0.2 | 77 % | 100 % |
| Orthographic, Shift X 0.5 | 53 % | 100 % |

The tiles hit are as fine in every case (105 m wide, median). Once the tiles of the first frame were in,
the view was complete 16 s after a half-frame shift on X, 4.5 s on Y and 22 s for the diagonal one, without
a window, and each half-size EEVEE frame, rendered from a script without a window, took 3 to 5 s and came
out whole. Panoramic cameras have no shift. The same code reads the viewport's own projection, so a camera
view you panned in the 3D view should load its frame too; that, an F12 render in a window and the Python
backend were not checked.

Tips:

- For *Settle s*, take the time the viewport usually needs to stop changing after you jump the camera,
  plus a margin: one or two seconds on a local cache, more over a slow link.
- Lower *Max SSE* before rendering if you want finer tiles than you navigate with.

## Cycles

- A Cycles viewport restarts its render whenever tiles appear or disappear. That is unavoidable while
  streaming; pause the tileset (its checkbox in the list) for a stable preview.
- If *GPU Compute* is greyed out in the render device selector, no device is ticked under Preferences,
  System, Cycles Render Devices.
- The beauty compositor shows less in a Cycles viewport than in EEVEE: see
  [Nodes: Compositor](/features/nodes-compositor).

## Tilt-shift: a city as a model

![The Pantheon in Rome through a 50 mm camera at f/0.001, focused on an Empty on the Pantheon: a sharp band across the middle, the near and far streets blurred, the city like a model on a table](/img/tilt_shift_pantheon.jpg)

A tilt-shift photo makes a city look like a model on a table: one band is sharp, everything nearer and farther
is blurred, as when a camera films something 50 cm away. Blender's own depth of field does it with real
depth, in EEVEE, Cycles and the Material Preview viewport:

1. **Camera** high above the streets, looking down at 30 to 50 degrees: about 500 m up for a city centre.
2. **Camera > Depth of Field** on, with **Focus on Object** set to an Empty placed on the subject (the
   Pantheon above). Keep the subject in the middle of the frame.
3. **F-Stop** very low: **0.001** here. The blur has to look like that of a camera filming a model, not a city.
   Depth of field shrinks with the size of the scene: a model 1,000 times smaller filmed at f/2.8 blurs like
   the real city at about f/0.003. Start at 0.001 and raise it until the band is as wide as you want.
4. **Lens** 35 to 50 mm: a longer lens flattens the view and the trick shows less.
5. **Finish**: a low, hard sun, colours a little more saturated, more contrast. In an animation, a slower
   frame rate (*Frame Step* 2 or 3) adds to the toy look.

An orbit around the subject: parent the camera to an Empty at the subject, rotate that Empty once over the
animation (linear keys), and aim the camera at the focus Empty with a *Track To* constraint. Set *Stream for*
to *Scene camera* so that the tiles follow the camera, not the viewport you look through.

The blur comes from the scene's depth, so the tiles must be in: wait for the viewport to settle, or render
with [Animations that wait for their tiles](#animations-that-wait-for-their-tiles).

<video src="/video/pantheon_tiltshift.mp4" poster="/video/pantheon_tiltshift.jpg" autoplay loop muted playsinline style="width:100%;height:auto;aspect-ratio:auto 16/9;border-radius:8px"></video>

That orbit on the Pantheon, rendered with its tiles waited for: 480 frames at 1920 x 1080 in EEVEE, 53 minutes
on a laptop (a median 6.3 s a frame). Settings and timings on [Videos](/guide/videos#clip-pantheon_tiltshift).

## Orthographic views

![An orthographic plan of the Colosseum, and from above with one colour per tile: exactly the frame, at even detail](/img/camera_ortho.jpg)

![Top view of the orthographic camera's tiles; a perspective camera's, for comparison, follow below](/img/camera_ortho_top.jpg)

![A perspective camera's tiles from above: a wedge, fine near the camera, coarse to the horizon](/img/camera_persp_top.jpg)

Orthographic viewports and cameras work: plans and elevations select the tiles that the same frame
would get in perspective.

## Clip range

When a tileset arrives, the add-on sets the clip range of every 3D viewport to fit it: clip end at
6 times the tileset's radius, between 1 km and 200 km. Camera objects get the same clip end when
theirs is smaller, since Blender's 100 m default would render a site as empty.

- For a globe-scale tileset, raise the clip end by hand.
- If you use the clipping region (Alt+B), keep clip start above clip end / 10,000,000: beyond that
  ratio Blender's region stops clipping correctly.

## Freeze and export

**Freeze** (the snowflake next to Start / Stop, at the top of the Scene panel) turns the tiles shown now into plain Blender objects, at the
detail they have now: one object per tileset and kind (meshes, points, splats), in a *Frozen tiles*
collection. Clipping volumes and the shared geometry nodes are applied; materials and textures are
copied, so they stay when the live tiles go. Then, as you choose: streaming stops and the live tiles
are removed (the default), streaming stops and they are hidden, or streaming goes on.

- What is frozen is what is on screen. To keep the detail of several views, a pair of panoramas or
  a camera path, stream for [several cameras at once](/features/lod-streaming#several-cameras-at-once)
  first.
- Point and splat objects keep their display modifier, so they look as before, and underneath they
  are clouds of vertices with a `Col` colour attribute. A merged cloud has one point radius, the
  median of its tiles.
- **Export Frozen**, shown when a frozen object is selected, writes the selected ones with the
  settings they need, chosen by the file's extension:

  | File | Meshes | Clouds |
  |---|---|---|
  | `.glb`, `.gltf` | with their textures | points with their colours |
  | `.ply` | without textures | points with their colours |
  | `.obj` | with their textures, written beside the file | left out |

  glb is the one to use for meshes. Each mesh material is written as a plain one, the photo as
  Base Color, whatever the material shows in Blender (shared shader nodes, clipping, X-ray): each
  photo is stored once. Written as they are, those materials made Blender's exporter store each photo
  three times.

- Blender's own exporters with their default settings write nothing for a cloud: PLY applies the
  display modifier, which turns the points into a point cloud object it does not export, and glTF
  skips loose vertices. By hand: PLY with *Apply Modifiers* off; glTF with *Loose Points* on (*Mesh*
  section) and *Use Vertex Color: Active*.

## How it works

- The add-on hands cesium-native an orthographic view: the eye on the pivot and the frame's width
  and height. Tiles are kept by the four sides of the frame, so tiles behind the pivot are selected
  too, as Blender draws them. The pure Python backend reads the orthographic projection directly.
- Clip start is raised to clip end / 1,000,000. With a very large range, orthographic depth loses
  precision, and Blender computes the Alt+B planes in single precision.
- The clipping region only affects drawing, not which tiles stream.
