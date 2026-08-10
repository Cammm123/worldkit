"""Write and serve the interactive 2D world simulator."""

from __future__ import annotations

import html
import json
import math
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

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
.label-panel{position:fixed;z-index:1000;left:14px;bottom:18px;width:340px;max-height:calc(100% - 56px);
  overflow:auto;color:#e5eefc;background:#111827f2;border:1px solid #ffffff22;border-radius:12px;
  padding:14px 16px;box-shadow:0 12px 35px #0008;backdrop-filter:blur(8px)}
.label-panel h1{font-size:16px;margin:0 0 3px;color:#fff}.label-panel .subhead{font-size:11px;
  line-height:1.45;color:#94a3b8;margin-bottom:12px}.label-panel label{display:block;color:#cbd5e1;
  font-size:11px;margin:9px 0 3px}.label-panel input,.label-panel textarea{box-sizing:border-box;width:100%;
  border:1px solid #ffffff25;background:#0f172a;color:#f8fafc;border-radius:6px;padding:7px 8px;
  font:12px Inter,system-ui,sans-serif}.label-panel textarea{min-height:58px;resize:vertical}
.label-panel input:focus,.label-panel textarea:focus{outline:2px solid #38bdf880;border-color:#38bdf8}
.label-panel .coords{font:11px ui-monospace,monospace;color:#93c5fd;margin:8px 0}
.label-actions{display:flex;gap:7px;flex-wrap:wrap;margin-top:11px}.label-actions button{border:1px solid #ffffff22;
  background:#1e293b;color:#e2e8f0;border-radius:6px;padding:6px 9px;cursor:pointer}
.label-actions button.primary{background:#0369a1;border-color:#38bdf8}.label-actions button.danger{color:#fecaca}
.label-actions button:disabled{opacity:.42;cursor:default}.label-status{font-size:11px;min-height:16px;
  color:#94a3b8;margin-top:8px}.label-count{color:#7dd3fc}.manual-label{filter:drop-shadow(0 1px 2px #000)}
.review-box{background:#451a03;border:1px solid #f59e0b88;border-radius:7px;color:#fde68a;
  font-size:11px;line-height:1.4;margin:8px 0;padding:8px 10px}.review-box strong{color:#fef3c7}
.review-box ul{margin:5px 0 0;padding-left:17px}.review-box li+li{margin-top:4px}.attention-count{color:#fbbf24}
[hidden]{display:none!important}
.vehicle-arrow{width:0;height:0;border-left:10px solid transparent;border-right:10px solid transparent;
  border-bottom:25px solid #f97316;filter:drop-shadow(0 2px 2px #000);transform-origin:50% 60%}
.leaflet-popup-content pre{max-height:280px;overflow:auto;font-size:11px}
.street-label-anchor{display:none}.street-name-label{background:#0f172acc;border:0;border-radius:4px;
  box-shadow:0 1px 4px #000b;color:#fff;font:600 11px/1.2 Inter,system-ui,sans-serif;
  padding:2px 5px;text-shadow:0 1px 2px #000;white-space:nowrap}
.street-name-label:before{display:none}
@media(max-width:600px){.hud,.label-panel{left:8px;right:8px;bottom:8px;top:auto;width:auto;max-height:55%}}
</style>
</head>
<body>
<div id="map"></div>
<section class="hud" id="simulatorHud">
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
<section class="label-panel" id="labelPanel" hidden>
  <h1>manual feature labels</h1>
  <div class="subhead">Click the imagery to add a point. Nothing is classified automatically.
    Enter only what you have personally verified; OSM layers are context.</div>
  <div id="labelEmpty">Select a point or an existing label to begin.</div>
  <form id="labelForm" hidden>
    <div class="coords" id="labelCoords"></div>
    <div class="review-box" id="reviewBox" hidden>
      <strong>Attention needed</strong><ul id="reviewIssues"></ul>
    </div>
    <label for="labelCategory">Category (required)</label>
    <input id="labelCategory" list="categorySuggestions" required autocomplete="off" placeholder="e.g. house, car, swimming pool">
    <datalist id="categorySuggestions">
      <option value="building"><option value="house"><option value="shed"><option value="barn">
      <option value="trailer"><option value="car"><option value="airplane"><option value="shipping container">
      <option value="swimming pool"><option value="sports court"><option value="playing field"><option value="pond">
      <option value="footbridge"><option value="riding pen"><option value="building pad"><option value="solar panels">
    </datalist>
    <label for="labelName">Name or identity (optional)</label>
    <input id="labelName" autocomplete="off" placeholder="e.g. eastern trailer behind Rite Aid">
    <label for="labelColor">Color (optional, only when verified)</label>
    <input id="labelColor" autocomplete="off" placeholder="e.g. red">
    <label for="labelAttributes">Other verified attributes (comma-separated)</label>
    <input id="labelAttributes" autocomplete="off" placeholder="e.g. round, detached, 3 roof sections">
    <label for="labelInstruction">Referring instruction (optional)</label>
    <textarea id="labelInstruction" placeholder="A downstream task can consume this exact, manually verified description"></textarea>
    <label for="labelNotes">Notes</label>
    <textarea id="labelNotes" placeholder="Disambiguation or verification notes"></textarea>
    <div class="label-actions">
      <button class="primary" type="submit">Save label</button>
      <button id="resolveReview" type="button">Mark review resolved</button>
      <button id="cancelLabel" type="button">Cancel</button>
      <button class="danger" id="deleteLabel" type="button">Delete</button>
    </div>
  </form>
  <div class="label-actions">
    <button id="nextAttention" type="button">Next attention item</button>
    <button id="downloadLabels" type="button">Download GeoJSON</button>
  </div>
  <div class="label-status"><span class="label-count" id="labelCount">0 labels</span> ·
    <span class="attention-count" id="attentionCount">0 need attention</span> ·
    <span id="labelStatus">Loading…</span></div>
</section>
<script>
const bbox = __BBOX__;
const layers = __LAYERS__;
const imagery2d = __IMAGERY2D__;
const labelMode = new URLSearchParams(window.location.search).get('mode') === 'label';

document.getElementById('simulatorHud').hidden = labelMode;
document.getElementById('labelPanel').hidden = !labelMode;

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
  const manualLabels = L.layerGroup();
  overlays['manual labels'] = manualLabels;
  if (labelMode) manualLabels.addTo(map);
  map.createPane('streetNames');
  const streetNamePane = map.getPane('streetNames');
  streetNamePane.style.zIndex = '650';
  streetNamePane.style.pointerEvents = 'none';
  const streetNames = buildStreetNameLayer(layers.roads);
  overlays['street names (' + streetNames.count + ')'] = streetNames.layer;
  if (imagery && streetNames.count) streetNames.layer.addTo(map);
  function updateStreetNameVisibility() {
    streetNamePane.style.display = map.getZoom() >= 17 ? '' : 'none';
  }
  map.on('zoomend',updateStreetNameVisibility);
  updateStreetNameVisibility();
  L.control.layers(baseLayers, overlays, {collapsed:false}).addTo(map);

  if (labelMode) {
    setupLabeler(map, manualLabels);
    return;
  }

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

function buildStreetNameLayer(roads) {
  const layer = L.layerGroup();
  if (!roads?.features) return {layer,count:0};
  const candidates = [];
  for (const feature of roads.features) {
    const name = feature.properties?.name?.trim();
    const coordinates = feature.geometry?.coordinates;
    if (!name || feature.geometry?.type !== 'LineString' || coordinates.length < 2) continue;
    const points = coordinates.map(([lon,lat])=>L.latLng(lat,lon));
    const lengths = [];
    let total = 0;
    for (let i=1;i<points.length;i++) {
      const length = points[i-1].distanceTo(points[i]);
      lengths.push(length); total += length;
    }
    if (total < 25) continue;
    let remaining = total/2, midpoint = points[0];
    for (let i=0;i<lengths.length;i++) {
      if (remaining <= lengths[i]) {
        const fraction = lengths[i] ? remaining/lengths[i] : 0;
        midpoint = L.latLng(
          points[i].lat + (points[i+1].lat-points[i].lat)*fraction,
          points[i].lng + (points[i+1].lng-points[i].lng)*fraction
        );
        break;
      }
      remaining -= lengths[i];
    }
    candidates.push({name,midpoint,length:total});
  }
  candidates.sort((a,b)=>b.length-a.length);
  const accepted = new Map();
  for (const candidate of candidates) {
    const prior = accepted.get(candidate.name) || [];
    if (prior.some(point=>point.distanceTo(candidate.midpoint)<280)) continue;
    prior.push(candidate.midpoint); accepted.set(candidate.name,prior);
    L.marker(candidate.midpoint,{
      icon:L.divIcon({className:'street-label-anchor',iconSize:[0,0]}),
      interactive:false,keyboard:false,pane:'streetNames'
    }).bindTooltip(escapeHtml(candidate.name),{
      permanent:true,direction:'center',className:'street-name-label',
      opacity:.95,pane:'streetNames'
    }).addTo(layer);
  }
  return {layer,count:[...accepted.values()].reduce((sum,points)=>sum+points.length,0)};
}

function setupLabeler(map, labelLayer) {
  let collection = {type:'FeatureCollection', features:[]};
  let active = null;
  let draftMarker = null;
  const form = document.getElementById('labelForm');
  const empty = document.getElementById('labelEmpty');
  const category = document.getElementById('labelCategory');
  const name = document.getElementById('labelName');
  const color = document.getElementById('labelColor');
  const attributes = document.getElementById('labelAttributes');
  const instruction = document.getElementById('labelInstruction');
  const notes = document.getElementById('labelNotes');
  const status = document.getElementById('labelStatus');
  const deleteButton = document.getElementById('deleteLabel');
  const resolveButton = document.getElementById('resolveReview');
  const reviewBox = document.getElementById('reviewBox');
  const reviewIssues = document.getElementById('reviewIssues');
  let reviewCursor = -1;
  const categoryAliases = {
    pool:'swimming pool', swi:'swimming pool', swim:'swimming pool', swimm:'swimming pool'
  };

  function canonicalCategory(value) {
    const trimmed = value.trim();
    return categoryAliases[trimmed.toLowerCase()] || trimmed;
  }

  function setStatus(message, isError=false) {
    status.textContent = message;
    status.style.color = isError ? '#fca5a5' : '#94a3b8';
  }
  function updateCount() {
    const count = collection.features.length;
    document.getElementById('labelCount').textContent = count + (count === 1 ? ' label' : ' labels');
    const attention = collection.features.filter(
      feature=>feature.properties?.review_status === 'attention_needed'
    ).length;
    document.getElementById('attentionCount').textContent = attention + ' need attention';
  }
  function featureTitle(feature) {
    const properties = feature.properties || {};
    const title = properties.name || properties.category || 'manual label';
    return properties.review_status === 'attention_needed' ? '⚠ ' + title : title;
  }
  function drawLabels() {
    labelLayer.clearLayers();
    for (const feature of collection.features) {
      const [lon,lat] = feature.geometry.coordinates;
      const reviewStatus = feature.properties?.review_status;
      const fillColor = reviewStatus === 'attention_needed' ? '#f59e0b'
        : reviewStatus === 'resolved' ? '#22c55e' : '#e11d48';
      const marker = L.circleMarker([lat,lon], {radius:7,color:'#f8fafc',weight:2,
        fillColor,fillOpacity:.9,className:'manual-label'});
      marker.bindTooltip(escapeHtml(featureTitle(feature)), {direction:'top'});
      marker.on('click', event=>{
        L.DomEvent.stopPropagation(event);
        editFeature(feature);
      });
      marker.addTo(labelLayer);
    }
    updateCount();
  }
  function showForm(latlng, feature=null) {
    active = feature;
    form.hidden = false;
    empty.hidden = true;
    deleteButton.disabled = !feature;
    document.getElementById('labelCoords').textContent =
      latlng.lat.toFixed(7) + ', ' + latlng.lng.toFixed(7);
    const properties = feature?.properties || {};
    const issues = Array.isArray(properties.review_issues) ? properties.review_issues : [];
    reviewBox.hidden = properties.review_status !== 'attention_needed';
    reviewIssues.replaceChildren(...issues.map(issue=>{
      const item = document.createElement('li');
      const code = typeof issue === 'string' ? 'review' : issue.code;
      const detail = typeof issue === 'string' ? issue : issue.detail;
      item.textContent = code.replaceAll('_',' ') + ': ' + detail;
      return item;
    }));
    resolveButton.disabled = !feature || properties.review_status !== 'attention_needed';
    category.value = properties.category || '';
    name.value = properties.name || '';
    color.value = properties.color || '';
    attributes.value = Array.isArray(properties.attributes) ? properties.attributes.join(', ') : '';
    instruction.value = properties.instruction || '';
    notes.value = properties.notes || '';
    if (draftMarker) draftMarker.remove();
    draftMarker = L.circleMarker(latlng,{radius:9,color:'#f8fafc',weight:2,
      fillColor:'#f59e0b',fillOpacity:.75,dashArray:'3 2'}).addTo(map);
    category.focus();
  }
  function editFeature(feature) {
    const [lon,lat] = feature.geometry.coordinates;
    showForm(L.latLng(lat,lon), feature);
  }
  function cancelEdit() {
    active = null;
    form.reset();
    form.hidden = true;
    empty.hidden = false;
    reviewBox.hidden = true;
    if (draftMarker) draftMarker.remove();
    draftMarker = null;
  }
  async function persist() {
    setStatus('Saving…');
    const response = await fetch('labels.geojson', {
      method:'POST', headers:{'Content-Type':'application/geo+json'},
      body:JSON.stringify(collection)
    });
    if (!response.ok) throw new Error((await response.text()) || 'save failed');
    setStatus('Saved to labels.geojson');
  }

  form.addEventListener('submit', async event=>{
    event.preventDefault();
    const point = draftMarker.getLatLng();
    const enteredCategory = category.value.trim();
    const normalizedCategory = canonicalCategory(enteredCategory);
    const properties = {
      ...(active?.properties || {}),
      id:active?.properties?.id || crypto.randomUUID(),
      category:normalizedCategory, source:'manual',
      updated_at:new Date().toISOString()
    };
    if (normalizedCategory !== enteredCategory) {
      const log = Array.isArray(properties.normalization_log) ? properties.normalization_log : [];
      properties.normalization_log = [...log, {
        field:'category', original:enteredCategory, replacement:normalizedCategory,
        method:'category_alias', normalized_at:new Date().toISOString()
      }];
    }
    for (const key of ['name','color','attributes','instruction','notes']) delete properties[key];
    if (name.value.trim()) properties.name = name.value.trim();
    if (color.value.trim()) properties.color = color.value.trim();
    const attributeValues = attributes.value.split(',').map(value=>value.trim()).filter(Boolean);
    if (attributeValues.length) properties.attributes = attributeValues;
    if (instruction.value.trim()) properties.instruction = instruction.value.trim();
    if (notes.value.trim()) properties.notes = notes.value.trim();
    const feature = {type:'Feature', geometry:{type:'Point',coordinates:[point.lng,point.lat]}, properties};
    if (active) {
      const index = collection.features.findIndex(item=>item.properties?.id === active.properties?.id);
      collection.features[index] = feature;
    } else {
      collection.features.push(feature);
    }
    drawLabels();
    cancelEdit();
    try { await persist(); } catch (error) { setStatus(error.message, true); }
  });
  document.getElementById('cancelLabel').addEventListener('click',cancelEdit);
  resolveButton.addEventListener('click',async()=>{
    if (!active || active.properties?.review_status !== 'attention_needed') return;
    active.properties.review_status = 'resolved';
    active.properties.review_resolved_at = new Date().toISOString();
    active.properties.review_resolved_issues = active.properties.review_issues || [];
    delete active.properties.review_issues;
    drawLabels(); cancelEdit();
    try { await persist(); } catch (error) { setStatus(error.message,true); }
  });
  deleteButton.addEventListener('click', async()=>{
    if (!active) return;
    collection.features = collection.features.filter(item=>item.properties?.id !== active.properties?.id);
    drawLabels();
    cancelEdit();
    try { await persist(); } catch (error) { setStatus(error.message, true); }
  });
  document.getElementById('downloadLabels').addEventListener('click',()=>{
    const blob = new Blob([JSON.stringify(collection,null,2)+'\\n'],{type:'application/geo+json'});
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob); link.download = 'labels.geojson'; link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),0);
  });
  document.getElementById('nextAttention').addEventListener('click',()=>{
    const attention = collection.features.filter(
      feature=>feature.properties?.review_status === 'attention_needed'
    );
    if (!attention.length) { setStatus('No attention items remain'); return; }
    reviewCursor = (reviewCursor+1)%attention.length;
    const feature = attention[reviewCursor];
    const [lon,lat] = feature.geometry.coordinates;
    map.setView([lat,lon],Math.max(map.getZoom(),18));
    editFeature(feature);
  });
  map.on('click', event=>showForm(event.latlng));
  window.addEventListener('keydown', event=>{
    if (event.key === 'Escape' && !form.hidden) cancelEdit();
  });

  fetch('labels.geojson',{cache:'no-store'}).then(response=>{
    if (response.status === 404) return collection;
    if (!response.ok) throw new Error('could not load labels.geojson');
    return response.json();
  }).then(value=>{
    collection = value;
    drawLabels();
    setStatus(collection.features.length ? 'Loaded labels.geojson' : 'No saved labels yet');
  }).catch(error=>setStatus(error.message,true));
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
    label_mode: bool = False,
) -> None:
    """Serve a bundle locally and optionally open its simulator or labeler."""
    root = Path(bundle_root).resolve()
    if not (root / MANIFEST_NAME).is_file():
        raise SystemExit(f"not a worldkit bundle: {root}")
    bundle = WorldBundle.load(root)
    if label_mode or not (root / "preview.html").is_file():
        write_preview(bundle)

    handler = _handler_for(root, bundle.aoi.bbox.as_list(), writable=label_mode)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    mode = "label" if label_mode else "simulate"
    query = "?mode=label" if label_mode else ""
    url = f"http://127.0.0.1:{server.server_port}/preview.html{query}"
    print(f"worldkit {mode}: {url}", flush=True)
    if label_mode:
        print(f"manual labels: {root / 'labels.geojson'}", flush=True)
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


def _handler_for(
    root: Path, bbox: list[float], *, writable: bool
) -> type[SimpleHTTPRequestHandler]:
    class SimulatorHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, directory=str(root), **kwargs)

        def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
            if urlsplit(self.path).path != "/labels.geojson":
                self.send_error(404)
                return
            if not writable:
                self.send_error(405, "start worldkit simulate with --label to save")
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(400, "invalid Content-Length")
                return
            if size <= 0 or size > 10_000_000:
                self.send_error(413, "label payload must be between 1 byte and 10 MB")
                return
            try:
                collection = _validated_labels(self.rfile.read(size), bbox)
                _write_labels(root / "labels.geojson", collection)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
                self.send_error(400, str(error))
                return
            body = b'{"saved":true}\n'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return SimulatorHandler


def _validated_labels(payload: bytes, bbox: list[float]) -> dict:
    collection = json.loads(payload.decode("utf-8"))
    if not isinstance(collection, dict) or collection.get("type") != "FeatureCollection":
        raise ValueError("labels must be a GeoJSON FeatureCollection")
    features = collection.get("features")
    if not isinstance(features, list):
        raise ValueError("FeatureCollection.features must be a list")
    if len(features) > 100_000:
        raise ValueError("label collection exceeds 100,000 features")

    west, south, east, north = bbox
    ids: set[str] = set()
    for index, feature in enumerate(features):
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            raise ValueError(f"feature {index} is not a GeoJSON Feature")
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict) or geometry.get("type") != "Point":
            raise ValueError(f"feature {index} must have Point geometry")
        coordinates = geometry.get("coordinates")
        if (
            not isinstance(coordinates, list)
            or len(coordinates) != 2
            or not all(type(value) in (int, float) for value in coordinates)
            or not all(math.isfinite(value) for value in coordinates)
        ):
            raise ValueError(f"feature {index} must have finite [lon, lat] coordinates")
        lon, lat = coordinates
        if not (west <= lon <= east and south <= lat <= north):
            raise ValueError(f"feature {index} is outside the bundle bounds")
        properties = feature.get("properties")
        if not isinstance(properties, dict):
            raise ValueError(f"feature {index} properties must be an object")
        category = properties.get("category")
        if not isinstance(category, str) or not category.strip():
            raise ValueError(f"feature {index} requires a non-empty category")
        aliases = {
            "pool": "swimming pool",
            "swi": "swimming pool",
            "swim": "swimming pool",
            "swimm": "swimming pool",
        }
        stripped_category = category.strip()
        properties["category"] = aliases.get(stripped_category.casefold(), stripped_category)
        label_id = properties.get("id")
        if not isinstance(label_id, str) or not label_id.strip():
            raise ValueError(f"feature {index} requires a non-empty id")
        if label_id in ids:
            raise ValueError(f"duplicate label id: {label_id}")
        ids.add(label_id)
    return collection


def _write_labels(path: Path, collection: dict) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(collection, indent=2) + "\n")
    temporary.replace(path)
