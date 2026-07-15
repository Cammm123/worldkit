"""Write a self-serve Leaflet preview page into a bundle.

Opens directly in a browser (Leaflet from CDN, basemap streamed from OSM —
the preview is a sanity check, not part of the offline bundle contract).
Shows the bundle's OSM vector layers and, when present, the downloaded 2D
tile pyramid. 3D caches are best inspected in a 3D Tiles viewer instead.
"""

from __future__ import annotations

import json
from pathlib import Path

from worldkit.bundle import WorldBundle

_TEMPLATE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"><title>worldkit preview — __NAME__</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>html,body,#map{height:100%;margin:0} .legend{background:#fff;padding:6px 10px;
border-radius:4px;font:12px/1.6 sans-serif;box-shadow:0 1px 4px rgba(0,0,0,.3)}</style>
</head>
<body>
<div id="map"></div>
<script>
const bbox = __BBOX__;   // [west, south, east, north]
const layers = __LAYERS__; // {name: geojson}
const imagery2d = __IMAGERY2D__; // null or {zoom, extension}

// Build the map only once the container has real pixels — embedded panes and
// slow CSS can leave #map at 0x0 on load, which Leaflet never recovers from.
const mapEl = document.getElementById('map');
const ro = new ResizeObserver(() => {
  if (mapEl.clientWidth > 0 && mapEl.clientHeight > 0) { ro.disconnect(); init(); }
});
ro.observe(mapEl);

function init() {
const map = L.map('map');
map.fitBounds([[bbox[1], bbox[0]], [bbox[3], bbox[2]]]);
L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',
  {maxZoom: 19, attribution: '&copy; OpenStreetMap contributors'}).addTo(map);
if (imagery2d) {
  L.tileLayer('imagery2d/{z}/{x}/{y}.' + imagery2d.extension, {
    minNativeZoom: imagery2d.zoom, maxNativeZoom: imagery2d.zoom, maxZoom: 21,
    attribution: 'bundle imagery'}).addTo(map);
}
L.rectangle([[bbox[1], bbox[0]], [bbox[3], bbox[2]]],
  {color:'#d33', weight:2, fill:false, dashArray:'6 4'}).addTo(map);

const styles = {
  buildings:{color:'#c05020',weight:1,fillOpacity:.35},
  roads:{color:'#3060c0',weight:2},
  aeroways:{color:'#8040a0',weight:2},
  water:{color:'#2090c0',weight:1,fillOpacity:.4},
  landuse:{color:'#409040',weight:1,fillOpacity:.15},
  barriers:{color:'#806040',weight:1},
  power:{color:'#a0a020',weight:1},
  pois:{color:'#c02080',weight:1},
};
const control = L.control.layers(null, null, {collapsed:false}).addTo(map);
for (const [name, geojson] of Object.entries(layers)) {
  const style = styles[name] || {weight:1};
  const layer = L.geoJSON(geojson, {
    style, pointToLayer: (f, ll) => L.circleMarker(ll, {radius:4, ...style}),
    onEachFeature: (f, l) =>
      l.bindPopup('<pre>'+JSON.stringify(f.properties, null, 1)+'</pre>'),
  });
  control.addOverlay(layer, name + ' (' + geojson.features.length + ')');
  if (name === 'buildings' || name === 'roads' || name === 'aeroways') layer.addTo(map);
}
}
</script>
</body>
</html>
"""


def write_preview(bundle: WorldBundle) -> Path:
    layers: dict[str, dict] = {}
    osm_dir = bundle.root / "osm"
    if osm_dir.is_dir():
        for path in sorted(osm_dir.glob("*.geojson")):
            layers[path.stem] = json.loads(path.read_text())
    imagery2d = bundle.manifest["layers"].get("imagery2d")
    html = (
        _TEMPLATE.replace("__NAME__", bundle.aoi.name.split(",")[0])
        .replace("__BBOX__", json.dumps(bundle.aoi.bbox.as_list()))
        .replace("__LAYERS__", json.dumps(layers))
        .replace(
            "__IMAGERY2D__",
            json.dumps(
                {"zoom": imagery2d["zoom"], "extension": imagery2d["extension"]}
                if imagery2d
                else None
            ),
        )
    )
    path = bundle.root / "preview.html"
    path.write_text(html)
    return path
