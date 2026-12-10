---
title: "Installation"
description: "Install the OGC 3D Tiles add-on in Blender 4.2 or newer, and its cesium-native backend"
---

The add-on is a Blender extension, for Blender 4.2 or newer. It is tested on 5.3 and has been used
on 4.5 LTS, 5.1 and 5.2 LTS. Gaussian splats need 5.3.

## Install the extension, with updates from Blender

The releases are also a repository Blender can read, so Blender installs the add-on and offers each new
version itself.

**The quick way:** drag this link from the browser and drop it on a Blender window (4.2 or newer, online
access allowed in Preferences > System > Network). Blender offers to add the repository and installs the
add-on from it.

[Drag me into Blender: OGC 3D Tiles Streaming](https://github.com/Iconem/blender_ogc3dtiles/releases/latest/download/ogc_3dtiles_streaming-0.6.11.zip?repository=https%3A%2F%2Fgithub.com%2FIconem%2Fblender_ogc3dtiles%2Freleases%2Flatest%2Fdownload%2Findex.json&blender_version_min=4.2.0)

By hand, the same result:

1. In Blender: Preferences, Get Extensions, the drop-down arrow at the top right, *Repositories*.
2. Press **+**, *Add Remote Repository*, and paste this URL. Tick *Check for Updates on Startup*.

   ```text
   https://github.com/Iconem/blender_ogc3dtiles/releases/latest/download/index.json
   ```
3. Back in Get Extensions, search *OGC 3D Tiles* and press **Install**.
4. Open the sidebar of the 3D viewport (**N**): there is a **3D Tiles** tab.

A new release then shows an **Update** button in Get Extensions, and in the status bar when Blender starts.
From a terminal: `blender --command extension update`.

The cesium-native library is a separate download, see below: an update of the add-on keeps it, and says
so when a newer one is needed.

## Install the extension from a zip

[Download the latest release](https://github.com/Iconem/blender_ogc3dtiles/releases/latest)

Installed this way, the add-on is updated by installing a newer zip over it.

1. Download `ogc_3dtiles_streaming-<version>.zip` from the
   [Releases](https://github.com/Iconem/blender_ogc3dtiles/releases) page.
2. In Blender: Preferences, Get Extensions, the drop-down arrow at the top right, *Install from Disk*.
3. Open the sidebar of the 3D viewport (**N**): there is a **3D Tiles** tab.

## Allow Online Access

Blender has one switch for every add-on that uses the internet: *Preferences > System > Network > Allow
Online Access*. While it is off, the add-on asks no server on the internet: **Start** refuses the entries
that need one and says which, the Scene panel's *Place* search and the library's dataset counts are not asked, and the
Scene panel shows *Online access is off: local files only* in red, with an **Allow Online Access** button under
it. The button turns that same Blender switch on, as its tooltip says; it is not a setting of the add-on,
and you turn it off again in the preferences. Tilesets on disk and servers on this computer (`localhost`) work either way. From a terminal,
`blender --online-mode` and `--offline-mode` set it for one session.

## Tokens and keys

A Cesium ion token, a Google Map Tiles API key and a Bing Maps key go in *Preferences > Add-ons > OGC 3D
Tiles > Tokens and Keys*, once for every file. They are kept with Blender's preferences, not in the .blend:
a file you send carries none.

- **Cesium ion Token**: every Cesium ion entry and ion imagery overlay uses it.
- **Google Map Tiles API Key**: a Google Photorealistic 3D Tiles URL (`tile.googleapis.com`) with no `key=`,
  an empty one or `key=YOUR_API_KEY` gets it when it is requested. The entry's URL stays as it is, and the
  key is masked (`key=***`) in the messages the add-on prints and shows and in the `tile_url` kept on tile
  objects. Google raster overlays use it too.
- **Bing Maps Key**: Bing Maps raster overlays.

An entry or an overlay can still have its own, saved in the .blend; it wins over the preferences. A tileset's
is its **Token Override**, in its folded **Overrides** (3D Tiles), an overlay's its folded **Token Override**. A `key=` in a Google URL counts as its override.

Files of older versions kept the ion token in the scene. It is still used while the preferences have none,
and the entry says *Token: this file's (older version)* with **Copy to Preferences**. Once the preferences hold
the same token, **Remove from File** takes it out of the .blend. The same two buttons are offered for a Token
Override and for the key in a Google URL. Nothing is copied or removed until you click; the preferences'
own box offers the same copy for the open file.

When a service refuses the token or the key, the entry's row in 3D Tiles shows the error icon and its fields
say which service and what to check, for example *Cesium ion refused the token (401): check it in Preferences
or the Token Override*; the tileset is tried again every 15 s.

## Install the cesium-native backend

The add-on works at once with its pure Python backend, which streams mesh tilesets. The cesium-native
backend is faster, and raster overlays, point clouds, splats, voxels, Cesium ion, the globe and
terrain need it.

1. Open the add-on preferences: Preferences, Add-ons, OGC 3D Tiles. The same button is offered in red
   at the top of the sidebar while the backend is missing.
2. Press **Install cesium-native-python library**, at the top.
3. Restart Blender.

![The add-on preferences: the cesium-native-python row with its version and Reinstall button on top, then the cache and library files, the place search services, and the beta features](/img/preferences.jpg)

No compiler is needed: the button downloads the build that matches your Blender and your system
(Linux x86_64, Windows x64, macOS arm64) and installs it into Blender's own Python.

## From a terminal, or from a checkout

Install a zip from a terminal:

```text
blender --command extension install-file -r user_default -e ogc_3dtiles_streaming-0.6.11.zip
```

Build the zip from a checkout with Blender's own packager:

```text
blender --command extension build --source-dir src/blender_ogc3dtiles --output-dir dist
blender --command extension validate dist/ogc_3dtiles_streaming-0.6.11.zip
```

## Details

- The backend is the `cesium-python` wheel, built from
  [cesium-native-python](https://github.com/calebbuffa/cesium-native-python). By default the add-on
  takes it from the latest release of the
  [jo-chemla fork](https://github.com/jo-chemla/cesium-native-python/releases), whose CI builds
  wheels for CPython 3.11 to 3.13. The repository can be changed in the preferences' folded *Developer* section,
  with *Build* next to a source folder for a local checkout.
- When Blender's own folder cannot be written to (installed under Program Files, or by a system
  package), the wheel goes to your Blender user folder, `scripts/modules`, which Blender reads at
  start. Before, pip put it in a per-user Python folder Blender never reads: the install reported a
  success and the backend was still missing after a restart.
- Windows: Blender 4.2 to 4.5 bundle an old Microsoft C++ runtime. The released Windows wheels are
  built to work with it, on 4.5 and 5.x alike. A wheel built differently is refused on Blender older
  than 5.0, with a message, instead of crashing.
