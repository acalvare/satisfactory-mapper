"""Satisfactory Wiki (satisfactory.wiki.gg) item icon fetcher and local cache helpers.

Uses Python standard library only (`urllib.request`, `urllib.parse`, `json`) with a
polite User-Agent to batch-query MediaWiki `prop=imageinfo` in chunks of 30 titles,
validate downloaded image magic bytes (PNG/WebP/JPEG), and atomically persist icons
into `DATA_DIR/item-icons/<item_class>.png`.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

WIKI_API_URL = "https://satisfactory.wiki.gg/api.php"
USER_AGENT = "SatisfactoryMapper/1.2 (local item icon cache; https://satisfactory.wiki.gg)"
DEFAULT_BATCH_SIZE = 30
DEFAULT_THUMB_WIDTH = 128

SAFE_ICON_CLASS_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

# Explicit display-name-to-wiki-file overrides where wiki.gg uses a slightly different title
_WIKI_TITLE_OVERRIDES: dict[str, list[str]] = {
    "Desc_IronScrew_C": ["File:Screw.png", "File:Screws.png"],
    "Desc_AlienDNACapsule_C": ["File:Alien_DNA_Capsule.png"],
    "Desc_WAT1_C": ["File:Somersloop.png"],
    "Desc_WAT2_C": ["File:Mercer_Sphere.png"],
    "Desc_Crystal_C": ["File:Blue_Power_Slug.png"],
    "Desc_Crystal_mk2_C": ["File:Yellow_Power_Slug.png"],
    "Desc_Crystal_mk3_C": ["File:Purple_Power_Slug.png"],
    "Desc_OreGold_C": ["File:Caterium_Ore.png"],
    "Desc_GoldIngot_C": ["File:Caterium_Ingot.png"],
    "Desc_GenericBiomass_C": ["File:Biomass.png"],
    "Desc_SpaceElevatorPart_1_C": ["File:Smart_Plating.png"],
    "Desc_SpaceElevatorPart_2_C": ["File:Versatile_Framework.png"],
    "Desc_SpaceElevatorPart_3_C": ["File:Automated_Wiring.png"],
    "Desc_SpaceElevatorPart_4_C": ["File:Modular_Engine.png"],
    "Desc_SpaceElevatorPart_5_C": ["File:Adaptive_Control_Unit.png"],
    "Desc_SpaceElevatorPart_6_C": ["File:Magnetic_Field_Generator.png"],
    "Desc_SpaceElevatorPart_7_C": ["File:Assembly_Director_System.png"],
    "Desc_SpaceElevatorPart_8_C": ["File:Thermal_Propulsion_Rocket.png"],
    "Desc_SpaceElevatorPart_9_C": ["File:Nuclear_Pasta.png"],
    "Desc_SpaceElevatorPart_10_C": ["File:Biochemical_Sculptor.png"],
    "Desc_SpaceElevatorPart_11_C": ["File:Ballistic_Warp_Drive.png"],
    "Desc_SpaceElevatorPart_12_C": ["File:AI_Expansion_Server.png"],
}


@dataclass
class IconFetchSummary:
    """Result summary returned by `fetch_wiki_icons`."""

    downloaded: int
    skipped: int
    failed: int
    total_cached: int
    cached_item_classes: list[str] = field(default_factory=list)
    failed_items: list[str] = field(default_factory=list)


def validate_item_class_filename(item_class: str) -> str:
    """Validate an item_class token for safe single-segment file access."""
    if not item_class or not isinstance(item_class, str):
        raise ValueError("Item class must be a non-empty string.")
    if ".." in item_class or "/" in item_class or "\\" in item_class or "\x00" in item_class:
        raise ValueError(f"Unsafe item class filename: {item_class!r}")
    if not SAFE_ICON_CLASS_RE.fullmatch(item_class):
        raise ValueError(f"Invalid characters in item class filename: {item_class!r}")
    if item_class in (".", ".."):
        raise ValueError(f"Unsafe item class filename: {item_class!r}")
    return item_class


def detect_image_mime(data: bytes) -> str | None:
    """Return true image MIME type from PNG/JPEG/WebP magic bytes, or None if invalid."""
    if len(data) < 12:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def detect_image_mime_from_file(path: Path) -> str | None:
    """Read magic bytes from an existing file and return true image MIME type or None."""
    try:
        with path.open("rb") as fh:
            header = fh.read(16)
    except OSError:
        return None
    return detect_image_mime(header)


def is_valid_cached_icon(path: Path) -> bool:
    """Return True if path exists and starts with valid PNG/JPEG/WebP magic bytes."""
    if not path.is_file():
        return False
    try:
        if path.stat().st_size < 24:
            return False
    except OSError:
        return False
    return detect_image_mime_from_file(path) is not None


def resolve_icon_path(icons_dir: Path, item_class: str) -> Path:
    """Resolve and containment-check `icons_dir / f'{item_class}.png'`."""
    safe_cls = validate_item_class_filename(item_class)
    base_dir = icons_dir.resolve()
    target = (base_dir / f"{safe_cls}.png").resolve()
    try:
        target.relative_to(base_dir)
    except ValueError as exc:
        raise ValueError(f"Path traversal blocked for {item_class!r}") from exc
    return target


def list_cached_item_icons(icons_dir: Path) -> list[str]:
    """List sorted item_class names for all valid cached icon files in icons_dir."""
    if not icons_dir.is_dir():
        return []
    cached: list[str] = []
    for entry in icons_dir.iterdir():
        if not entry.is_file() or entry.suffix.lower() != ".png":
            continue
        stem = entry.stem
        try:
            validate_item_class_filename(stem)
        except ValueError:
            continue
        if is_valid_cached_icon(entry):
            cached.append(stem)
    cached.sort()
    return cached


def _primary_wiki_title(display_name: str) -> str:
    cleaned = re.sub(r"\s+", "_", display_name.strip())
    return f"File:{cleaned}.png"


def _fallback_wiki_titles(item_class: str, display_name: str) -> list[str]:
    """Generate secondary MediaWiki File: titles for items missing on first pass."""
    cands: list[str] = []
    if item_class in _WIKI_TITLE_OVERRIDES:
        cands.extend(_WIKI_TITLE_OVERRIDES[item_class])

    name = display_name.strip()
    if not name:
        return cands

    # Try stripping parenthetical suffixes, e.g. "Biofuel (Solid)" -> "Biofuel"
    no_parens = re.sub(r"\s*\([^)]*\)\s*", " ", name).strip()
    if no_parens and no_parens != name:
        cands.append(_primary_wiki_title(no_parens))

    # Try singularizing trailing 's' (e.g. Screws -> Screw, Leaves -> Leaf)
    if name.lower().endswith("s") and not name.lower().endswith("ss") and len(name) > 3:
        cands.append(_primary_wiki_title(name[:-1]))

    # Try replacing '/' or '-' variants
    if "/" in name:
        cands.append(_primary_wiki_title(name.replace("/", "_")))
    if "-" in name:
        cands.append(_primary_wiki_title(name.replace("-", " ")))

    # Try Title Case variant for lowercase words
    titled = " ".join(w if w.isupper() else w.capitalize() for w in name.split())
    if titled != name:
        cands.append(_primary_wiki_title(titled))

    # Deduplicate preserving order
    seen: set[str] = set()
    out: list[str] = []
    for t in cands:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def _http_get_bytes(url: str, *, timeout: float = 20.0, retries: int = 2) -> bytes:
    """Download bytes over HTTP(S) with polite User-Agent and gentle retry on 429/5xx."""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "*/*",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(0.75 * (attempt + 1))
                continue
            raise
        except urllib.error.URLError as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _query_mediawiki_image_urls(
    titles: list[str],
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    thumb_width: int = DEFAULT_THUMB_WIDTH,
    timeout: float = 20.0,
) -> dict[str, str]:
    """Query satisfactory.wiki.gg MediaWiki API in batches and map requested title -> image URL."""
    unique_titles: list[str] = []
    seen: set[str] = set()
    for t in titles:
        if t and t not in seen:
            seen.add(t)
            unique_titles.append(t)

    resolved: dict[str, str] = {}
    step = max(1, min(int(batch_size), 50))
    for i in range(0, len(unique_titles), step):
        batch = unique_titles[i : i + step]
        params = urllib.parse.urlencode(
            {
                "action": "query",
                "titles": "|".join(batch),
                "prop": "imageinfo",
                "iiprop": "url",
                "iiurlwidth": str(thumb_width),
                "redirects": "1",
                "format": "json",
            }
        )
        url = f"{WIKI_API_URL}?{params}"
        try:
            raw = _http_get_bytes(url, timeout=timeout)
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            continue

        query_obj = payload.get("query") if isinstance(payload, dict) else None
        if not isinstance(query_obj, dict):
            continue

        norm_map: dict[str, str] = {}
        for entry in query_obj.get("normalized") or []:
            if isinstance(entry, dict) and entry.get("from") and entry.get("to"):
                norm_map[str(entry["from"])] = str(entry["to"])

        redir_map: dict[str, str] = {}
        for entry in query_obj.get("redirects") or []:
            if isinstance(entry, dict) and entry.get("from") and entry.get("to"):
                redir_map[str(entry["from"])] = str(entry["to"])

        pages = query_obj.get("pages") or {}
        pages_by_title: dict[str, dict[str, Any]] = {}
        if isinstance(pages, dict):
            for page in pages.values():
                if isinstance(page, dict) and page.get("title"):
                    pages_by_title[str(page["title"])] = page

        for req_title in batch:
            cur = norm_map.get(req_title, req_title)
            for _ in range(5):
                nxt = redir_map.get(cur)
                if not nxt or nxt == cur:
                    break
                cur = nxt
            page = pages_by_title.get(cur)
            if not page or "missing" in page:
                continue
            ii_list = page.get("imageinfo")
            if not isinstance(ii_list, list) or not ii_list:
                continue
            info = ii_list[0]
            if not isinstance(info, dict):
                continue
            img_url = str(info.get("thumburl") or info.get("url") or "").strip()
            if img_url:
                resolved[req_title] = img_url

    return resolved


def _download_and_write_icon(
    item_class: str,
    image_url: str,
    out_dir: Path,
    *,
    timeout: float = 20.0,
) -> bool:
    """Download an icon, validate PNG/JPEG/WebP magic bytes, and write atomically."""
    try:
        target = resolve_icon_path(out_dir, item_class)
        raw = _http_get_bytes(image_url, timeout=timeout)
    except Exception:
        return False

    if len(raw) < 24 or detect_image_mime(raw) is None:
        return False

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        tmp_path.write_bytes(raw)
        os.replace(tmp_path, target)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return False
    return True


def fetch_wiki_icons(
    catalog_items: dict[str, dict[str, Any]],
    out_dir: Path,
    *,
    force: bool = False,
    batch_size: int = DEFAULT_BATCH_SIZE,
    thumb_width: int = DEFAULT_THUMB_WIDTH,
    timeout: float = 20.0,
    max_workers: int = 4,
    progress_cb: Callable[[str], None] | None = None,
) -> IconFetchSummary:
    """Download missing Satisfactory item icons from satisfactory.wiki.gg into out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)

    skipped = 0
    to_fetch: list[tuple[str, str]] = []

    for item_class in sorted(catalog_items.keys()):
        try:
            safe_cls = validate_item_class_filename(item_class)
        except ValueError:
            continue
        meta = catalog_items.get(item_class) or {}
        display_name = str(meta.get("display_name") or "").strip()
        if not display_name:
            continue

        target = out_dir / f"{safe_cls}.png"
        if not force and is_valid_cached_icon(target):
            skipped += 1
            continue
        to_fetch.append((safe_cls, display_name))

    if not to_fetch:
        cached = list_cached_item_icons(out_dir)
        return IconFetchSummary(
            downloaded=0,
            skipped=skipped,
            failed=0,
            total_cached=len(cached),
            cached_item_classes=cached,
            failed_items=[],
        )

    # Pass 1: primary File:<Display_Name>.png titles in batches of 30
    item_to_primary_title: dict[str, str] = {}
    for cls_name, disp in to_fetch:
        override = _WIKI_TITLE_OVERRIDES.get(cls_name)
        item_to_primary_title[cls_name] = override[0] if override else _primary_wiki_title(disp)

    if progress_cb:
        progress_cb(
            f"Querying satisfactory.wiki.gg for {len(to_fetch)} item icons "
            f"(batch_size={batch_size})..."
        )

    url_by_title = _query_mediawiki_image_urls(
        list(item_to_primary_title.values()),
        batch_size=batch_size,
        thumb_width=thumb_width,
        timeout=timeout,
    )

    item_to_url: dict[str, str] = {}
    missing_pass1: list[tuple[str, str]] = []
    for cls_name, disp in to_fetch:
        primary_t = item_to_primary_title[cls_name]
        u = url_by_title.get(primary_t)
        if u:
            item_to_url[cls_name] = u
        else:
            missing_pass1.append((cls_name, disp))

    # Pass 2: fallback titles for any items missing on pass 1
    if missing_pass1:
        fallback_map: dict[str, list[str]] = {}
        fallback_titles: list[str] = []
        for cls_name, disp in missing_pass1:
            primary_t = item_to_primary_title[cls_name]
            fb = [t for t in _fallback_wiki_titles(cls_name, disp) if t != primary_t]
            if fb:
                fallback_map[cls_name] = fb
                fallback_titles.extend(fb)
        if fallback_titles:
            fb_urls = _query_mediawiki_image_urls(
                fallback_titles,
                batch_size=batch_size,
                thumb_width=thumb_width,
                timeout=timeout,
            )
            for cls_name, fb_list in fallback_map.items():
                for t in fb_list:
                    if t in fb_urls:
                        item_to_url[cls_name] = fb_urls[t]
                        break

    # Download resolved URLs politely and validate magic bytes before atomic write
    downloaded = 0
    failed_items: list[str] = []

    for cls_name, _disp in to_fetch:
        if cls_name not in item_to_url:
            failed_items.append(cls_name)

    workers = max(1, min(int(max_workers), 6))
    if item_to_url:
        if progress_cb:
            progress_cb(f"Downloading {len(item_to_url)} resolved icon images...")
        if workers == 1 or len(item_to_url) <= 2:
            for cls_name, img_url in item_to_url.items():
                ok = _download_and_write_icon(cls_name, img_url, out_dir, timeout=timeout)
                if ok:
                    downloaded += 1
                else:
                    failed_items.append(cls_name)
        else:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                fut_to_cls = {
                    pool.submit(
                        _download_and_write_icon,
                        cls_name,
                        img_url,
                        out_dir,
                        timeout=timeout,
                    ): cls_name
                    for cls_name, img_url in item_to_url.items()
                }
                for fut in as_completed(fut_to_cls):
                    cls_name = fut_to_cls[fut]
                    try:
                        ok = fut.result()
                    except Exception:
                        ok = False
                    if ok:
                        downloaded += 1
                    else:
                        failed_items.append(cls_name)

    failed_items.sort()
    cached = list_cached_item_icons(out_dir)
    return IconFetchSummary(
        downloaded=downloaded,
        skipped=skipped,
        failed=len(failed_items),
        total_cached=len(cached),
        cached_item_classes=cached,
        failed_items=failed_items,
    )
