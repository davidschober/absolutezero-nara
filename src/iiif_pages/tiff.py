"""Write tiled, pyramidal, JPEG-compressed TIFFs with nothing but Pillow.

Used by ``tiles: browser``: instead of publishing thousands of pre-rendered
tiles, the build publishes one of these per image and visitors' browsers read
just the tiles they need from it with HTTP Range requests.

Layout (the same one libvips and tifffile produce, and that the iiif-wasm
client reads):

* classic little-endian TIFF, one IFD per pyramid level, largest first;
  levels after the first are marked as reduced-resolution (NewSubfileType 1)
* square tiles, each a complete baseline JPEG stream (Compression 7, no
  shared JPEGTables), so any tile decodes on its own
* colour tiles are 4:2:0 JPEG tagged PhotometricInterpretation YCbCr with
  YCbCrSubSampling 2,2 (what libvips writes, and what libtiff requires for
  subsampled JPEG); grayscale tiles are MinIsBlack
* edge tiles are padded to the full tile size, as the TIFF spec requires
"""

from __future__ import annotations

import io
import math
import struct
from pathlib import Path
from typing import BinaryIO

from PIL import Image

TIFF_TILE = 256

# TIFF field types
SHORT, LONG = 3, 4

TAG_NEW_SUBFILE_TYPE = 254
TAG_IMAGE_WIDTH = 256
TAG_IMAGE_LENGTH = 257
TAG_BITS_PER_SAMPLE = 258
TAG_COMPRESSION = 259
TAG_PHOTOMETRIC = 262
TAG_SAMPLES_PER_PIXEL = 277
TAG_PLANAR_CONFIG = 284
TAG_TILE_WIDTH = 322
TAG_TILE_LENGTH = 323
TAG_TILE_OFFSETS = 324
TAG_TILE_BYTE_COUNTS = 325
TAG_YCBCR_SUBSAMPLING = 530
TAG_REFERENCE_BLACK_WHITE = 532
RATIONAL = 5

COMPRESSION_JPEG = 7
PHOTOMETRIC_MINISBLACK = 1
PHOTOMETRIC_YCBCR = 6


def pyramid_levels(image: Image.Image, tile: int = TIFF_TILE) -> list[Image.Image]:
    """Full resolution, then halvings until the level fits in a single tile."""
    levels = [image]
    factor = 1
    width, height = image.size
    while math.ceil(width / factor) > tile or math.ceil(height / factor) > tile:
        factor *= 2
        levels.append(image.reduce(factor))
    return levels


def _encode_tile(level: Image.Image, x: int, y: int, tile: int, quality: int) -> bytes:
    # crop() beyond the image edge pads with black; that area is never shown.
    crop = level.crop((x, y, x + tile, y + tile))
    buffer = io.BytesIO()
    # 4:2:0 chroma subsampling, matching the YCbCrSubSampling tag.
    crop.save(buffer, "JPEG", quality=quality, subsampling=2 if crop.mode == "RGB" else 0)
    return buffer.getvalue()


def _pad_to_word(handle: BinaryIO) -> None:
    if handle.tell() % 2:
        handle.write(b"\0")


def write_pyramidal_tiff(
    image: Image.Image,
    path: Path,
    *,
    quality: int = 85,
    tile: int = TIFF_TILE,
) -> int:
    """Write ``image`` (mode RGB or L) as a tiled pyramid. Returns the level count."""
    if image.mode not in ("RGB", "L"):
        raise ValueError(f"expected an RGB or L image, got {image.mode}")
    samples = 3 if image.mode == "RGB" else 1
    photometric = PHOTOMETRIC_YCBCR if samples == 3 else PHOTOMETRIC_MINISBLACK
    levels = pyramid_levels(image, tile)

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.write(b"II*\0")
        next_pointer = handle.tell()  # where the offset of the next IFD goes
        handle.write(struct.pack("<I", 0))

        for index, level in enumerate(levels):
            width, height = level.size
            across, down = math.ceil(width / tile), math.ceil(height / tile)

            offsets: list[int] = []
            counts: list[int] = []
            for row in range(down):
                for col in range(across):
                    data = _encode_tile(level, col * tile, row * tile, tile, quality)
                    _pad_to_word(handle)
                    offsets.append(handle.tell())
                    counts.append(len(data))
                    handle.write(data)

            def array(values: list[int], fmt: str) -> int:
                _pad_to_word(handle)
                at = handle.tell()
                handle.write(struct.pack(f"<{len(values)}{fmt}", *values))
                return at

            # Values that don't fit in an entry's 4-byte slot live out of line.
            bits_value = array([8] * samples, "H") if samples > 2 else 8
            offsets_value = array(offsets, "I") if len(offsets) > 1 else offsets[0]
            counts_value = array(counts, "I") if len(counts) > 1 else counts[0]
            # Full-range YCbCr, as in JFIF.
            refbw_value = array([0, 1, 255, 1, 128, 1, 255, 1, 128, 1, 255, 1], "I") if samples == 3 else 0

            entries = [
                (TAG_NEW_SUBFILE_TYPE, LONG, 1, 0 if index == 0 else 1),
                (TAG_IMAGE_WIDTH, LONG, 1, width),
                (TAG_IMAGE_LENGTH, LONG, 1, height),
                (TAG_BITS_PER_SAMPLE, SHORT, samples, bits_value),
                (TAG_COMPRESSION, SHORT, 1, COMPRESSION_JPEG),
                (TAG_PHOTOMETRIC, SHORT, 1, photometric),
                (TAG_SAMPLES_PER_PIXEL, SHORT, 1, samples),
                (TAG_PLANAR_CONFIG, SHORT, 1, 1),
                (TAG_TILE_WIDTH, LONG, 1, tile),
                (TAG_TILE_LENGTH, LONG, 1, tile),
                (TAG_TILE_OFFSETS, LONG, len(offsets), offsets_value),
                (TAG_TILE_BYTE_COUNTS, LONG, len(counts), counts_value),
            ]
            if samples == 3:
                entries += [
                    (TAG_YCBCR_SUBSAMPLING, SHORT, 2, 2 | (2 << 16)),
                    (TAG_REFERENCE_BLACK_WHITE, RATIONAL, 6, refbw_value),
                ]

            _pad_to_word(handle)
            ifd_at = handle.tell()
            handle.write(struct.pack("<H", len(entries)))
            for tag, field_type, count, value in entries:
                inline_short = field_type == SHORT and count == 1
                packed = struct.pack("<HH", value, 0) if inline_short else struct.pack("<I", value)
                handle.write(struct.pack("<HHI", tag, field_type, count) + packed)
            end_pointer = handle.tell()
            handle.write(struct.pack("<I", 0))

            # Link the previous IFD (or the header) to this one.
            handle.seek(next_pointer)
            handle.write(struct.pack("<I", ifd_at))
            handle.seek(0, io.SEEK_END)
            next_pointer = end_pointer

    return len(levels)
