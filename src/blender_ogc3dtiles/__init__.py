"""
OGC 3D Tiles Streaming — Blender Addon
=======================================
Requires: Blender 4.2+ (Python 3.11+). Version and metadata: blender_manifest.toml
"""

bl_info = {             # legacy add-on loading only; the extension manifest is authoritative
    "name":     "OGC 3D Tiles Streaming",
    "author":   "Jonathan Chemla",
    "version":  (0, 6, 4),
    "blender":  (4, 2, 0),
    "location": "View3D > Sidebar > 3D Tiles",
    "description": "Stream OGC 3D Tiles with cesium-native-python and Cesium-compatible LOD",
    "category": "Import-Export",
}

import sys

if sys.version_info < (3, 11):
    raise RuntimeError(
        f"OGC 3D Tiles requires Python 3.11+ (Blender 4.2+). "
        f"Running: Python {sys.version_info.major}.{sys.version_info.minor}"
    )

# Only import bpy-dependent submodules when actually running inside Blender.
# When imported as a plain Python package (e.g. during tests), these are skipped.
# Testable logic lives in tileset/traversal.py and tileset/backend.py,
# neither of which imports bpy.
if "bpy" in sys.modules:
    import bpy  # noqa: F401
    from . import addon_prefs, tileset, camera, io, materials, compositor, geometry_demos, tile_bounds, dataset_footprints, dataset_dots, ui, globe_nav, freeze, scatter, water

    def register():
        addon_prefs.register()
        tileset.register()
        camera.register()
        io.register()
        materials.register()
        compositor.register()
        geometry_demos.register()
        ui.register()
        tile_bounds.register()
        dataset_footprints.register()      # before the dots: they are drawn over the outlines
        dataset_dots.register()
        globe_nav.register()
        freeze.register()
        scatter.register()
        water.register()

    def unregister():
        water.unregister()
        scatter.unregister()
        freeze.unregister()
        globe_nav.unregister()
        dataset_dots.unregister()
        dataset_footprints.unregister()
        tile_bounds.unregister()
        ui.unregister()
        geometry_demos.unregister()
        compositor.unregister()
        materials.unregister()
        io.unregister()
        camera.unregister()
        tileset.unregister()
        addon_prefs.unregister()
