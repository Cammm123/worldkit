# worldkit

Build a reproducible 2D simulation bundle for an area of interest:

- OpenStreetMap vectors for semantic priors such as roads, buildings,
  aeroways, water, land use, barriers, power features, and points of interest.
- Persisted natural-color aerial imagery aligned to Web Mercator XYZ tiles.

The default imagery policy is NOAA-first. Worldkit looks for a qualifying NOAA
Digital Coast mission that covers the complete area. If discovery, coverage, or
tile production fails, it discards the NOAA staging output and builds the entire
imagery layer from USDA NAIP instead. A finished bundle never mixes providers.

No credentials are required.

## Install

From this repository:

```bash
python -m pip install -e .
```

For development:

```bash
python -m pip install -e '.[dev]'
pytest
```

The core install includes the raster dependencies needed for both imagery
sources.

## Quick start

Build a coastal benchmark where high-resolution NOAA coverage is expected:

```bash
worldkit fetch "Long Beach, CA" \
    --center 33.7701,-118.1937 --radius 1.5km \
    --out bundles/long_beach
```

Build an inland benchmark. The same default command automatically uses NAIP if
NOAA has no mission covering the complete area:

```bash
worldkit fetch "California City, CA" \
    --center 35.12255,-117.967083 --radius 1.5km \
    --out bundles/california_city
```

Inspect the recorded source, resolution, capture information, and fallback
provenance:

```bash
worldkit info bundles/long_beach
```

Open the interactive simulator:

```bash
worldkit simulate bundles/long_beach
```

Add `--no-open` if a browser should not be opened, or `--port 8010` to choose
the HTTP preview port.

To label features manually against the aerial imagery and OSM overlays, open
the same viewer in labeling mode:

```bash
worldkit simulate bundles/long_beach --label
```

Click a feature, enter only the attributes you have verified, and save. Labels
are written as GeoJSON points to `labels.geojson` in the bundle. The page also
offers a download button for a portable backup. Existing labels are loaded when
labeling mode starts; clicking a label edits it. The labeling UI suggests useful
categories but never assigns a category or visual attribute automatically.
An optional referring instruction can be attached for downstream benchmark
tooling; worldkit records it verbatim and does not synthesize one.
At zoom 17 and closer, a toggleable `street names` overlay labels named roads
directly from the bundle's OSM data while aerial imagery remains visible.

## Fetch command

```text
worldkit fetch PLACE
    [--bbox WEST,SOUTH,EAST,NORTH]
    [--center LAT,LON --radius DISTANCE]
    [--imagery-source auto|noaa|naip]
    [--zoom Z]
    [--max-tiles N]
    [--out DIRECTORY]
```

`PLACE` is geocoded when `--bbox` is absent. With an explicit bounding box it
is still used as the bundle's display name. A radius accepts values such as
`800m` or `1.5km`. Prefer a mission-sized radius or bounding box: a city's
administrative boundary can be far larger than the intended test area.

Imagery selection:

| Value | Behavior |
|---|---|
| `auto` | Default. Require complete NOAA coverage; otherwise use NAIP for the complete area. |
| `noaa` | Require NOAA and fail clearly if no qualifying mission covers the complete area. |
| `naip` | Bypass NOAA and use NAIP directly; the default is z19. |

`--zoom` overrides source-derived selection. If it is omitted, NOAA uses the
mission's native ground sample distance and NAIP uses z19. An explicit zoom is
also honored if the default policy falls back to NAIP.

`--max-tiles` sets a hard tile-count ceiling. This is useful when experimenting
with a larger area or a finer zoom; each additional zoom level requires roughly
four times as many tiles for the same footprint.

## Resolution and image quality

For NOAA, zoom is derived from native ground sample distance rather than fixed.
At latitude `lat`, Web Mercator ground resolution is approximately:

```text
meters_per_pixel = 156543.03392 * cos(lat) / 2^zoom
```

Worldkit chooses the first zoom whose ground resolution preserves the mission's
native pixel spacing. For example, a 0.25 m mission around Long Beach maps to
z19 at about 0.25 m/px. A 0.5 m mission normally maps to z18 in that region.

Choosing a finer zoom than the native imagery does not reveal more scene
detail. It resamples the same source pixels, increases storage and processing,
and can make benchmark size misleading. For sim-to-real work, capture date,
native GSD, orthorectification accuracy, season, shadows, and sensor appearance
matter at least as much as the XYZ zoom number.

Worldkit writes lossless PNG tiles. This avoids adding JPEG artifacts during
reprojection and preserves transparent edge pixels where required.

## NOAA Digital Coast

Worldkit queries the [NOAA Data Access Viewer](https://coast.noaa.gov/digitalcoast/tools/dav.html)
mission catalog, selects NOAA-provided natural-color imagery with at least three
bands, verifies complete area coverage from its item footprints, and reads the
source rasters referenced by NOAA's STAC metadata. The source files are
reprojected into aligned XYZ PNG tiles.

NOAA's [high-resolution imagery overview](https://coast.noaa.gov/digitalcoast/data/highresortho.html)
describes products ranging roughly from 0.1 to 1 meter resolution. Coverage is
coastal and non-contiguous rather than nationwide; the Data Access Viewer lists
coastal areas of the contiguous United States, Alaska, Hawaii, and territories.
The public [imagery raster and STAC index](https://coast.noaa.gov/htdata/raster1/)
shows the available missions, geography, metadata, and item catalogs.

The complete-area requirement matters for benchmark consistency. A mission
that intersects only part of the requested bounding box is rejected. Under the
default policy, worldkit then produces every imagery tile from NAIP. With
`--imagery-source noaa`, the same condition is an error instead.

## USDA NAIP fallback

NAIP provides a stable conterminous-U.S. baseline when NOAA coverage is absent
or unusable. Worldkit queries USDA's current mosaic, obtains acquisition dates
for the requested area, and exports aligned PNG tiles at z19 by default. The
service advertises approximately 0.3 m pixels, so z19 preserves that source
detail across the conterminous United States; finer zooms mostly upsample it.

NAIP resolution and acquisition year vary by state and campaign. Raising the
zoom can be useful for alignment with another dataset, but it cannot add detail
beyond the source GSD. Use `--zoom` only when the benchmark requires a specific
tile grid.

If the area is outside both usable NOAA coverage and the NAIP service extent,
the fetch fails with the reasons from both attempts instead of producing an
incomplete bundle.

## Atomic output and provenance

Imagery is rendered into a staging directory first. Worldkit promotes it to the
bundle only after coverage checks and all requested tiles succeed. If NOAA
fails, its staged files are removed before NAIP begins. This guarantees that
the final `imagery2d/` tree has one source and a complete tile set.

`manifest.json` records enough information to audit source selection, including:

- the requested policy and selected provider;
- whether fallback occurred and its reason;
- mission or service identifiers and source URLs;
- mission year, source timestamps, native GSD, chosen zoom, and meters per pixel;
- tile count, byte count, content digest, attribution, and rights metadata.

Use `worldkit info BUNDLE` to print the manifest without opening the simulator.

## Bundle layout

```text
bundles/long_beach/
  manifest.json              # area, ENU origin, layers, provenance, attribution
  osm/
    buildings.geojson
    roads.geojson
    aeroways.geojson
    water.geojson
    landuse.geojson
    barriers.geojson
    power.geojson
    pois.geojson
  imagery2d/
    <zoom>/<x>/<y>.png       # persisted natural-color XYZ tiles
  preview.html               # interactive map and coordinate inspector
  labels.geojson             # optional user-authored point labels
```

The bundle contains plain files. Consumers can read the GeoJSON priors,
manifest origin and bounding box, and `imagery2d/{z}/{x}/{y}.png` without
importing worldkit at run time.

## Rights and attribution

- OpenStreetMap data is available under the ODbL; follow the
  [OpenStreetMap attribution guidance](https://www.openstreetmap.org/copyright).
- The NOAA National Ocean Service says most NOAA information is public domain
  unless specifically noted, requests NOAA credit, and prohibits implying
  government endorsement. See its
  [reuse and credit guidance](https://oceanservice.noaa.gov/about/faq.html).
  Worldkit records the selected mission's own metadata and rights marker; those
  mission-specific terms remain authoritative.
- USDA's official NAIP dataset record identifies the imagery as
  [U.S. Public Domain](https://agdatacommons.nal.usda.gov/articles/dataset/NAIP_Digital_Ortho_Photo_Image_Geospatial_Data_Presentation_Form_remote-sensing_image/24664908).
  Worldkit retains USDA attribution and intersecting acquisition dates in the
  manifest.

Keep `manifest.json` with any distributed benchmark so recipients retain
the source, capture, rights, and attribution record.

## Development checks

Run the full suite before submitting a change:

```bash
pytest
```

Useful command-surface checks:

```bash
worldkit --help
worldkit fetch --help
worldkit info --help
worldkit simulate --help
```
