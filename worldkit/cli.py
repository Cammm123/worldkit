"""Build reproducible 2D worlds from OSM and public aerial imagery.

Every ``fetch`` writes OpenStreetMap vectors plus persisted imagery. NOAA
Digital Coast is tried first; USDA NAIP is the default whole-area fallback.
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
from worldkit.osm import fetch_osm
from worldkit.preview import write_preview


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="worldkit", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    fetch = sub.add_parser("fetch", help="build an OSM + aerial-imagery bundle")
    fetch.add_argument("place", help='city / place name, e.g. "California City, CA"')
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
        "--zoom",
        type=int,
        default=None,
        help="override imagery zoom (default: each source's native resolution)",
    )
    fetch.add_argument("--max-tiles", type=int, default=None, help="imagery tile budget")
    fetch.add_argument(
        "--imagery-source",
        choices=["auto", "noaa", "naip", "county"],
        default="auto",
        help=(
            "auto: NOAA with NAIP fallback (default); noaa: require NOAA; "
            "naip: require NAIP; county: require a registered county flight "
            "(finer than NAIP, older, licence usually unstated)"
        ),
    )
    fetch.add_argument(
        "--county-service",
        default=None,
        help="pin a specific county service id, e.g. kern-2016 (with --imagery-source county)",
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
    simulate.add_argument(
        "--label",
        action="store_true",
        help="open manual point-labeling mode and save labels.geojson in the bundle",
    )

    args = parser.parse_args(argv)
    if args.command == "info":
        return _cmd_info(args)
    if args.command == "simulate":
        from worldkit.preview import serve_simulator

        serve_simulator(
            args.bundle,
            port=args.port,
            open_browser=not args.no_open,
            label_mode=args.label,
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
    bundle.ensure_fresh_imagery_target()
    print(f"area: {aoi.name}")
    print(
        f"bbox: {aoi.bbox.as_list()}  "
        f"(~{aoi.bbox.width_m/1000:.2f} x {aoi.bbox.height_m/1000:.2f} km)"
    )

    counts = bundle.write_osm_layers(fetch_osm(aoi.bbox))
    for layer, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        if n:
            print(f"  osm/{layer}: {n} features")

    from worldkit.imagery.pipeline import fetch_imagery

    kwargs: dict[str, object] = {
        "source": args.imagery_source,
        "zoom": args.zoom,
    }
    if getattr(args, "county_service", None):
        kwargs["service_id"] = args.county_service
    if args.max_tiles is not None:
        kwargs["max_tiles"] = args.max_tiles
    layer_info = fetch_imagery(bundle, **kwargs)
    print(
        f"  imagery2d: {layer_info['tiles']} tiles from "
        f"{layer_info['provider']} at z{layer_info['zoom']} "
        f"({layer_info['meters_per_pixel']} m/px, "
        f"{layer_info['bytes']/1e6:.1f} MB)"
    )
    if layer_info.get("fallback_used"):
        print(
            "  imagery fallback: NOAA unavailable; used USDA NAIP for the whole AOI",
            file=sys.stderr,
        )
    if layer_info.get("redistributable") is False:
        print(
            f"  imagery rights: {layer_info['rights_note']}",
            file=sys.stderr,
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
