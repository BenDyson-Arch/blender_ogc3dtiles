---
title: "Slide decks"
description: "Two presentations of the add-on, live in the page with a presenter view, and as PDFs"
---

Two decks, written as React pages with [open-slide](https://github.com/1weiho/open-slide) in the
repository's `slides/` folder, in the style of the open-geodata-catalog and Terrain Viewer decks.
They reuse this site's screenshots and are deployed with it. The PDFs are on the
[Media: slide decks](https://github.com/Iconem/blender_ogc3dtiles/releases/tag/slide-decks) release.

| Deck | What it covers | Live | PDF |
|---|---|---|---|
| **3D Tiles, streamed into Blender** · 39 pages | why, how it works, tiles as Blender objects, what streams, level of detail, the scene origin and a day on the Trinité, X-ray on splats, cameras with their top views, clipping, splats, a server's datasets on the globe, the sidebar, the shared shader, point clouds and adaptive point size, tile bounds, the beauty pass, tilt-shift on the Pantheon, converged animation, files and export, raster overlays, the Image Plane and its coarser mesh, terrain, entries, metadata, voxels, a tile's build step by step, glTF to Blender, datasets tested, install | [present](https://blender-3dtiles.iconem.com/slides/s/blender-3dtiles/) | [blender-3dtiles.pdf](https://github.com/Iconem/blender_ogc3dtiles/releases/download/slide-decks/blender-3dtiles.pdf) |
| **Under the hood** · 16 pages | the three layers, one tick of the modal operator, where the time goes, the two backends, the tile preparer, glTF to Blender, shared node groups, clipping in three layers, view states for each camera, the cesium-native-python wheels, tests and releases | [present](https://blender-3dtiles.iconem.com/slides/s/under-the-hood/) | [under-the-hood.pdf](https://github.com/Iconem/blender_ogc3dtiles/releases/download/slide-decks/under-the-hood.pdf) |

<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px">
<img src="/img/slides-blender-3dtiles.jpg" alt="3D Tiles, streamed into Blender: the cover" />
<img src="/img/slides-under-the-hood.jpg" alt="Under the hood: the cover" />
</div>

A cover opens its deck in a new tab. Each deck is also live below, as open-slide shows it: the pages
down the side, the current one large, and **Present** at the top to play it full screen. Click a deck
to give it the keys, then the arrows move through it. A deck loads only when you scroll near it.

## 3D Tiles, streamed into Blender

<iframe src="/slides/s/blender-3dtiles/" title="3D Tiles, streamed into Blender"></iframe>

## Under the hood

<iframe src="/slides/s/under-the-hood/" title="Under the hood"></iframe>

## Presenting

Open a deck, then **F** for full screen and **P** for the presenter window: the current slide, the
next one, the speaker notes and a timer, kept in step with the audience window (both in the same
browser). Arrows, Space or Page Down move on; **O** shows every page. Every page has speaker notes.
The presenter window also opens at `.../s/<deck>/presenter/`.

The online decks are read-only: the inspector, its comments and the inline text edits write back to
the slide sources, so they only run with `pnpm dev` on a checkout.

## Working on them

`slides/` is a pnpm project of its own, next to `site/`:

```bash
pnpm --dir slides install
pnpm --dir slides dev       # the editor, with inspector and comments: http://localhost:3211
pnpm --dir slides static    # the static site as it will be online: http://localhost:4180/blender_ogc3dtiles/slides/
pnpm --dir slides pdf       # the static site and one PDF per deck, in slides/.site/
pnpm --dir slides shots     # the cover of each deck as docs/img/slides-<deck>.jpg, for this page (static site up)
```

Each deck is one file, `slides/slides/<deck>/index.tsx`: one React component per page, the speaker
notes in `notes`. The screenshots are the repository's `docs/img`, shown by URL
(`slides/assets/shots.ts`): the deployed decks read them from this site's `/img/`, the dev and static
servers serve the folder themselves, so the repository holds each picture once. A push to `main` that
touches `slides/`, `site/` or `docs/` runs the *docs site* workflow, which builds both and deploys
them to GitHub Pages, and replaces the PDFs on the `slide-decks` release. Neither the built decks nor the
PDFs are ever committed.
