"""World bundle: the on-disk artifact worldkit produces.

Layout::

    <bundle>/
      manifest.json          # area, mode, layers, attribution, provenance
      osm/<layer>.geojson    # vector layers (buildings, roads, ...)
      imagery2d/<z>/<x>/<y>.jpg + layer.json    # 2D mode
      imagery3d/tileset.json + tiles/*.glb      # 3D mode
      preview.html           # quick Leaflet sanity check (OSM + 2D)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from worldkit.area import AreaOfInterest, BBox

MANIFEST_NAME = "manifest.json"

OSM_ATTRIBUTION = "Map data (c) OpenStreetMap contributors, ODbL 1.0"


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return slug or "area"


@dataclass
class WorldBundle:
    root: Path
    manifest: dict[str, Any]

    @classmethod
    def create(cls, out_dir: Path | str, aoi: AreaOfInterest) -> "WorldBundle":
        root = Path(out_dir)
        root.mkdir(parents=True, exist_ok=True)
        existing = root / MANIFEST_NAME
        if existing.exists():
            bundle = cls.load(root)
            bundle.manifest["area"] = _area_dict(aoi)
            return bundle
        manifest = {
            "worldkit_version": "0.1.0",
            "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "area": _area_dict(aoi),
            "crs": "EPSG:4326",
            "layers": {},
            "attribution": [],
        }
        return cls(root=root, manifest=manifest)

    @classmethod
    def load(cls, root: Path | str) -> "WorldBundle":
        root = Path(root)
        manifest = json.loads((root / MANIFEST_NAME).read_text())
        return cls(root=root, manifest=manifest)

    @property
    def aoi(self) -> AreaOfInterest:
        area = self.manifest["area"]
        return AreaOfInterest(
            name=area["name"],
            bbox=BBox(*area["bbox"]),
            origin=tuple(area["origin"]),
        )

    def add_layer(self, name: str, info: dict[str, Any], attribution: str) -> None:
        self.manifest["layers"][name] = info
        if attribution not in self.manifest["attribution"]:
            self.manifest["attribution"].append(attribution)

    def write_osm_layers(self, layers: dict[str, dict[str, Any]]) -> dict[str, int]:
        osm_dir = self.root / "osm"
        osm_dir.mkdir(exist_ok=True)
        counts: dict[str, int] = {}
        for name, collection in layers.items():
            n = len(collection["features"])
            counts[name] = n
            if n == 0:
                continue
            path = osm_dir / f"{name}.geojson"
            path.write_text(json.dumps(collection))
        self.add_layer(
            "osm",
            {
                "path": "osm/",
                "format": "geojson",
                "feature_counts": {k: v for k, v in counts.items() if v},
            },
            OSM_ATTRIBUTION,
        )
        return counts

    def save(self) -> Path:
        self.manifest["updated_utc"] = datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        )
        path = self.root / MANIFEST_NAME
        path.write_text(json.dumps(self.manifest, indent=2))
        return path


def _area_dict(aoi: AreaOfInterest) -> dict[str, Any]:
    return {
        "name": aoi.name,
        "bbox": aoi.bbox.as_list(),
        "bbox_order": ["west", "south", "east", "north"],
        "origin": list(aoi.origin),
        "origin_order": ["lat", "lon"],
        "extent_m": [round(aoi.bbox.width_m), round(aoi.bbox.height_m)],
    }
