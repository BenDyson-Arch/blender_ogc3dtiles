---
title: "Roadmap"
description: "Done and planned"
---

- [x] Do tilesets other than Google 3D Tiles slow the viewport down or fill the memory over a long session?
  Six walks of 14 minutes on 8 December 2026 (Google over Rome and panning over Paris, a photomesh, a 3dtiled
  aggregate set, splats, a point cloud): no slowdown and no leak in any, in
  [Performance](/dev/performance#measured-six-walks-of-14-minutes).
- [x] A heavier point cloud walked on 9 December 2026 (837 tiles, 19.8 million points): no slowdown, no
  leak, in [Performance](/dev/performance#measured-a-heavier-point-cloud).
- [x] The panel says when a tileset's first request fails, and the tileset is tried again every 15 s
  (9 December 2026; before, the error went to the console only and the panel stayed on *Connecting…*).
- [ ] Preloading: a slightly wider field of view for the tile selection, so the tiles around the frame are
  in before the camera turns, and tiles loaded ahead along a camera path. Noted on 3 December 2026, not
  started.
- [ ] Keep tiles while orbiting, so that turning around a site does not unload and reload them. A switch
  exists in the code and is off: it costs 16 GB on an orbit until hidden tiles free their Blender images.
- [ ] Camera import from a STAC collection or a COLMAP file: oriented photographs placed as cameras in the
  georeferenced scene, over a tileset. Noted on 5 December 2026 as important, for later.
- [ ] An image from a URL template with deformable UVs, to warp onto any mesh, instead of an Image Plane.
  For later.
- [ ] Voxel tiles on the tile pool. For later, no need yet.
- [ ] Globe Navigation (beta): scale back to 1:1 by itself before a render (a button today). Not tried yet:
  Lock Camera to View, orthographic views, quad view, the Cycles viewport, trackpads, clip boxes and
  overlays after a re-anchor.
- [ ] Requests to other projects: see [Upstream](/dev/upstream#still-open-opened-by-us).
- [x] Frustum culling, dynamic SSE, REPLACE gating, priority loads
- [x] Disk cache, budgeted imports, selection preserved
- [x] cesium-native backend against the real binding API
- [x] Several tilesets at once (one root Empty each)
- [x] Raster overlays (cesium-native) draped on tiles, and a WGS84 globe
- [x] Gaussian splat tiles (`KHR_gaussian_splatting`, SPZ) as Blender 5.3 splats
- [x] `pnts` point clouds on the native path (Angkor tilesets verified)
- [ ] Point clouds drawn by the add-on's own GPU calls in the viewport, outside EEVEE and Cycles, as the
  Point Cloud Visualizer add-on does: far more points on screen. Such points exist only in the viewport: no
  render, no material nodes, no clipping or blending through them. An optional viewport mode, not started.
  Measured for any tile drawn this way with Blender's `gpu` module (a batch and a texture per tile, no Blender
  data): 2.8 ms to build instead of 8.7 ms, then 1.5 to 2.7 ms per tile at every redraw from Python, so it
  would only pay off with few, large batches. See [Performance](/dev/performance).
- [ ] A binding call that hands over several finished tiles' arrays at once (C++ in cesium-native-python):
  the main thread waits for Python's lock once per tile today, 1.2 to 2.2 ms each. The Python side of
  batching is tried first; see [Performance](/dev/performance).
- [x] Feature tables → vertex attributes and per-class colors
- [x] Per-point metadata on point clouds
- [x] Tileset, group, tile and content metadata from `tileset.json`
- [x] Metadata stored in textures (feature ids and property textures)
- [x] Voxel tilesets: box and region tiles as blocks, box tiles as OpenVDB Volumes ([notes](/dev/notes/voxels))
- [x] Voxel classes colored onto another tileset, with a boolean intersect
- [x] Beta: phases on a year slider, from closed meshes
- [x] Beta: paint or outline phases with Grease Pencil or Annotate strokes on the surface
- [ ] Beta: write the class grid as an octree pyramid
- [ ] Beta: try [OpenVDB's `meshToVolume`](https://openvdb.org/documentation/doxygen/MeshToVolume_8h.html) and [trimesh](https://github.com/mikedh/trimesh) as voxelizers
- [ ] Beta: burn classes into point clouds with PDAL ([draft](https://github.com/Iconem/blender_ogc3dtiles/blob/main/scripts/pdal_burn_classes.py))
- [x] Raster overlays on point clouds
- [x] Intensity and other number columns on point clouds, with *Custom range* for the ramp
- [x] Intensity and classification from 3dtiled's live COPC tiles (`&attributes=intensity,classification`)
- [x] Quantized-mesh terrain entries
