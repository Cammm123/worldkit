"""Write and serve the interactive 2D world simulator."""

from __future__ import annotations

import functools
import html
import json
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from worldkit.bundle import MANIFEST_NAME, WorldBundle

_TEMPLATE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"><title>worldkit simulator — __NAME__</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>
html,body,#map{height:100%;margin:0;background:#111827;font-family:Inter,system-ui,sans-serif}
.leaflet-control-layers{font-size:13px;box-shadow:0 8px 30px #0004}
.hud{position:fixed;z-index:1000;left:14px;bottom:18px;width:310px;color:#e5eefc;
  background:#111827eF;border:1px solid #ffffff22;border-radius:12px;padding:13px 15px;
  box-shadow:0 12px 35px #0008;backdrop-filter:blur(8px)}
.hud h1{font-size:16px;margin:0 0 3px;color:#fff}.hud .source{font-size:11px;color:#93c5fd;
  margin-bottom:10px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.readout{display:grid;grid-template-columns:1fr 1fr;gap:5px 12px;font:12px ui-monospace,monospace;
  margin:8px 0}.readout span:nth-child(odd){color:#94a3b8}.readout span:nth-child(even){text-align:right}
.row{display:grid;grid-template-columns:80px 1fr 42px;align-items:center;gap:8px;
  margin-top:8px;font-size:12px;color:#cbd5e1}.row input{width:100%}
.help{font-size:11px;line-height:1.45;color:#94a3b8;margin-top:10px}
.hud button{border:1px solid #ffffff22;background:#1e293b;color:#e2e8f0;border-radius:6px;
  padding:5px 8px;cursor:pointer}.hud button:hover{background:#334155}
.vehicle-arrow{width:0;height:0;border-left:10px solid transparent;border-right:10px solid transparent;
  border-bottom:25px solid #f97316;filter:drop-shadow(0 2px 2px #000);transform-origin:50% 60%}
.leaflet-popup-content pre{max-height:280px;overflow:auto;font-size:11px}
@media(max-width:600px){.hud{left:8px;right:8px;bottom:8px;width:auto}}
</style>
</head>
<body>
<div id="map"></div>
<section class="hud">
  <h1>worldkit aerial simulator</h1>
  <div class="source" id="source"></div>
  <div class="readout">
    <span>LAT</span><span id="lat"></span><span>LON</span><span id="lon"></span>
    <span>HEADING</span><span id="heading"></span><span>GSD</span><span id="gsd"></span>
  </div>
  <div class="row"><label for="altitude">Altitude</label><input id="altitude" type="range" min="20" max="1500" value="120" step="10"><output id="altitudeValue"></output></div>
  <div class="row"><label for="speed">Speed</label><input id="speed" type="range" min="5" max="120" value="35" step="5"><output id="speedValue"></output></div>
  <div class="row"><label for="opacity">Imagery</label><input id="opacity" type="range" min="0" max="1" value="1" step="0.05"><output id="opacityValue"></output></div>
  <div class="help"><b>W/S</b> forward/reverse · <b>A/D</b> strafe · <b>Q/E</b> turn · click to relocate<br>
    <button id="clearTrail">Clear trail</button> Use the layer control to compare imagery and OSM vectors.</div>
</section>
<script>
const bbox = __BBOX__;
const layers = __LAYERS__;
const imagery2d = __IMAGERY2D__;

const mapEl = document.getElementById('map');
const ro = new ResizeObserver(() => {
  if (mapEl.clientWidth > 0 && mapEl.clientHeight > 0) { ro.disconnect(); init(); }
});
ro.observe(mapEl);

function init() {
  const bounds = [[bbox[1], bbox[0]], [bbox[3], bbox[2]]];
  const map = L.map('map', {zoomControl:true}).fitBounds(bounds);
  const streets = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom:19, attribution:'&copy; OpenStreetMap contributors'
  });
  let imagery = null;
  const baseLayers = {'OpenStreetMap streets': streets};
  if (imagery2d) {
    imagery = L.tileLayer('imagery2d/{z}/{x}/{y}.' + imagery2d.extension, {
      minNativeZoom:imagery2d.zoom, maxNativeZoom:imagery2d.zoom,
      maxZoom:imagery2d.display_max_zoom,
      bounds:bounds, noWrap:true, attribution:imagery2d.attribution
    });
    baseLayers[imagery2d.provider] = imagery;
    imagery.addTo(map);
  } else {
    streets.addTo(map);
  }

  L.rectangle(bounds, {color:'#ef4444',weight:2,fill:false,dashArray:'6 4'}).addTo(map);
  const styles = {
    buildings:{color:'#ff6b35',weight:1.5,fillOpacity:.25},
    roads:{color:'#38bdf8',weight:2.5}, aeroways:{color:'#c084fc',weight:2},
    water:{color:'#22d3ee',weight:1,fillOpacity:.35},
    landuse:{color:'#4ade80',weight:1,fillOpacity:.12},
    barriers:{color:'#fbbf24',weight:1.5}, power:{color:'#fde047',weight:1.5},
    pois:{color:'#f472b6',weight:1}
  };
  const overlays = {};
  for (const [name, geojson] of Object.entries(layers)) {
    const style = styles[name] || {color:'#fff',weight:1};
    const layer = L.geoJSON(geojson, {
      style, pointToLayer:(f,ll)=>L.circleMarker(ll,{radius:5,...style}),
      onEachFeature:(f,l)=>l.bindPopup('<pre>'+escapeHtml(JSON.stringify(f.properties,null,2))+'</pre>')
    });
    overlays[name + ' (' + geojson.features.length + ')'] = layer;
    if (['buildings','roads','aeroways'].includes(name)) layer.addTo(map);
  }
  L.control.layers(baseLayers, overlays, {collapsed:false}).addTo(map);

  const center = [(bbox[1]+bbox[3])/2, (bbox[0]+bbox[2])/2];
  let position = L.latLng(center[0], center[1]);
  let heading = 0;
  const marker = L.marker(position, {
    zIndexOffset:1000,
    icon:L.divIcon({className:'',html:'<div class="vehicle-arrow"></div>',iconSize:[20,25],iconAnchor:[10,13]})
  }).addTo(map);
  const footprint = L.circle(position,{radius:84,color:'#fb923c',weight:1,fillOpacity:.07,dashArray:'4 4'}).addTo(map);
  const trailPoints = [position];
  const trail = L.polyline(trailPoints,{color:'#fb923c',weight:2,opacity:.85}).addTo(map);
  const pressed = new Set();

  const altitude = document.getElementById('altitude');
  const speed = document.getElementById('speed');
  const opacity = document.getElementById('opacity');
  const source = imagery2d
    ? imagery2d.provider + dateText(imagery2d.capture_dates)
    : 'OSM vectors only';
  document.getElementById('source').textContent = source;
  document.getElementById('gsd').textContent = imagery2d ? imagery2d.meters_per_pixel + ' m/px' : 'n/a';

  function updateHud() {
    document.getElementById('lat').textContent = position.lat.toFixed(6);
    document.getElementById('lon').textContent = position.lng.toFixed(6);
    document.getElementById('heading').textContent = Math.round((heading+360)%360) + '°';
    document.getElementById('altitudeValue').textContent = altitude.value + 'm';
    document.getElementById('speedValue').textContent = speed.value + 'm/s';
    document.getElementById('opacityValue').textContent = Math.round(opacity.value*100) + '%';
    footprint.setRadius(Number(altitude.value) * .7);
    const arrow = marker.getElement()?.querySelector('.vehicle-arrow');
    if (arrow) arrow.style.transform = `rotate(${heading}deg)`;
  }
  function place(latlng, append=true) {
    position = L.latLng(
      Math.max(bbox[1],Math.min(bbox[3],latlng.lat)),
      Math.max(bbox[0],Math.min(bbox[2],latlng.lng))
    );
    marker.setLatLng(position); footprint.setLatLng(position);
    if (append) { trailPoints.push(position); trail.setLatLngs(trailPoints); }
    updateHud();
  }

  for (const input of [altitude,speed,opacity]) input.addEventListener('input',()=>{
    if (imagery) imagery.setOpacity(Number(opacity.value)); updateHud();
  });
  document.getElementById('clearTrail').addEventListener('click',()=>{
    trailPoints.splice(0,trailPoints.length,position); trail.setLatLngs(trailPoints);
  });
  map.on('click', event=>place(event.latlng));
  window.addEventListener('keydown', event=>{
    if ('wasdq e'.replaceAll(' ','').includes(event.key.toLowerCase())) {
      pressed.add(event.key.toLowerCase()); event.preventDefault();
    }
  });
  window.addEventListener('keyup', event=>pressed.delete(event.key.toLowerCase()));
  window.addEventListener('blur', ()=>pressed.clear());

  let last = performance.now(), trailClock = 0;
  function frame(now) {
    const dt = Math.min((now-last)/1000,.1); last = now;
    const turn = (pressed.has('e')?1:0) - (pressed.has('q')?1:0);
    heading = (heading + turn*70*dt + 360) % 360;
    const forward = (pressed.has('w')?1:0) - (pressed.has('s')?1:0);
    const strafe = (pressed.has('d')?1:0) - (pressed.has('a')?1:0);
    if (forward || strafe) {
      const radians = heading*Math.PI/180, distance = Number(speed.value)*dt;
      const north = (Math.cos(radians)*forward-Math.sin(radians)*strafe)*distance;
      const east = (Math.sin(radians)*forward+Math.cos(radians)*strafe)*distance;
      const next = L.latLng(position.lat+north/111320,
        position.lng+east/(111320*Math.cos(position.lat*Math.PI/180)));
      trailClock += dt;
      place(next, trailClock>=.25);
      if (trailClock>=.25) trailClock=0;
    } else if (turn) updateHud();
    requestAnimationFrame(frame);
  }
  updateHud(); requestAnimationFrame(frame);
}

function dateText(dates) { return dates && dates.length ? ' · captured ' + dates.join(', ') : ''; }
function escapeHtml(value) {
  return value.replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
</script>
</body>
</html>
"""


def write_preview(bundle: WorldBundle) -> Path:
    """Write a self-contained-data simulator page into ``bundle``."""
    layers: dict[str, dict] = {}
    osm_dir = bundle.root / "osm"
    if osm_dir.is_dir():
        for path in sorted(osm_dir.glob("*.geojson")):
            layers[path.stem] = json.loads(path.read_text())
    imagery = bundle.manifest["layers"].get("imagery2d")
    imagery_config = None
    if imagery:
        imagery_config = {
            "zoom": imagery["zoom"],
            "meters_per_pixel": imagery["meters_per_pixel"],
            "provider": imagery["provider"],
            "capture_dates": imagery.get("capture_dates", []),
            "attribution": imagery.get("attribution")
            or next(
                (
                    item
                    for item in bundle.manifest["attribution"]
                    if "imagery" in item.lower()
                ),
                imagery["provider"],
            ),
        }
        imagery_config["extension"] = imagery["extension"]
        imagery_config["display_max_zoom"] = max(22, imagery["zoom"])
    page = (
        _TEMPLATE.replace("__NAME__", html.escape(bundle.aoi.name.split(",")[0]))
        .replace("__BBOX__", _script_json(bundle.aoi.bbox.as_list()))
        .replace("__LAYERS__", _script_json(layers))
        .replace("__IMAGERY2D__", _script_json(imagery_config))
    )
    path = bundle.root / "preview.html"
    path.write_text(page)
    return path


def serve_simulator(
    bundle_root: Path | str,
    *,
    port: int = 8000,
    open_browser: bool = True,
) -> None:
    """Serve a bundle locally and optionally open its simulator page."""
    root = Path(bundle_root).resolve()
    if not (root / MANIFEST_NAME).is_file():
        raise SystemExit(f"not a worldkit bundle: {root}")
    if not (root / "preview.html").is_file():
        bundle = WorldBundle.load(root)
        write_preview(bundle)

    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(root))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    url = f"http://127.0.0.1:{server.server_port}/preview.html"
    print(f"worldkit simulator: {url}", flush=True)
    print("press Ctrl-C to stop", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _script_json(value: object) -> str:
    return json.dumps(value).replace("</", "<\\/")
