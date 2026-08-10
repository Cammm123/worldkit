"""NOAA-first imagery selection with an atomic whole-AOI NAIP fallback."""

from __future__ import annotations

import copy
import logging
import re
from typing import Any

import requests

from worldkit.bundle import WorldBundle
from worldkit.imagery.county import download_county_imagery
from worldkit.imagery.naip import MAX_TILES_DEFAULT, download_naip_imagery
from worldkit.imagery.noaa import NoaaImageryUnavailable, download_noaa_imagery

log = logging.getLogger(__name__)

# ``county`` is opt-in rather than part of ``auto``: county flights are older
# than NAIP and carry unresolved licence terms, so selecting one is a decision
# the caller makes deliberately.
SOURCES = {"auto", "noaa", "naip", "county"}


def fetch_imagery(
    bundle: WorldBundle,
    *,
    source: str = "auto",
    zoom: int | None = None,
    service_id: str | None = None,
    max_tiles: int = MAX_TILES_DEFAULT,
    workers: int = 4,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Populate one complete imagery layer and record how it was selected.

    ``auto`` attempts NOAA first. Only NOAA availability failures trigger
    NAIP; invalid arguments, provider conflicts, and tile-budget errors remain
    visible to the caller. ``county`` never participates in fallback in either
    direction, so a county bundle is always an explicit choice.
    """
    if source not in SOURCES:
        expected = ", ".join(sorted(SOURCES))
        raise ValueError(f"unknown imagery source {source!r}; expected {expected}")
    if zoom is not None and zoom < 0:
        raise ValueError("zoom must be non-negative")

    bundle.ensure_fresh_imagery_target()
    fallback_reason: str | None = None

    if source == "county":
        info = download_county_imagery(
            bundle,
            zoom=zoom,
            service_id=service_id,
            max_tiles=max_tiles,
            workers=workers,
            session=session,
        )
        return _record_selection(
            bundle,
            info,
            requested_source=source,
            fallback_used=False,
        )

    if source in {"auto", "noaa"}:
        layers_before = copy.deepcopy(bundle.manifest.get("layers", {}))
        attribution_before = list(bundle.manifest.get("attribution", []))
        try:
            info = download_noaa_imagery(
                bundle,
                zoom=zoom,
                max_tiles=max_tiles,
                workers=workers,
                session=session,
            )
        except NoaaImageryUnavailable as error:
            if source == "noaa":
                raise
            # A provider is required to publish its layer only after atomic
            # promotion. Restore metadata defensively before trying fallback.
            bundle.manifest["layers"] = layers_before
            bundle.manifest["attribution"] = attribution_before
            if (bundle.root / "imagery2d").exists():
                raise RuntimeError(
                    "NOAA failed after creating an imagery target; refusing NAIP "
                    "fallback because source mixing cannot be ruled out"
                ) from error
            fallback_reason = _fallback_reason(error)
            log.warning("NOAA imagery unavailable; falling back to NAIP: %s", error)
        else:
            return _record_selection(
                bundle,
                info,
                requested_source=source,
                fallback_used=False,
            )

    # zoom=None lets NAIP derive the zoom from its own scene GSD rather than
    # pinning a fixed level that upsamples the source outside buy-up states.
    try:
        info = download_naip_imagery(
            bundle,
            zoom=zoom,
            max_tiles=max_tiles,
            workers=workers,
            session=session,
        )
    except Exception as error:
        if fallback_reason is None:
            raise
        raise RuntimeError(
            f"NOAA imagery was unavailable ({fallback_reason}); "
            f"USDA NAIP fallback also failed ({_fallback_reason(error)})"
        ) from error
    return _record_selection(
        bundle,
        info,
        requested_source=source,
        fallback_used=fallback_reason is not None,
        fallback_reason=fallback_reason,
    )


def _record_selection(
    bundle: WorldBundle,
    info: dict[str, Any],
    *,
    requested_source: str,
    fallback_used: bool,
    fallback_reason: str | None = None,
) -> dict[str, Any]:
    provider_id = info.get("provider_id", "")
    if provider_id.startswith("county-"):
        selected = "county"
    elif provider_id == "usda-naip":
        selected = "naip"
    else:
        selected = "noaa"
    requested_provider = {
        "auto": "NOAA Digital Coast",
        "noaa": "NOAA Digital Coast",
        "naip": "USDA NAIP",
        "county": "county imagery",
    }[requested_source]
    info.update(
        {
            "requested_source": requested_source,
            "selected_source": selected,
            "requested_provider": requested_provider,
            "actual_provider": info["provider"],
            "fallback_used": fallback_used,
        }
    )
    if fallback_used:
        info["fallback_from"] = "NOAA Digital Coast"
        info["fallback_reason"] = fallback_reason
    bundle.manifest["layers"]["imagery2d"] = info
    return info


def _fallback_reason(error: Exception) -> str:
    text = " ".join(str(error).split())
    text = re.sub(r"(https?://[^\s?#]+)[?#][^\s]+", r"\1?<redacted>", text)
    return text[:500] or type(error).__name__
