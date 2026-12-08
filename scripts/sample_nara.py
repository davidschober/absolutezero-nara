#!/usr/bin/env python3
"""Pick a rough random sample of NARA high-resolution TIFFs from Wikimedia Commons.

The category
  Category:High-resolution TIFF images from the National Archives and Records Administration
has ~65,000 files, too many to list politely. Instead this jumps to random
two-letter sort-key prefixes (seeded, so reruns pick the same spots), fetches 30
files there in one API call, and keeps up to 8 per spot (two spots for
15) that are TIFFs under the size cap. Each one is written to originals/ with a
YAML sidecar built from its Commons file metadata; sample.json records the picks.

Standard library only:  python3 scripts/sample_nara.py [--count 15] [--seed 2026]
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://commons.wikimedia.org/w/api.php"
CATEGORY = "Category:High-resolution TIFF images from the National Archives and Records Administration"
USER_AGENT = os.environ.get(
    "SAMPLER_USER_AGENT", "absolutezero-nara-sampler/0.1 (https://github.com/davidschober/absolutezero-nara)"
)
PUBLIC_DOMAIN_MARK = "https://creativecommons.org/publicdomain/mark/1.0/"


def get(params: dict, retries: int = 8) -> dict:
    url = API + "?" + urllib.parse.urlencode({"format": "json", "formatversion": "2", "maxlag": "5", **params})
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.load(resp)
            if data.get("error", {}).get("code") == "maxlag":
                raise RuntimeError("maxlag")
            return data
        except Exception as exc:  # network hiccups, 429s, replication lag
            retry_after = getattr(exc, "headers", None) and exc.headers.get("Retry-After")
            wait = int(retry_after) if retry_after and retry_after.isdigit() else min(120, 5 * 2 ** attempt)
            print(f"  retry in {wait}s: {exc}", file=sys.stderr)
            time.sleep(wait)
    raise SystemExit(f"giving up on {url}")


def sample_spot(prefix: str, limit: int) -> list[dict]:
    """One request: `limit` files starting at a sort-key prefix, with their file info."""
    data = get({"action": "query", "generator": "categorymembers", "gcmtitle": CATEGORY,
                "gcmtype": "file", "gcmsort": "sortkey", "gcmstartsortkeyprefix": prefix,
                "gcmlimit": str(limit), "prop": "imageinfo",
                "iiprop": "url|size|mime|sha1|extmetadata", "iiextmetadatalanguage": "en"})
    return [p for p in data.get("query", {}).get("pages", []) if p.get("imageinfo")]


def text(value: str | None) -> str:
    """Commons extmetadata values are HTML fragments; flatten them to plain text."""
    if not value:
        return ""
    # Commons hides machine-readable copies (e.g. "date QS:P571,...") in display:none elements.
    value = re.sub(r"<(div|span)[^>]*display:\s*none[^>]*>.*?</\1>", "", value, flags=re.S)
    value = re.sub(r"<br\s*/?>", "\n", value)
    value = re.sub(r"<[^>]+>", "", value)
    value = html.unescape(value)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", value)).strip()


def slug(title: str, pageid: int) -> str:
    stem = re.sub(r"\.tiff?$", "", title.removeprefix("File:"), flags=re.I)
    stem = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")[:60].rstrip("-")
    return f"{stem}-{pageid}"


def yaml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)  # JSON strings are valid YAML scalars


def sidecar(page: dict) -> str:
    info = page["imageinfo"][0]
    meta = {k: v.get("value") for k, v in info.get("extmetadata", {}).items()}
    title = page["title"].removeprefix("File:")
    label = text(meta.get("ObjectName")) or re.sub(r"\.tiff?$", "", title, flags=re.I)
    summary = text(meta.get("ImageDescription"))
    if len(summary) > 1200:
        summary = summary[:1200].rsplit(" ", 1)[0] + "…"
    fields = [
        ("Date", text(meta.get("DateTimeOriginal"))),
        ("Creator", text(meta.get("Artist"))),
        ("Source", text(meta.get("Credit"))),
        ("License", text(meta.get("LicenseShortName")) or text(meta.get("UsageTerms"))),
        ("Wikimedia Commons", f'<a href="{info["descriptionurl"]}">{html.escape(title)}</a>'),
        ("Dimensions", f'{info["width"]} × {info["height"]} px'),
    ]
    lines = [f"label: {yaml_str(label[:200])}"]
    if summary:
        lines.append(f"summary: {yaml_str(summary)}")
    lines.append("metadata:")
    for k, v in fields:
        if v:
            lines += [f"  - label: {yaml_str(k)}", f"    value: {yaml_str(v[:1000])}"]
    lines += ["required_statement:", '  label: "Attribution"',
              '  value: "U.S. National Archives and Records Administration, via Wikimedia Commons"']
    licence = (meta.get("LicenseShortName") or "") + (meta.get("License") or "")
    if "public domain" in licence.lower() or licence.lower().startswith("pd"):
        lines.append(f"rights: {PUBLIC_DOMAIN_MARK}")
    return "\n".join(lines) + "\n"


def download(url: str, dest: Path, sha1: str, retries: int = 4) -> None:
    """Fetch one original, politely: wait out 429s (honouring Retry-After) and retry."""
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            h = hashlib.sha1()
            tmp = dest.with_suffix(".part")
            with urllib.request.urlopen(req, timeout=300) as resp, tmp.open("wb") as out:
                while chunk := resp.read(1 << 20):
                    h.update(chunk)
                    out.write(chunk)
            if h.hexdigest() != sha1:
                tmp.unlink()
                raise RuntimeError(f"sha1 mismatch for {url}")
            tmp.rename(dest)
            return
        except urllib.error.HTTPError as exc:
            if exc.code != 429 or attempt == retries - 1:
                raise
            retry_after = exc.headers.get("Retry-After", "")
            wait = int(retry_after) if retry_after.isdigit() else 60 * 2 ** attempt
            print(f"    429, waiting {wait}s", file=sys.stderr)
            time.sleep(wait)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", type=int, default=15)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--max-mb", type=float, default=50, help="skip files larger than this")
    ap.add_argument("--min-px", type=int, default=2000, help="skip files whose long edge is smaller")
    ap.add_argument("--out", type=Path, default=Path("originals"))
    ap.add_argument("--per-spot", type=int, default=8, help="files taken from each random jump")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    letters = "ABCDEFGHIJKLMNOPRSTUVWY"
    args.out.mkdir(exist_ok=True)
    failures = 0
    chosen: list[dict] = []
    spots: list[str] = []
    while len(chosen) < args.count and len(spots) < args.count * 3:
        prefix = rng.choice(letters) + rng.choice(letters.lower())
        spots.append(prefix)
        pages = sample_spot(prefix, 30)
        rng.shuffle(pages)
        taken = 0
        for page in pages:
            info = page["imageinfo"][0]
            if len(chosen) >= args.count or taken >= args.per_spot:
                break
            if info.get("mime") != "image/tiff" or info["size"] > args.max_mb * 1e6:
                continue
            if max(info["width"], info["height"]) < args.min_px:
                continue
            if any(c["pageid"] == page["pageid"] for c in chosen):
                continue
            name = slug(page["title"], page["pageid"])
            dest = args.out / f"{name}.tif"
            if not dest.exists():
                print(f"  [{len(chosen) + 1}/{args.count}] {prefix} {info['size'] / 1e6:5.1f} MB  {page['title']}",
                      file=sys.stderr)
                try:
                    download(info["url"], dest, info["sha1"])
                    failures = 0
                except Exception as exc:
                    failures += 1
                    print(f"    skipped: {exc}", file=sys.stderr)
                    if failures >= 3:
                        raise SystemExit("3 downloads in a row failed; stopping (rerun later to resume)")
                    continue
                finally:
                    time.sleep(5)  # between every download attempt, success or not
            (args.out / f"{name}.yml").write_text(sidecar(page), encoding="utf-8")
            chosen.append({"title": page["title"], "pageid": page["pageid"], "file": dest.name,
                           "size": info["size"], "width": info["width"], "height": info["height"],
                           "sha1": info["sha1"], "url": info["descriptionurl"]})
            taken += 1
        time.sleep(3)

    Path("sample.json").write_text(json.dumps(
        {"category": CATEGORY, "seed": args.seed, "spots": spots, "files": chosen},
        indent=2, ensure_ascii=False) + "\n")
    total = sum(c["size"] for c in chosen) / 1e6
    print(f"done: {len(chosen)} files, {total:.0f} MB", file=sys.stderr)


if __name__ == "__main__":
    main()
