# worldkit

Build a self-contained **world bundle** for any city: OpenStreetMap vectors
plus, depending on your platform's altitude and memory budget, either **2D
aerial imagery** (public-domain USDA NAIP in the continental US, or Cesium
ion) or a **regional 3D photorealistic cache**
(Google Map Tiles API, Photorealistic 3D Tiles).

| Your agent | Mode | Imagery source | Why |
|---|---|---|---|
| Quadruped / ground robot | `3d` | Google Photorealistic 3D Tiles (**streamed**) | needs building geometry at street level |
| Fixed-wing / high-altitude drone | `2d` | USDA NAIP or Cesium ion aerial tiles | at 1500 ft, 3D meshes waste memory |
| Planner / prior-only pipelines | `osm` | none | vectors are enough |

Google's terms allow the 3D mesh to be *live-streamed for visualization
only* — no bulk download, no offline bundles. Mode `3d` therefore
provisions a streaming session (config, viewer, caching proxy) instead of
storing tiles; see "3D streaming" below.

Every mode always includes the OSM vector layers (buildings, roads, aeroways,
water, landuse, barriers, power, POIs) — those are the semantic priors an
agentic navigation stack reasons over; the imagery is the world it perceives.

## Install

```bash
pip install -e .            # from this directory; only dependency is requests
```

## Credentials

| Mode | Env var | Where to get it |
|---|---|---|
| `osm` | — | none needed |
| `2d --imagery-source naip` | — | none needed (continental US only) |
| `2d --imagery-source cesium` | `CESIUM_ION_TOKEN` | ion.cesium.com → Access Tokens |
| `3d`  | `GOOGLE_MAPS_API_KEY` | Google Cloud console, enable **Map Tiles API** |

## Quick start — California City

```bash
# 1. Vectors only, mission-sized area around the town center (no keys)
worldkit fetch "California City, CA" \
    --center 35.12255,-117.967083 --radius 1.5km \
    --out bundles/california_city

# 2a. Best quality (default): add Cesium ion aerial tiles at z18 (~0.5 m/px)
CESIUM_ION_TOKEN=... worldkit fetch "California City, CA" \
    --center 35.12255,-117.967083 --radius 1.5km --mode 2d \
    --out bundles/california_city

# 2b. Alternative for free / no-token / redistributable bundles (US only):
worldkit fetch "California City, CA" \
    --center 35.12255,-117.967083 --radius 1.5km \
    --mode 2d --imagery-source naip \
    --out bundles/california_city

# 3. Robot dog in the city: provision streamed Google 3D tiles
GOOGLE_MAPS_API_KEY=... worldkit fetch "California City, CA" \
    --center 35.12255,-117.967083 --radius 1.5km --mode 3d \
    --out bundles/california_city
```

Launch the interactive 2D simulator to inspect the imagery, toggle vector
layers, adjust imagery opacity, and fly a marker over the bundle with WASD:

```bash
worldkit simulate bundles/california_city
```

You can also open `preview.html` directly. Inspect `manifest.json` (or
`worldkit info <bundle>`) for bbox, ENU origin, layer inventory, imagery
capture dates, and required attribution.

Without `--radius`, the geocoded administrative boundary is used — for
California City that is ~46 x 29 km (third-largest city in California by
land area), so prefer an explicit radius or `--bbox` for mission areas.

## Bundle layout

```
bundles/california_city/
  manifest.json           # area, ENU origin, layers, attribution, provenance
  osm/buildings.geojson   # + roads, aeroways, water, landuse, pois, ...
  imagery2d/17/x/y.jpg    # web-mercator XYZ pyramid level   (mode 2d)
  imagery3d/streaming.json  # how to stream the 3D world       (mode 3d)
  imagery3d/view3d.html     # CesiumJS viewer (bring your own key)
  imagery3d/cache/          # ephemeral proxy cache — never ship this
  preview.html
```

## 2D aerial imagery

worldkit ships two providers for `--mode 2d`. Default is Cesium ion at z18 for
the sharpest global imagery; NAIP is the free escape hatch for US-only work.

| Source | Cost | Coverage | Redistributable |
|---|---|---|---|
| `cesium` (default) | paid Cesium ion plan | Worldwide | No |
| `naip` | free — no key | Continental US only | Yes — U.S. public domain |

### Cesium ion — default, worldwide

`--imagery-source cesium` (the default) fetches Bing / provider mosaics
through a Cesium ion token (`CESIUM_ION_TOKEN` or `--ion-token`). The default
zoom of 18 gives ~0.5 m/px — noticeably sharper than z17 and enough resolution
for low-altitude flight or ground-vehicle perception. Bump to `--zoom 19`
(~0.25 m/px) for even sharper imagery at 16x the tile count; drop to
`--zoom 17` (~1 m/px) if you're bandwidth-constrained.

Trade-offs:

- **Needs an ion token.** Sign up at ion.cesium.com and generate a token
  with `assets:read` scope covering all assets.
- **Non-redistributable.** Cesium imagery stays subject to your ion plan's
  terms; bundles are marked `"redistributable": false` in the manifest, and
  each recipient needs their own key.
- **Global coverage, but quality varies.** Urban and developed areas have
  z18–z19 tiles. Remote/rural regions may only reach z16–z17; the fetch
  will hard-error if the requested zoom isn't baked for that area, so you
  can retry lower.

### NAIP — free, U.S. only

`--imagery-source naip` requests the latest USDA National Agriculture Imagery
Program mosaic from USDA's public ImageServer, converts it to aligned local
Web Mercator XYZ tiles, and records every acquisition date intersecting the
area in `manifest.json`. Because NAIP is public domain, bundles built with
it are freely shareable with USDA attribution.

Use NAIP when:

- **You don't have an ion token** — NAIP needs no credentials.
- **You need to redistribute the bundle** — publish as a benchmark, share
  with a team, use in a paper. Cesium bundles you can't share.
- **You're doing US agricultural / rural work** — NAIP's leaf-on summer
  captures with known dates are often better than Bing for vegetation.

Limits: US only (worldkit refuses areas outside CONUS), 2-3 year refresh
cadence per state, and the resolution ceiling is roughly 1 m/px at z17.

## 3D streaming

Mode `3d` stores **no Google content** in the bundle. It writes
`streaming.json` (root tileset URL + auth contract) and `view3d.html`, and
validates your key against the root tileset. At runtime you have two options:

- **Direct**: point CesiumJS / `3d-tiles-renderer` (three.js) / Cesium for
  Unreal-Unity-Omniverse at
  `https://tile.googleapis.com/v1/3dtiles/root.json?key=$GOOGLE_MAPS_API_KEY`.
  Open `view3d.html?key=...` for a quick look.
- **Proxy**: `worldkit serve3d <bundle> --port 8787`, then point the engine at
  `http://127.0.0.1:8787/v1/3dtiles/root.json` (no key in the URL). The proxy
  injects your key and keeps a disk cache that honours each tile's
  `Cache-Control` header — the performance caching Google's terms allow — so
  repeated runs over the same city are fast and cheap. Entries expire
  automatically; `imagery3d/cache/` is ephemeral and must not be shipped.

Keep Google's on-screen attribution visible in whatever client you use
(`view3d.html` and the Cesium engine plugins do this for you).

## Python API

```python
from worldkit import geocode, fetch_osm, WorldBundle
from worldkit.imagery import download_naip_imagery, provision_3d_streaming

aoi = geocode("California City, CA", radius_m=1500, center=(35.12255, -117.967083))
bundle = WorldBundle.create("bundles/california_city", aoi)
bundle.write_osm_layers(fetch_osm(aoi.bbox))
download_naip_imagery(bundle, zoom=17)  # or provision_3d_streaming(bundle)
bundle.save()
```

## Licensing / attribution

Keys are always the *user's own* (`GOOGLE_MAPS_API_KEY` / `CESIUM_ION_TOKEN`,
or `--api-key` / `--ion-token`); worldkit never embeds credentials in a
bundle, and each user's provider agreement travels with their key.

- **OSM layers are ODbL** — freely redistributable with attribution. Bundles
  containing only `osm/` (mode `osm`) can be shared as benchmark artifacts.
- **USDA NAIP imagery is U.S. public domain** and can be stored and shared.
  worldkit retains USDA attribution plus capture dates in the manifest.
- **Google 3D Tiles**: the [Map Tiles API policies](https://developers.google.com/maps/documentation/tile/policies)
  restrict content to live-streamed visualization — no bulk pre-fetch,
  offline bundles, redistribution, or severing the connection. worldkit
  never stores the mesh: mode `3d` provisions streaming, and the `serve3d`
  proxy caches only per each response's `Cache-Control` header (with a
  `NOTICE.txt` marking the cache ephemeral). Bundles therefore stay
  shareable — the Google content stays on Google's servers.
- **Cesium ion / Bing imagery**: governed by your ion plan's terms; also
  marked `"redistributable": false`.

Building features carry a `worldkit:height_m` estimate (explicit `height`
tag, else `building:levels` x 3 m, else 4 m) so a fully-open 2.5D extruded
world can be built from the OSM layer alone when photorealistic tiles are
unavailable or their terms don't fit.

## Consuming from WORLDS

A bundle is deliberately plain files: a WORLDS `custom_world` plugin (or the
CityNav-style bake scripts) can read `osm/*.geojson` as priors and the
imagery as the sensor world without importing worldkit at runtime.
