---
title: "Roadmap"
description: "What is planned, and what is parked for later"
---

What is done is in the [Changelog](/changelog). This page lists only what is not.

## Performance and loading

- [ ] Preloading: a slightly wider field of view for the tile selection, so the tiles around the frame are
  in before the camera turns, and tiles loaded ahead along a camera path. Noted on 3 December 2026, not
  started.
- [ ] Keep tiles while orbiting, so that turning around a site does not unload and reload them. A switch
  exists in the code and is off: it costs 16 GB on an orbit until hidden tiles free their Blender images.
- [ ] A binding call that hands over several finished tiles' arrays at once (C++ in cesium-native-python):
  the main thread waits for Python's lock once per tile today, 1.2 to 2.2 ms each. The Python side of
  batching is tried first; see [Performance](/dev/performance).

## Globe Navigation (beta)

- [ ] Scale back to 1:1 by itself before a render (a button today).
- [ ] Not tried yet: Lock Camera to View, orthographic views, quad view, the Cycles viewport, trackpads,
  clip boxes and overlays after a re-anchor.

## Features parked for later

- [ ] Camera import from a STAC collection or a COLMAP file: oriented photographs placed as cameras in the
  georeferenced scene, over a tileset. Noted on 5 December 2026 as important.
- [ ] An image from a URL template with deformable UVs, to warp onto any mesh, instead of an Image Plane.
- [ ] Voxel tiles on the tile pool. No need yet.
- [ ] Point clouds drawn by the add-on's own GPU calls in the viewport, outside EEVEE and Cycles, as the
  Point Cloud Visualizer add-on does: far more points on screen. Such points exist only in the viewport: no
  render, no material nodes, no clipping or blending through them. An optional viewport mode, not started.
  Measured for any tile drawn this way with Blender's `gpu` module (a batch and a texture per tile, no Blender
  data): 2.8 ms to build instead of 8.7 ms, then 1.5 to 2.7 ms per tile at every redraw from Python, so it
  would only pay off with few, large batches. See [Performance](/dev/performance).
- [ ] Voxels (beta): write the class grid as an octree pyramid.
- [ ] Voxels (beta): try [OpenVDB's `meshToVolume`](https://openvdb.org/documentation/doxygen/MeshToVolume_8h.html) and [trimesh](https://github.com/mikedh/trimesh) as voxelizers.
- [ ] Voxels (beta): burn classes into point clouds with PDAL ([draft](https://github.com/Iconem/blender_ogc3dtiles/blob/main/scripts/pdal_burn_classes.py)).

## Other projects

- [ ] Requests to other projects: see [Upstream](/dev/upstream#still-open-opened-by-us).
