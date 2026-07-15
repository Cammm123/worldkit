"""3D imagery via Google Photorealistic 3D Tiles — streamed, never downloaded.

Google's Map Tiles API licenses the photorealistic mesh for live-streamed
visualization only: no bulk pre-fetch, no offline bundles, no severing the
connection to Google's servers, on-screen attribution required
(https://developers.google.com/maps/documentation/tile/policies). worldkit
therefore *provisions* 3D streaming rather than extracting assets:

- :func:`provision_3d_streaming` writes ``imagery3d/streaming.json`` (root
  tileset URL, auth contract) plus ``imagery3d/view3d.html``, a CesiumJS
  viewer that streams the tiles with the user's own key and Google's
  attribution rendered on screen.
- :func:`serve_3d_proxy` runs a localhost proxy that injects the user's key
  and keeps a short-lived disk cache honouring each tile's ``Cache-Control``
  header — the performance caching the terms allow — so repeated simulation
  runs over the same city are fast. Entries expire per ``max-age``; the
  cache directory is ephemeral and safe to delete, and must not be shipped.

Auth: GOOGLE_MAPS_API_KEY environment variable or explicit ``api_key=``.
Keys are never written into the bundle.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse

import requests

from worldkit.bundle import WorldBundle

log = logging.getLogger(__name__)

GOOGLE_TILE_HOST = "https://tile.googleapis.com"
GOOGLE_3DTILES_ROOT = f"{GOOGLE_TILE_HOST}/v1/3dtiles/root.json"
GOOGLE_ATTRIBUTION = "3D imagery (c) Google; data providers per-tile copyright"
GOOGLE_TERMS_URL = "https://developers.google.com/maps/documentation/tile/policies"
KEY_ENV = "GOOGLE_MAPS_API_KEY"

_DEFAULT_MAX_AGE_S = 4 * 3600  # when the response carries no Cache-Control

_CACHE_NOTICE = """\
Ephemeral performance cache of streamed Google Photorealistic 3D Tiles,
kept only as allowed by each response's Cache-Control header. Entries
expire automatically. Do not archive or redistribute this directory —
it is not part of the shareable bundle. Safe to delete at any time.
Policies: """ + GOOGLE_TERMS_URL + "\n"


def provision_3d_streaming(
    bundle: WorldBundle,
    *,
    api_key: str | None = None,
    validate: bool = True,
) -> dict[str, Any]:
    """Set a bundle up to stream Google 3D Tiles at runtime.

    Writes ``imagery3d/streaming.json`` and a CesiumJS ``view3d.html``; if a
    key is available and ``validate`` is true, confirms it can reach the root
    tileset. No tile content is stored in the bundle.
    """
    api_key = api_key or os.environ.get(KEY_ENV)
    out_dir = bundle.root / "imagery3d"
    out_dir.mkdir(exist_ok=True)

    validated = False
    if validate and api_key:
        resp = requests.get(GOOGLE_3DTILES_ROOT, params={"key": api_key}, timeout=30)
        resp.raise_for_status()
        validated = True
    elif validate:
        log.warning("%s not set; wrote streaming config without validating", KEY_ENV)

    config = {
        "provider": "google-photorealistic-3d-tiles",
        "root_url": GOOGLE_3DTILES_ROOT,
        "auth": {"query_param": "key", "env": KEY_ENV},
        "proxy": "worldkit serve3d <bundle> --port 8787 then use "
        "http://127.0.0.1:8787/v1/3dtiles/root.json (no key param needed)",
        "attribution": GOOGLE_ATTRIBUTION,
        "provider_terms": GOOGLE_TERMS_URL,
        "streaming_only": True,
    }
    (out_dir / "streaming.json").write_text(json.dumps(config, indent=2))
    (out_dir / "view3d.html").write_text(_viewer_html(bundle))

    info = {
        "path": "imagery3d/",
        "type": "streaming",
        "entry": "imagery3d/view3d.html",
        "root_url": GOOGLE_3DTILES_ROOT,
        "key_env": KEY_ENV,
        "key_validated": validated,
        "provider": "google-photorealistic-3d-tiles",
        "provider_terms": GOOGLE_TERMS_URL,
    }
    bundle.add_layer("imagery3d", info, GOOGLE_ATTRIBUTION)
    log.info("3D streaming provisioned (key validated: %s)", validated)
    return info


# -- localhost caching proxy ----------------------------------------------


def serve_3d_proxy(
    cache_dir: Path,
    *,
    api_key: str | None = None,
    port: int = 8787,
    host: str = "127.0.0.1",
) -> None:
    """Serve tile.googleapis.com through localhost with key injection and a
    Cache-Control-respecting disk cache. Blocks until interrupted."""
    api_key = api_key or os.environ.get(KEY_ENV)
    if not api_key:
        raise RuntimeError(f"Google Maps API key required: set {KEY_ENV}")
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "NOTICE.txt").write_text(_CACHE_NOTICE)
    handler = _make_proxy_handler(cache_dir, api_key)
    server = ThreadingHTTPServer((host, port), handler)
    log.info(
        "3D tile proxy on http://%s:%d — point your viewer/engine at "
        "http://%s:%d/v1/3dtiles/root.json", host, port, host, port,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _make_proxy_handler(cache_dir: Path, api_key: str) -> type:
    session = requests.Session()

    class ProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:  # noqa: N802 (http.server API)
            parts = urlparse(self.path)
            # Never trust/forward a client-supplied key; inject our own.
            query = [(k, v) for k, v in parse_qsl(parts.query) if k != "key"]
            cache_name = hashlib.sha1(
                (parts.path + "?" + urlencode(query)).encode()
            ).hexdigest()
            body_path = cache_dir / f"{cache_name}.bin"
            meta_path = cache_dir / f"{cache_name}.json"

            meta = _read_meta(meta_path)
            if meta and meta["expires"] > time.time() and body_path.exists():
                self._reply(200, meta["content_type"], body_path.read_bytes())
                return

            upstream = (
                f"{GOOGLE_TILE_HOST}{parts.path}?"
                f"{urlencode(query + [('key', api_key)])}"
            )
            try:
                resp = session.get(upstream, timeout=120)
            except requests.RequestException as err:
                self._reply(502, "text/plain", str(err).encode())
                return
            if resp.status_code != 200:
                self._reply(
                    resp.status_code,
                    resp.headers.get("Content-Type", "text/plain"),
                    resp.content,
                )
                return
            content_type = resp.headers.get("Content-Type", "application/octet-stream")
            max_age = _max_age(resp.headers.get("Cache-Control"))
            if max_age > 0:
                body_path.write_bytes(resp.content)
                meta_path.write_text(
                    json.dumps(
                        {"expires": time.time() + max_age, "content_type": content_type}
                    )
                )
            self._reply(200, content_type, resp.content)

        def _reply(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: Any) -> None:
            log.debug("proxy: " + fmt, *args)

    return ProxyHandler


def _read_meta(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _max_age(cache_control: str | None) -> int:
    """Seconds we may cache per the Cache-Control header (0 = don't)."""
    if cache_control is None:
        return _DEFAULT_MAX_AGE_S
    header = cache_control.lower()
    if "no-store" in header or "no-cache" in header:
        return 0
    match = re.search(r"max-age=(\d+)", header)
    return int(match.group(1)) if match else 0


# -- CesiumJS viewer --------------------------------------------------------


def _viewer_html(bundle: WorldBundle) -> str:
    west, south, east, north = bundle.aoi.bbox.as_list()
    name = bundle.aoi.name.split(",")[0]
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"><title>worldkit 3D — {name}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<script src="https://cesium.com/downloads/cesiumjs/releases/1.119/Build/Cesium/Cesium.js"></script>
<link href="https://cesium.com/downloads/cesiumjs/releases/1.119/Build/Cesium/Widgets/widgets.css" rel="stylesheet">
<style>html,body,#cesiumContainer{{height:100%;margin:0}}</style>
</head>
<body>
<div id="cesiumContainer"></div>
<script>
// Streams Google Photorealistic 3D Tiles with YOUR key — nothing is stored.
// Open as view3d.html?key=YOUR_KEY, or ?url=http://127.0.0.1:8787/v1/3dtiles/root.json
// to go through the worldkit serve3d caching proxy.
(async () => {{
  const params = new URLSearchParams(location.search);
  let url = params.get('url');
  if (!url) {{
    const key = params.get('key') ||
      prompt('Google Maps API key (or reopen with ?url= for the serve3d proxy)');
    url = 'https://tile.googleapis.com/v1/3dtiles/root.json?key=' +
      encodeURIComponent(key || '');
  }}
  const viewer = new Cesium.Viewer('cesiumContainer', {{
    imageryProvider: false, baseLayerPicker: false, geocoder: false,
    timeline: false, animation: false, sceneModePicker: false,
    homeButton: false, navigationHelpButton: false, infoBox: false,
    selectionIndicator: false, requestRenderMode: true,
  }});
  viewer.scene.globe.show = false;
  viewer.scene.skyAtmosphere.show = true;
  // showCreditsOnScreen keeps Google's mandatory attribution visible.
  const tileset = await Cesium.Cesium3DTileset.fromUrl(url,
    {{showCreditsOnScreen: true}});
  viewer.scene.primitives.add(tileset);
  viewer.camera.flyTo({{
    destination: Cesium.Rectangle.fromDegrees({west}, {south}, {east}, {north}),
    duration: 0,
  }});
}})();
</script>
</body>
</html>
"""
