"""``tiles: browser``: pyramidal TIFF + previews, rendered client-side by iiif-wasm."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest
from PIL import Image

from conftest import make_image
from iiif_pages.build import build
from iiif_pages.check import check
from iiif_pages.client import ClientError
from iiif_pages.config import Config, ConfigError, load_config
from iiif_pages.images import SOURCE_SERVICE_PROFILE, browser_factors, plan_browser_files
from iiif_pages.tiff import write_pyramidal_tiff

BASE = "https://example.github.io/demo"


def make_client_tarball(path: Path, version: str = "9.9.9") -> str:
    """A stand-in iiif-wasm client release; returns its sha256."""
    files = {
        "iiif-wasm/sw.js": b"// worker",
        "iiif-wasm/register.js": b"// register",
        "iiif-wasm/pkg/iiif_wasm.js": b"// glue",
        "iiif-wasm/pkg/iiif_wasm_bg.wasm": b"\0asm\1\0\0\0",
        "iiif-wasm/VERSION": version.encode(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def client(tmp_path: Path) -> dict:
    archive = tmp_path / "release" / "iiif-wasm-client-9.9.9.tar.gz"
    sha = make_client_tarball(archive)
    return {"version": "9.9.9", "sha256": sha, "url": str(archive)}


def browser_cfg(client: dict, **overrides) -> Config:
    return Config(tiles="browser", iiif_wasm=client, **overrides)


def run_build(originals: Path, out: Path, cfg: Config, **kwargs):
    kwargs.setdefault("collection_file", out.parent / "collection.yml")
    return build(
        originals=originals,
        out=out,
        cfg=cfg,
        base_url=BASE,
        site_dir=Path("site"),
        cache_dir=out.parent / ".cache",
        jobs=1,
        **kwargs,
    )


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_browser_build_publishes_tiff_and_previews_only(originals: Path, tmp_path: Path, client: dict):
    out = tmp_path / "_site"
    result = run_build(originals, out, browser_cfg(client))
    assert result.client_version == "9.9.9"

    service = out / "iiif" / "images" / "single-photo"
    info = read_json(service / "info.json")
    assert info["profile"] == "level0"
    assert "tiles" not in info
    assert all(max(s["width"], s["height"]) <= 1000 for s in info["sizes"])
    # The TIFF, as a source image service.
    assert info["service"] == [
        {
            "id": f"{BASE}/iiif/images/single-photo/source.tif",
            "type": "ImageSource1",
            "profile": SOURCE_SERVICE_PROFILE,
            "format": "image/tiff",
            "width": 900,
            "height": 700,
            "label": {"en": ["Pyramidal TIFF for client-side rendering"]},
        }
    ]
    assert "seeAlso" not in info
    # 900x700 fits within 1000, so max is the full image and no maxWidth is needed.
    assert "maxWidth" not in info

    published = {p.relative_to(service).as_posix() for p in service.rglob("*") if p.is_file()}
    assert published == {"info.json", "source.tif", *plan_browser_files(900, 700, 1000)}

    outcome = check(out=out, base_url=BASE)
    assert outcome.errors == []
    assert outcome.warnings == []


def test_large_image_declares_max_size(tmp_path: Path, client: dict):
    originals = tmp_path / "originals"
    make_image(originals / "big.jpg", 3000, 2000)
    out = tmp_path / "_site"
    run_build(originals, out, browser_cfg(client, browser_fallback_size=800))

    info = read_json(out / "iiif" / "images" / "big" / "info.json")
    assert (info["maxWidth"], info["maxHeight"]) == (750, 500)
    assert max(s["width"] for s in info["sizes"]) == 750
    with Image.open(out / "iiif" / "images" / "big" / "full" / "max" / "0" / "default.jpg") as preview:
        assert preview.size == (750, 500)
    assert check(out=out, base_url=BASE).errors == []


def test_client_and_shim_are_installed_and_pages_load_them(originals: Path, tmp_path: Path, client: dict):
    out = tmp_path / "_site"
    run_build(originals, out, browser_cfg(client))

    assert (out / "iiif-wasm" / "pkg" / "iiif_wasm_bg.wasm").exists()
    shim = (out / "iiif-sw.js").read_text()
    assert "importScripts(self.IIIF_WASM_BASE + 'sw.js')" in shim

    tag = f'<script src="{BASE}/iiif-wasm/register.js" data-sw="{BASE}/iiif-sw.js"'
    assert tag in (out / "index.html").read_text()
    assert tag in (out / "view.html").read_text()
    for page in ("index", "img", "mirador", "clover", "uv"):
        html = (out / "demo" / f"{page}.html").read_text()
        assert tag in html, page
        assert "{{" not in html, page


def test_prebuilt_has_no_client(originals: Path, tmp_path: Path):
    out = tmp_path / "_site"
    run_build(originals, out, Config())
    assert not (out / "iiif-wasm").exists()
    assert not (out / "iiif-sw.js").exists()
    assert "register.js" not in (out / "index.html").read_text()
    assert "{{" not in (out / "demo" / "img.html").read_text()


def test_switching_modes_regenerates_and_cleans_up(originals: Path, tmp_path: Path, client: dict):
    out = tmp_path / "_site"
    run_build(originals, out, browser_cfg(client))
    assert (out / "iiif" / "images" / "single-photo" / "source.tif").exists()

    result = run_build(originals, out, Config())
    assert result.images_built == 4
    service = out / "iiif" / "images" / "single-photo"
    assert not (service / "source.tif").exists()
    assert "tiles" in read_json(service / "info.json")
    assert not (out / "iiif-wasm").exists()
    assert check(out=out, base_url=BASE).errors == []

    result = run_build(originals, out, browser_cfg(client))
    assert result.images_built == 4
    assert check(out=out, base_url=BASE).errors == []


def test_rebuild_reuses_browser_derivatives(originals: Path, tmp_path: Path, client: dict):
    out = tmp_path / "_site"
    run_build(originals, out, browser_cfg(client))
    result = run_build(originals, out, browser_cfg(client))
    assert result.images_reused == 4 and result.images_built == 0

    (out / "iiif" / "images" / "single-photo" / "source.tif").unlink()
    result = run_build(originals, out, browser_cfg(client))
    assert result.images_built == 1


def test_client_is_verified_and_cached(originals: Path, tmp_path: Path, client: dict):
    out = tmp_path / "_site"
    run_build(originals, out, browser_cfg(client))
    # Cached: the release URL is no longer needed.
    Path(client["url"]).unlink()
    assert run_build(originals, out, browser_cfg(client)).client_version == "9.9.9"


def test_client_with_wrong_checksum_is_rejected(originals: Path, tmp_path: Path, client: dict):
    bad = {**client, "sha256": "0" * 64}
    with pytest.raises(ClientError, match="expected 0000"):
        run_build(originals, tmp_path / "_site", browser_cfg(bad))


def test_unpinned_client_is_a_clean_error(originals: Path, tmp_path: Path, monkeypatch):
    monkeypatch.delenv("IIIF_WASM_CLIENT", raising=False)
    with pytest.raises(ClientError, match="no sha256 is pinned"):
        run_build(originals, tmp_path / "_site", Config(tiles="browser", iiif_wasm={"version": "1.2.3"}))


def test_local_client_override(originals: Path, tmp_path: Path, monkeypatch):
    archive = tmp_path / "dev.tar.gz"
    make_client_tarball(archive, version="dev")
    monkeypatch.setenv("IIIF_WASM_CLIENT", str(archive))
    result = run_build(originals, tmp_path / "_site", Config(tiles="browser"))
    assert result.client_version == "local"
    assert any("IIIF_WASM_CLIENT" in w for w in result.warnings)


def test_check_notices_a_missing_tiff(originals: Path, tmp_path: Path, client: dict):
    out = tmp_path / "_site"
    run_build(originals, out, browser_cfg(client))
    (out / "iiif" / "images" / "single-photo" / "source.tif").unlink()
    errors = check(out=out, base_url=BASE).errors
    assert any("source.tif is missing" in e for e in errors)


def _edit_info(out: Path, edit) -> None:
    path = out / "iiif" / "images" / "single-photo" / "info.json"
    info = read_json(path)
    edit(info)
    path.write_text(json.dumps(info), encoding="utf-8")


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda info: info.pop("service"), "no source image service"),
        (lambda info: info["service"][0].update(width=901), "source image service is 901x700, info.json 900x700"),
        (lambda info: info["service"][0].update(id="https://elsewhere/x.tif"), "should be image/tiff at"),
    ],
)
def test_check_validates_the_source_advertisements(originals: Path, tmp_path: Path, client: dict, edit, message):
    out = tmp_path / "_site"
    run_build(originals, out, browser_cfg(client))
    assert check(out=out, base_url=BASE).errors == []
    _edit_info(out, edit)
    errors = check(out=out, base_url=BASE).errors
    assert any(message in e for e in errors), errors


def test_thumbnails_point_at_published_previews(originals: Path, tmp_path: Path, client: dict):
    out = tmp_path / "_site"
    run_build(originals, out, browser_cfg(client, thumbnail_width=400))
    manifest = read_json(out / "iiif" / "manifests" / "single-photo.json")
    thumb = manifest["thumbnail"][0]["id"]
    assert (out / thumb[len(BASE) + 1 :]).exists()


@pytest.mark.parametrize("mode", ["RGB", "L"])
def test_pyramidal_tiff_is_readable(tmp_path: Path, mode: str):
    source = Image.new("RGB", (1100, 700), (200, 30, 40))
    source.paste((20, 120, 220), (600, 0, 1100, 700))
    image = source.convert(mode)
    path = tmp_path / "pyramid.tif"
    levels = write_pyramidal_tiff(image, path, quality=90)
    assert levels == 4  # 1100 -> 550 -> 275 -> 138 (fits in one 256 tile)

    with Image.open(path) as tiff:
        assert tiff.n_frames == levels
        assert tiff.size == (1100, 700)
        assert tiff.tag_v2[322] == 256  # tiled
        assert tiff.tag_v2[259] == 7  # JPEG
        assert tiff.tag_v2[262] == (6 if mode == "RGB" else 1)  # YCbCr / MinIsBlack
        tiff.load()
        assert tiff.mode == mode
        left = tiff.convert("RGB").getpixel((100, 100))
        right = tiff.convert("RGB").getpixel((900, 600))
        if mode == "RGB":
            assert abs(left[0] - 200) < 12 and abs(right[2] - 220) < 12
        tiff.seek(levels - 1)
        tiff.load()
        assert tiff.size == (138, 88)


def test_browser_factors_reach_thumbnail_sizes():
    assert browser_factors(900, 700, 1000) == [1, 2, 4, 8]  # down to ~100px
    assert browser_factors(6000, 4000, 1000) == [8, 16, 32]
    # Never smaller than one preview, even for tiny images.
    assert browser_factors(80, 60, 1000) == [1]


def test_config_validation(tmp_path: Path):
    path = tmp_path / "config.yml"
    path.write_text("tiles: browser\nbrowser_fallback_size: 1200\n", encoding="utf-8")
    cfg = load_config(path)
    assert cfg.browser and cfg.browser_fallback_size == 1200
    assert cfg.derivative_params["tiles"] == "browser"

    path.write_text("tiles: lean\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="prebuilt, browser"):
        load_config(path)
    path.write_text("tiles: browser\nbrowser_fallback_size: 10\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="at least 64"):
        load_config(path)
    path.write_text("iiif_wasm: 0.1.0\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="iiif_wasm"):
        load_config(path)
