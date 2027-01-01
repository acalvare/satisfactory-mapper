#!/usr/bin/env python3
"""Download Satisfactory 1.2.6 item icons from satisfactory.wiki.gg into a local cache.

Uses Python standard library only via `app.infra.wiki_icons` and saves icons into
a gitignored directory (default: `data/docker-dev/item-icons/`).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.infra.catalog import DEFAULT_CATALOG_PATH, GameCatalog  # noqa: E402
from app.infra.wiki_icons import (  # noqa: E402
    DEFAULT_BATCH_SIZE,
    DEFAULT_THUMB_WIDTH,
    fetch_wiki_icons,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch Satisfactory 1.2.6 item icons from satisfactory.wiki.gg "
            "into a local gitignored directory."
        )
    )
    parser.add_argument(
        "--out",
        default="data/docker-dev/item-icons",
        help="Output directory for cached item icon PNGs (default: data/docker-dev/item-icons)",
    )
    parser.add_argument(
        "--catalog",
        default=str(DEFAULT_CATALOG_PATH),
        help="Path to catalog_1_2.json (default: backend/app/data/catalog_1_2.json)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download icons even if valid cached files already exist",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"MediaWiki API query batch size (default: {DEFAULT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--thumb-width",
        type=int,
        default=DEFAULT_THUMB_WIDTH,
        help=f"Requested wiki thumbnail width in px (default: {DEFAULT_THUMB_WIDTH})",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Concurrent download workers (default: 4)",
    )
    args = parser.parse_args(argv)

    catalog = GameCatalog.load(catalog_path=Path(args.catalog))
    out_dir = Path(args.out)

    summary = fetch_wiki_icons(
        catalog.items,
        out_dir,
        force=args.force,
        batch_size=args.batch_size,
        thumb_width=args.thumb_width,
        max_workers=args.workers,
        progress_cb=lambda msg: print(msg),
    )

    print(
        f"Item icon fetch complete: downloaded={summary.downloaded}, "
        f"skipped={summary.skipped}, failed={summary.failed}, "
        f"total_cached={summary.total_cached} / {len(catalog.items)} "
        f"(dir={out_dir})"
    )
    if summary.failed_items:
        preview = ", ".join(summary.failed_items[:15])
        extra = f" (+{len(summary.failed_items) - 15} more)" if len(summary.failed_items) > 15 else ""
        print(f"Unresolved items ({len(summary.failed_items)}): {preview}{extra}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
