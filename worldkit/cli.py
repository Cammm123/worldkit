"""worldkit command line.

Examples::

    # Vectors only (no API keys needed)
    worldkit fetch "California City, CA" --center 35.12255,-117.967083 \
        --radius 1.5km --out bundles/california_city

    # Aircraft-altitude world: OSM + public-domain USDA NAIP aerial tiles
    worldkit fetch "California City, CA" --mode 2d --imagery-source naip \
        --zoom 17 --out ...

    # Ground-robot world: OSM + streamed Google 3D tiles (needs GOOGLE_MAPS_API_KEY)
    worldkit fetch "California City, CA" --mode 3d --out ...
    worldkit serve3d bundles/california_city   # caching proxy for sim engines
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path

from worldkit.area import BBox, geocode
from worldkit.bundle import WorldBundle, slugify
from worldkit.imagery import tiles as tile_math
from worldkit.osm import fetch_osm
from worldkit.preview import write_preview


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="worldkit", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    fetch = sub.add_parser("fetch", help="build a world bundle for a place")
    fetch.add_argument("place", help='city / place name, e.g. "California City, CA"')
    fetch.add_argument(
        "--mode",
        choices=["osm", "2d", "3d"],
        default="osm",
        help="osm: vectors only; 2d: + NAIP/Cesium aerial tiles (planes); "
        "3d: + Google photorealistic 3D tiles (ground robots)",
    )
    fetch.add_argument("--out", type=Path, default=None, help="bundle directory")
    fetch.add_argument(
        "--radius", default=None, help="clip to radius around center, e.g. 1.5km or 800m"
    )
    fetch.add_argument(
        "--center", default=None, help="override center as 'lat,lon' (with --radius)"
    )
    fetch.add_argument(
        "--bbox", default=None, help="explicit 'west,south,east,north' (skips geocoding)"
    )
    fetch.add_argument(
        "--zoom", type=int, default=18,
        help="2d tile zoom (default 18, ~0.5 m/px)",
    )
    fetch.add_argument("--max-tiles", type=int, default=None, help="2d tile budget")
    fetch.add_argument(
        "--imagery-source",
        choices=["cesium", "naip"],
        default="cesium",
        help="2d imagery provider (default cesium; use naip for free/"
        "redistributable US-only bundles that need no ion token)",
    )
    fetch.add_argument(
        "--api-key", default=None,
        help="Google Maps API key for --mode 3d (default: GOOGLE_MAPS_API_KEY env)",
    )
    fetch.add_argument(
        "--ion-token", default=None,
        help="Cesium ion token for --imagery-source cesium (default: CESIUM_ION_TOKEN env)",
    )

    info = sub.add_parser("info", help="summarise an existing bundle")
    info.add_argument("bundle", type=Path)

    simulate = sub.add_parser(
        "simulate", help="open an interactive 2D bundle simulator in a browser"
    )
    simulate.add_argument("bundle", type=Path)
    simulate.add_argument("--port", type=int, default=8000)
    simulate.add_argument(
        "--no-open", action="store_true", help="serve without opening a browser"
    )

    serve3d = sub.add_parser(
        "serve3d",
        help="run the localhost Google 3D Tiles streaming proxy "
        "(key injection + Cache-Control performance cache)",
    )
    serve3d.add_argument("bundle", type=Path, help="bundle directory (cache lives inside)")
    serve3d.add_argument("--port", type=int, default=8787)
    serve3d.add_argument("--api-key", default=None, help="default: GOOGLE_MAPS_API_KEY env")

    args = parser.parse_args(argv)
    if args.command == "info":
        return _cmd_info(args)
    if args.command == "simulate":
        from worldkit.preview import serve_simulator

        serve_simulator(args.bundle, port=args.port, open_browser=not args.no_open)
        return 0
    if args.command == "serve3d":
        from worldkit.imagery.google3d import serve_3d_proxy

        serve_3d_proxy(
            args.bundle / "imagery3d" / "cache", api_key=args.api_key, port=args.port
        )
        return 0
    return _cmd_fetch(args)


def _cmd_fetch(args: argparse.Namespace) -> int:
    radius_m = _parse_radius(args.radius) if args.radius else None
    center = _parse_center(args.center) if args.center else None
    if args.bbox:
        west, south, east, north = (float(v) for v in args.bbox.split(","))
        from worldkit.area import AreaOfInterest

        aoi = AreaOfInterest(name=args.place, bbox=BBox(west, south, east, north))
    else:
        aoi = geocode(args.place, radius_m=radius_m, center=center)
        if radius_m is None:
            print(
                f"note: using the geocoded boundary "
                f"({aoi.bbox.width_m/1000:.1f} x {aoi.bbox.height_m/1000:.1f} km); "
                "pass --radius to clip to a mission-sized area",
                file=sys.stderr,
            )

    out = args.out or Path("bundles") / slugify(args.place)
    bundle = WorldBundle.create(out, aoi)
    print(f"area: {aoi.name}")
    print(
        f"bbox: {aoi.bbox.as_list()}  "
        f"(~{aoi.bbox.width_m/1000:.2f} x {aoi.bbox.height_m/1000:.2f} km)"
    )

    counts = bundle.write_osm_layers(fetch_osm(aoi.bbox))
    for layer, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        if n:
            print(f"  osm/{layer}: {n} features")

    if args.mode == "2d":
        kwargs = {"zoom": args.zoom}
        if args.max_tiles:
            kwargs["max_tiles"] = args.max_tiles
        if args.imagery_source == "naip":
            from worldkit.imagery.naip import download_naip_imagery

            layer_info = download_naip_imagery(bundle, **kwargs)
        else:
            from worldkit.imagery.cesium2d import download_2d_imagery

            kwargs["token"] = args.ion_token
            layer_info = download_2d_imagery(bundle, **kwargs)
        print(
            f"  imagery2d: {layer_info['tiles']} tiles from "
            f"{layer_info['provider']} at z{args.zoom} "
            f"({layer_info['meters_per_pixel']} m/px, {layer_info['bytes']/1e6:.1f} MB)"
        )
    elif args.mode == "3d":
        from worldkit.imagery.google3d import provision_3d_streaming

        layer_info = provision_3d_streaming(bundle, api_key=args.api_key)
        print(
            f"  imagery3d: streaming (key validated: {layer_info['key_validated']}) "
            f"— open imagery3d/view3d.html or run: worldkit serve3d {out}"
        )

    write_preview(bundle)
    path = bundle.save()
    print(f"bundle ready: {path.parent}")
    return 0


def _cmd_info(args: argparse.Namespace) -> int:
    bundle = WorldBundle.load(args.bundle)
    print(json.dumps(bundle.manifest, indent=2))
    return 0


def _parse_radius(text: str) -> float:
    match = re.fullmatch(r"\s*([\d.]+)\s*(km|m)?\s*", text)
    if not match:
        raise SystemExit(f"cannot parse radius {text!r}; use e.g. 1.5km or 800m")
    value = float(match.group(1))
    return value * 1000 if match.group(2) == "km" else value


def _parse_center(text: str) -> tuple[float, float]:
    lat, lon = (float(v) for v in text.split(","))
    return lat, lon


if __name__ == "__main__":
    raise SystemExit(main())
