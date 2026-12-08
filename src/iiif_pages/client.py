"""Fetch and install the iiif-wasm browser client for ``tiles: browser``.

The client (a Service Worker, ``register.js`` and a WebAssembly bundle) is
built and released by https://github.com/davidschober/rust-iiif. The build
downloads a pinned release, verifies its SHA-256, caches it next to the other
derivatives, and copies it into the site with a two-line worker shim:

    _site/iiif-wasm/{sw.js,register.js,pkg/,VERSION}
    _site/iiif-sw.js     (must sit at the site root so its scope covers the site)

Pin precedence: ``$IIIF_WASM_CLIENT`` (a local tarball or URL, for developing
the client), then ``iiif_wasm:`` in config.yml, then ``DEFAULT_PIN`` below.
Updating the client is a one-line change to the pin.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import tarfile
import urllib.request
from pathlib import Path
from typing import Any

from .config import Config

RELEASE_URL = (
    "https://github.com/davidschober/rust-iiif/releases/download/"
    "client-v{version}/iiif-wasm-client-{version}.tar.gz"
)

# The released client this builder is tested with. sha256 is filled in from
# the release notes of https://github.com/davidschober/rust-iiif/releases.
DEFAULT_PIN: dict[str, Any] = {
    "version": "0.2.0",
    "sha256": "07073e1b2ef132abad502e09fed75b0320d2a60f34422f3643544fd63c455701",
}

CLIENT_DIR = "iiif-wasm"
SHIM_NAME = "iiif-sw.js"

SHIM = """// Service Worker entry point for client-side IIIF rendering (tiles: browser).
// A worker must be served from the site it controls, so this file lives at
// the site root and loads the real worker from ./iiif-wasm/.
self.IIIF_WASM_BASE = new URL('iiif-wasm/', self.location.href).href;
importScripts(self.IIIF_WASM_BASE + 'sw.js');
"""


class ClientError(Exception):
    """Raised when the browser client cannot be fetched or verified."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_pin(cfg: Config) -> dict[str, Any]:
    override = os.environ.get("IIIF_WASM_CLIENT")
    if override:
        return {"version": "local", "sha256": None, "url": override, "local": True}
    # A config pin replaces the default entirely: the default sha256 belongs to
    # the default version and must never be paired with another one.
    pin = dict(cfg.iiif_wasm) if cfg.iiif_wasm else dict(DEFAULT_PIN)
    pin.setdefault("sha256", None)
    pin.setdefault("url", None)
    pin["url"] = pin["url"] or RELEASE_URL.format(version=pin["version"])
    return pin


def _download(url: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")
    try:
        if "://" not in url:
            shutil.copyfile(url, partial)
        else:
            request = urllib.request.Request(url, headers={"User-Agent": "iiif-pages"})
            with urllib.request.urlopen(request, timeout=60) as response, partial.open("wb") as handle:
                shutil.copyfileobj(response, handle)
        partial.replace(target)
    except OSError as exc:
        partial.unlink(missing_ok=True)
        raise ClientError(f"could not download the browser client from {url} ({exc})") from exc


def _extract(archive: Path, dest: Path) -> Path:
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            name = Path(member.name)
            if name.is_absolute() or ".." in name.parts or not (member.isfile() or member.isdir()):
                raise ClientError(f"{archive.name}: refusing unsafe entry {member.name!r}")
        if hasattr(tarfile, "data_filter"):  # Python 3.11.4+
            tar.extractall(dest, filter="data")
        else:
            tar.extractall(dest)
    client = dest / CLIENT_DIR
    for required in ("sw.js", "register.js", "pkg/iiif_wasm.js", "pkg/iiif_wasm_bg.wasm"):
        if not (client / required).is_file():
            raise ClientError(f"{archive.name} has no {CLIENT_DIR}/{required}; is it an iiif-wasm client release?")
    return client


def fetch_client(cfg: Config, cache_dir: Path) -> tuple[Path, str, list[str]]:
    """Return (client directory, version, warnings), downloading if needed."""
    pin = resolve_pin(cfg)
    warnings: list[str] = []
    version = str(pin["version"])
    expected = pin.get("sha256")
    root = cache_dir / "iiif-wasm-client"

    if pin.get("local"):
        archive = root / "local.tar.gz"
        _download(pin["url"], archive)  # always refresh a development build
        warnings.append(f"using a local browser client from $IIIF_WASM_CLIENT ({pin['url']}); not verified")
        return _extract(archive, root / "local"), "local", warnings

    if not expected:
        raise ClientError(
            f"tiles: browser needs the browser client {version}, but no sha256 is pinned for it. "
            "Add iiif_wasm: {version: ..., sha256: ...} to config.yml (values are in the rust-iiif release "
            "notes), or set IIIF_WASM_CLIENT to a local tarball while developing."
        )

    archive = root / f"iiif-wasm-client-{version}.tar.gz"
    if not archive.exists() or _sha256(archive) != expected:
        _download(pin["url"], archive)
    actual = _sha256(archive)
    if actual != expected:
        archive.unlink(missing_ok=True)
        raise ClientError(
            f"browser client {version} from {pin['url']} has sha256 {actual}, expected {expected}; refusing to use it"
        )

    extracted = root / version
    client = extracted / CLIENT_DIR
    if not (client / "VERSION").exists():
        client = _extract(archive, extracted)
    return client, version, warnings


def install_client(out: Path, cfg: Config, cache_dir: Path) -> tuple[str, list[str]]:
    """Copy the client and the worker shim into the built site."""
    client, version, warnings = fetch_client(cfg, cache_dir)
    target = out / CLIENT_DIR
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(client, target)
    (out / SHIM_NAME).write_text(SHIM, encoding="utf-8")
    return version, warnings


def remove_client(out: Path) -> None:
    """Delete client files left over from an earlier ``tiles: browser`` build."""
    shutil.rmtree(out / CLIENT_DIR, ignore_errors=True)
    (out / SHIM_NAME).unlink(missing_ok=True)
