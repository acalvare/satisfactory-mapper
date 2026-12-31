#!/usr/bin/env python3
"""Fetch the official high-resolution Satisfactory terrain map from satisfactory.wiki.gg.

Uses Python standard library only (urllib.request) with a polite User-Agent.
Saves into a local gitignored data directory (default: data/docker-dev/terrain_map.png)
so Satisfactory Mapper automatically discovers it with official 1.0/1.2 map bounds:
  p1_img = (0, 0) -> p1_world_m = (-3246, -3750) m
  p2_img = (1, 1) -> p2_world_m = ( 4253,  3750) m
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

WIKI_API_URL = "https://satisfactory.wiki.gg/api.php"
USER_AGENT = (
    "SatisfactoryMapper/0.1 "
    "(local terrain backdrop fetcher; https://satisfactory.wiki.gg/wiki/Map; Python urllib)"
)

KNOWN_MAP_TITLES = [
    "File:Map_hi-res.png",
    "File:Map_1.0.png",
    "File:Map.png",
    "File:Map.jpg",
    "File:Biome_Map.jpg",
    "File:Biome_Map.png",
]


@dataclass(frozen=True)
class WikiImageCandidate:
    title: str
    url: str
    width: int
    height: int
    size: int
    mime: str


def _http_get_bytes(url: str, *, timeout: float = 30.0) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _wiki_api_json(params: dict[str, str], *, timeout: float = 20.0) -> dict[str, Any]:
    query = urllib.parse.urlencode({**params, "format": "json"})
    raw = _http_get_bytes(f"{WIKI_API_URL}?{query}", timeout=timeout)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError("Unexpected non-object JSON from MediaWiki API")
    return data


def _fetch_map_page_image_titles() -> list[str]:
    """Ask the MediaWiki API for all File:* images embedded on the wiki Map page."""
    try:
        data = _wiki_api_json({"action": "parse", "page": "Map", "prop": "images"})
    except Exception:
        return []
    images = data.get("parse", {}).get("images", [])
    if not isinstance(images, list):
        return []
    titles: list[str] = []
    for name in images:
        if not isinstance(name, str):
            continue
        low = name.lower()
        if not low.endswith((".png", ".jpg", ".jpeg", ".webp")):
            continue
        if "map" in low or "biome" in low or "world" in low or "terrain" in low:
            titles.append(f"File:{name}")
    return titles


def _query_imageinfo(titles: list[str]) -> list[WikiImageCandidate]:
    """Query MediaWiki imageinfo (url, size, dimensions, mime) in batches."""
    seen: set[str] = set()
    unique_titles: list[str] = []
    for t in titles:
        if t not in seen:
            seen.add(t)
            unique_titles.append(t)

    candidates: list[WikiImageCandidate] = []
    batch_size = 20
    for i in range(0, len(unique_titles), batch_size):
        batch = unique_titles[i : i + batch_size]
        data = _wiki_api_json(
            {
                "action": "query",
                "titles": "|".join(batch),
                "prop": "imageinfo",
                "iiprop": "url|size|mime",
            }
        )
        pages = data.get("query", {}).get("pages", {})
        if not isinstance(pages, dict):
            continue
        for page in pages.values():
            if not isinstance(page, dict) or "missing" in page:
                continue
            ii_list = page.get("imageinfo")
            if not isinstance(ii_list, list) or not ii_list:
                continue
            info = ii_list[0]
            url = str(info.get("url") or "")
            if not url:
                continue
            candidates.append(
                WikiImageCandidate(
                    title=str(page.get("title") or ""),
                    url=url,
                    width=int(info.get("width") or 0),
                    height=int(info.get("height") or 0),
                    size=int(info.get("size") or 0),
                    mime=str(info.get("mime") or ""),
                )
            )
    return candidates


def _score_candidate(cand: WikiImageCandidate, *, variant: str) -> tuple[int, int, int]:
    """Rank candidates so clean high-res square terrain maps come first."""
    low = cand.title.lower()
    score = 0

    # Strongly prefer square-ish full world maps (Satisfactory map is 1:1)
    if cand.width > 0 and cand.height > 0:
        aspect = max(cand.width, cand.height) / max(1, min(cand.width, cand.height))
        if aspect <= 1.08:
            score += 40
        elif aspect <= 1.25:
            score += 10
        else:
            score -= 60

    # High resolution preference
    if cand.width >= 2048 and cand.height >= 2048:
        score += 35
    elif cand.width >= 1024 and cand.height >= 1024:
        score += 20
    else:
        score -= 40

    # Penalize icons, UI screenshots, resource overlays, cave/road overlays, old updates
    for penalty_kw in (
        "icon",
        "radar",
        "tower",
        "cave",
        "resource",
        "node",
        "slug",
        "crash",
        "hard_drive",
        "hard drive",
        "somersloop",
        "mercer",
        "sphere",
        "road",
        "border",
        "ui",
        "menu",
        "legend",
        "elevation",
        "update_3",
        "update_4",
        "update_5",
        "update_6",
        "update_7",
        "update_8",
        "u3",
        "u4",
        "u5",
        "u6",
        "u7",
        "u8",
    ):
        if penalty_kw in low:
            score -= 45

    is_biome = "biome" in low
    if variant == "biome":
        if is_biome:
            score += 55
        elif low in ("file:map.png", "file:map.jpg", "file:map_1.0.png", "file:map_hi-res.png"):
            score += 20
    else:
        # Default "terrain": prefer clean official in-game world map without biome labels
        if low in ("file:map_hi-res.png", "file:map_1.0.png", "file:map.png", "file:map.jpg"):
            score += 65
        elif "map" in low and not is_biome:
            score += 35
        elif is_biome:
            score += 15

    if "1.0" in low or "1.1" in low or "1.2" in low or "hi-res" in low or "hires" in low:
        score += 15

    if cand.mime in ("image/png", "image/webp", "image/jpeg"):
        score += 10

    return (score, cand.width * cand.height, cand.size)


def inspect_image_bytes(data: bytes) -> tuple[str, int, int]:
    """Validate image magic bytes and return (format_name, width, height)."""
    if len(data) < 24:
        raise ValueError(f"Downloaded data too small ({len(data)} bytes)")

    # PNG
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        if data[12:16] != b"IHDR":
            raise ValueError("Malformed PNG: missing IHDR chunk")
        width, height = struct.unpack(">II", data[16:24])
        return ("PNG", width, height)

    # JPEG
    if data.startswith(b"\xff\xd8\xff"):
        idx = 2
        length = len(data)
        sof_markers = {
            0xC0, 0xC1, 0xC2, 0xC3,
            0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB,
            0xCD, 0xCE, 0xCF,
        }
        while idx < length:
            while idx < length and data[idx] != 0xFF:
                idx += 1
            while idx < length and data[idx] == 0xFF:
                idx += 1
            if idx >= length:
                break
            marker = data[idx]
            idx += 1
            if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                continue
            if idx + 2 > length:
                break
            seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
            if seg_len < 2 or idx + seg_len > length:
                break
            if marker in sof_markers:
                if idx + 7 > length:
                    break
                height, width = struct.unpack(">HH", data[idx + 3 : idx + 7])
                return ("JPEG", width, height)
            idx += seg_len
        raise ValueError("Malformed JPEG: SOF frame with dimensions not found")

    # WebP
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        chunk = data[12:16]
        if chunk == b"VP8X" and len(data) >= 30:
            width = 1 + int.from_bytes(data[24:27], "little")
            height = 1 + int.from_bytes(data[27:30], "little")
            return ("WebP", width, height)
        if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
            bits = struct.unpack("<I", data[21:25])[0]
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            return ("WebP", width, height)
        if chunk == b"VP8 " and len(data) >= 30:
            width = struct.unpack("<H", data[26:28])[0] & 0x3FFF
            height = struct.unpack("<H", data[28:30])[0] & 0x3FFF
            return ("WebP", width, height)
        raise ValueError(f"Unsupported WebP chunk header: {chunk!r}")

    raise ValueError(
        f"Unrecognized image format (magic bytes: {data[:12].hex()})"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Download the official high-resolution Satisfactory terrain map from satisfactory.wiki.gg."
    )
    parser.add_argument(
        "--out",
        default="data/docker-dev/terrain_map.png",
        help="Destination path inside a gitignored data directory (default: data/docker-dev/terrain_map.png)",
    )
    parser.add_argument(
        "--variant",
        choices=("terrain", "biome"),
        default="terrain",
        help="Preferred map variant: clean in-game terrain map or biome overlay (default: terrain)",
    )
    parser.add_argument(
        "--title",
        default=None,
        help="Explicit MediaWiki file title override (e.g. File:Biome_Map.jpg)",
    )
    parser.add_argument(
        "--min-bytes",
        type=int,
        default=500_000,
        help="Minimum valid image size in bytes (default: 500000)",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List discovered wiki map candidates and exit without downloading",
    )
    args = parser.parse_args(argv)

    if args.title:
        titles = [args.title if args.title.startswith("File:") else f"File:{args.title}"]
    else:
        titles = list(KNOWN_MAP_TITLES) + _fetch_map_page_image_titles()

    candidates = _query_imageinfo(titles)
    if not candidates:
        print("Error: no map image candidates returned by satisfactory.wiki.gg API.", file=sys.stderr)
        return 1

    ranked = sorted(
        candidates,
        key=lambda c: _score_candidate(c, variant=args.variant),
        reverse=True,
    )

    if args.list:
        print(f"Discovered {len(ranked)} map candidates on satisfactory.wiki.gg:")
        for idx, c in enumerate(ranked, start=1):
            sc = _score_candidate(c, variant=args.variant)
            print(
                f"  {idx:2d}. {c.title} | {c.width}x{c.height} | "
                f"{c.size / 1024:.1f} KiB | {c.mime} | score={sc[0]} | {c.url}"
            )
        return 0

    chosen: WikiImageCandidate | None = None
    for c in ranked:
        if c.size >= args.min_bytes or args.title:
            chosen = c
            break
    if chosen is None:
        chosen = ranked[0]

    print(
        f"Downloading {chosen.title} ({chosen.width}x{chosen.height}, "
        f"{chosen.size / 1024:.1f} KiB, {chosen.mime})..."
    )
    print(f"  Source URL: {chosen.url}")

    try:
        raw = _http_get_bytes(chosen.url, timeout=60.0)
    except urllib.error.URLError as exc:
        print(f"Error downloading map image: {exc}", file=sys.stderr)
        return 1

    if len(raw) < args.min_bytes:
        print(
            f"Error: downloaded file is {len(raw)} bytes, below --min-bytes ({args.min_bytes}).",
            file=sys.stderr,
        )
        return 1

    try:
        fmt, width, height = inspect_image_bytes(raw)
    except ValueError as exc:
        print(f"Error: image validation failed: {exc}", file=sys.stderr)
        return 1

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp_path.write_bytes(raw)
    os.replace(tmp_path, out_path)

    print(f"Saved validated {fmt} terrain map to {out_path}")
    print(f"  Dimensions: {width} x {height} px")
    print(f"  Size:       {len(raw):,} bytes ({len(raw) / (1024 * 1024):.2f} MiB)")
    print("  Official 1.0/1.2 bounds: (0, 0) -> (-3246, -3750) m, (1, 1) -> (4253, 3750) m")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
