"""Verify a built site really is a usable IIIF level 0 service.

Two independent passes:

1. Every absolute URL inside the generated JSON that points at this site must
   resolve to a file that exists.
2. A re-implementation of OpenSeadragon's IIIF tile URL construction (the
   client behind Mirador, Clover and most other viewers) must only produce
   URLs that exist. This is deliberately written from the viewer's formulas
   rather than reusing the tiling code, so a mistake in one shows up here.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlsplit

from .images import SOURCE_NAME, SOURCE_SERVICE_PROFILE, plan_browser_files, plan_derivatives, scale_factors


@dataclass
class CheckResult:
    checked_urls: int = 0
    manifests: int = 0
    services: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _url_to_path(url: str, base_url: str, out: Path) -> Path | None:
    if not url.startswith(base_url):
        return None
    remainder = urlsplit(url[len(base_url) :]).path.lstrip("/")
    return out / unquote(remainder)


def _iter_urls(node: Any) -> Iterator[str]:
    """Yield every ``id`` value in a JSON document."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "id" and isinstance(value, str):
                yield value
            else:
                yield from _iter_urls(value)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_urls(item)


def osd_tile_urls(info: dict[str, Any]) -> Iterator[str]:
    """Reproduce OpenSeadragon's requests for a version 3 level 0 service."""
    width, height = info["width"], info["height"]
    tiles = info["tiles"][0]
    tile_w = tiles["width"]
    tile_h = tiles.get("height", tile_w)
    factors = sorted(tiles["scaleFactors"])

    for factor in factors:
        scale = 1 / factor
        level_w, level_h = math.ceil(width * scale), math.ceil(height * scale)

        if level_w < tile_w and level_h < tile_h:
            size = "max" if (level_w, level_h) == (width, height) else f"{level_w},{level_h}"
            yield f"full/{size}/0/default.jpg"
            continue

        for row in range(max(1, math.ceil(level_h / tile_h))):
            for col in range(max(1, math.ceil(level_w / tile_w))):
                region_x = col * round(tile_w / scale)
                region_y = row * round(tile_h / scale)
                region_w = min(round(tile_w / scale), width - region_x)
                region_h = min(round(tile_h / scale), height - region_y)
                if region_w <= 0 or region_h <= 0:
                    continue
                if (col, row) == (0, 0) and (region_w, region_h) == (width, height):
                    region = "full"
                else:
                    region = f"{region_x},{region_y},{region_w},{region_h}"

                # Older OpenSeadragon releases scale the region; newer ones
                # subtract within the level. They must agree.
                size_w_a, size_h_a = math.ceil(region_w * scale), math.ceil(region_h * scale)
                size_w_b = min(tile_w, level_w - col * tile_w)
                size_h_b = min(tile_h, level_h - row * tile_h)
                if (size_w_a, size_h_a) != (size_w_b, size_h_b):
                    raise AssertionError(
                        f"tile size disagreement at factor {factor} tile ({col},{row}): "
                        f"{(size_w_a, size_h_a)} vs {(size_w_b, size_h_b)}"
                    )
                size = "max" if (size_w_a, size_h_a) == (width, height) else f"{size_w_a},{size_h_a}"
                yield f"{region}/{size}/0/default.jpg"


def check(*, out: Path, base_url: str) -> CheckResult:
    result = CheckResult()
    collection_path = out / "iiif" / "collection.json"
    if not collection_path.exists():
        result.errors.append("iiif/collection.json is missing; has the site been built?")
        return result

    documents = [collection_path]
    documents += sorted((out / "iiif" / "manifests").glob("*.json"))
    documents += sorted((out / "iiif" / "images").rglob("info.json"))

    for document in documents:
        if document.name == "index.json":
            continue
        try:
            payload = json.loads(document.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            result.errors.append(f"{document.relative_to(out)}: invalid JSON ({exc})")
            continue

        if payload.get("type") == "Manifest":
            result.manifests += 1
            _check_manifest(payload, document, out, result)
        elif payload.get("type") == "ImageService3":
            result.services += 1
            _check_service(payload, document, out, base_url, result)

        for url in _iter_urls(payload):
            target = _url_to_path(url, base_url, out)
            if target is None:
                continue
            # Canvases and annotations are identifiers, not files; image
            # service ids are directories holding info.json.
            relative = target.relative_to(out).as_posix() if target != out else ""
            if relative.startswith("iiif/canvases/"):
                continue
            result.checked_urls += 1
            if target.is_dir():
                if not (target / "info.json").exists():
                    result.errors.append(f"{document.relative_to(out)}: {url} has no info.json")
            elif not target.exists():
                result.errors.append(f"{document.relative_to(out)}: {url} does not exist in the build")

    return result


def _check_manifest(manifest: dict[str, Any], document: Path, out: Path, result: CheckResult) -> None:
    if not manifest.get("items"):
        result.errors.append(f"{document.relative_to(out)}: manifest has no canvases")
    for canvas in manifest.get("items", []):
        if not canvas.get("width") or not canvas.get("height"):
            result.errors.append(f"{document.relative_to(out)}: canvas {canvas.get('id')} is missing width/height")
        annotations = canvas.get("items", [{}])[0].get("items", [])
        if not annotations:
            result.errors.append(f"{document.relative_to(out)}: canvas {canvas.get('id')} paints nothing")


def _check_service(info: dict[str, Any], document: Path, out: Path, base_url: str, result: CheckResult) -> None:
    service_dir = document.parent
    label = service_dir.relative_to(out).as_posix()

    if info.get("profile") != "level0":
        result.errors.append(f"{label}: profile is {info.get('profile')!r}, expected 'level0'")
    if info.get("@context") != "http://iiif.io/api/image/3/context.json":
        result.errors.append(f"{label}: unexpected @context {info.get('@context')!r}")

    identifier = service_dir.relative_to(out / "iiif" / "images").as_posix()
    expected_id = f"{base_url}/iiif/images/{identifier}"
    if info.get("id") != expected_id:
        result.errors.append(f"{label}: info.json id is {info.get('id')!r}, expected {expected_id!r}")

    # Level 0 must always serve full/max (the full image, or the largest size
    # allowed by maxWidth/maxHeight).
    if not (service_dir / "full" / "max" / "0" / "default.jpg").exists():
        result.errors.append(f"{label}: full/max/0/default.jpg is missing (required at level 0)")

    if "tiles" not in info:
        _check_browser_service(info, service_dir, label, result)
        return

    # Everything advertised in sizes must exist, in canonical w,h form.
    width, height = info["width"], info["height"]
    for size in info.get("sizes", []):
        w, h = size["width"], size["height"]
        name = "max" if (w, h) == (width, height) else f"{w},{h}"
        target = service_dir / "full" / name / "0" / "default.jpg"
        result.checked_urls += 1
        if not target.exists():
            result.errors.append(f"{label}: size {w},{h} is advertised but full/{name}/0/default.jpg is missing")

    # Everything a viewer would ask for must exist.
    try:
        tile_urls = list(osd_tile_urls(info))
    except AssertionError as exc:
        result.errors.append(f"{label}: {exc}")
        tile_urls = []
    for rel in tile_urls:
        result.checked_urls += 1
        if not (service_dir / rel).exists():
            result.errors.append(f"{label}: viewer would request {rel}, which is missing")

    # And nothing else should be taking up space.
    tile_size = info["tiles"][0]["width"]
    planned = {d.rel_path for d in plan_derivatives(width, height, tile_size, scale_factors(width, height, tile_size))}
    actual = {p.relative_to(service_dir).as_posix() for p in service_dir.rglob("default.jpg")}
    for stray in sorted(actual - planned):
        result.warnings.append(f"{label}: unexpected file {stray} (left over from an earlier build?)")
    for missing in sorted(planned - actual):
        result.errors.append(f"{label}: planned file {missing} was not written")


def _check_browser_service(info: dict[str, Any], service_dir: Path, label: str, result: CheckResult) -> None:
    """``tiles: browser``: previews + a pyramidal TIFF that the client renders from."""
    width, height = info["width"], info["height"]
    sizes = info.get("sizes") or []
    if not sizes:
        result.errors.append(f"{label}: no tiles and no sizes; viewers without the browser client get nothing")
        return

    for size in sizes:
        w, h = size["width"], size["height"]
        name = "max" if (w, h) == (width, height) else f"{w},{h}"
        result.checked_urls += 1
        if not (service_dir / "full" / name / "0" / "default.jpg").exists():
            result.errors.append(f"{label}: size {w},{h} is advertised but full/{name}/0/default.jpg is missing")

    largest = max(sizes, key=lambda s: s["width"])
    if (largest["width"], largest["height"]) != (width, height):
        if (info.get("maxWidth"), info.get("maxHeight")) != (largest["width"], largest["height"]):
            result.errors.append(
                f"{label}: full/max is the {largest['width']}x{largest['height']} preview, "
                "so info.json must declare it as maxWidth/maxHeight"
            )

    tiff_url = f"{info.get('id')}/{SOURCE_NAME}"
    services = [s for s in info.get("service", []) if s.get("profile") == SOURCE_SERVICE_PROFILE]
    if not services:
        result.errors.append(f"{label}: no source image service, so the browser client cannot render tiles")
    for svc in services:
        if svc.get("id") != tiff_url or svc.get("format") != "image/tiff":
            result.errors.append(f"{label}: source image service should be image/tiff at {tiff_url}")
        if (svc.get("width"), svc.get("height")) != (width, height):
            result.errors.append(
                f"{label}: source image service is {svc.get('width')}x{svc.get('height')}, "
                f"info.json {width}x{height}; the browser client will not use it"
            )
    tiff = service_dir / SOURCE_NAME
    result.checked_urls += 1
    if not tiff.exists():
        result.errors.append(f"{label}: {SOURCE_NAME} is missing")
    else:
        problem = _tiff_problem(tiff, width, height)
        if problem:
            result.errors.append(f"{label}: {SOURCE_NAME} {problem}")

    fallback = max(largest["width"], largest["height"])
    planned = set(plan_browser_files(width, height, fallback))
    actual = {p.relative_to(service_dir).as_posix() for p in service_dir.rglob("default.jpg")}
    for stray in sorted(actual - planned):
        result.warnings.append(f"{label}: unexpected file {stray} (left over from an earlier build?)")
    for missing in sorted(planned - actual):
        result.errors.append(f"{label}: planned file {missing} was not written")


def _tiff_problem(path: Path, width: int, height: int) -> str | None:
    """Cheap structural check of the pyramidal TIFF (header + first IFD only)."""
    import struct

    with path.open("rb") as handle:
        header = handle.read(8)
        if header[:4] != b"II*\0":
            return "is not a little-endian classic TIFF"
        (ifd,) = struct.unpack("<I", header[4:8])
        handle.seek(ifd)
        (count,) = struct.unpack("<H", handle.read(2))
        tags = {}
        for _ in range(count):
            tag, field_type, _n, raw = struct.unpack("<HHI4s", handle.read(12))
            tags[tag] = struct.unpack("<H", raw[:2])[0] if field_type == 3 else struct.unpack("<I", raw)[0]
    if (tags.get(256), tags.get(257)) != (width, height):
        return f"is {tags.get(256)}x{tags.get(257)}, but info.json says {width}x{height}"
    if 322 not in tags:
        return "is not tiled"
    if tags.get(259) != 7:
        return "is not JPEG-compressed"
    return None
