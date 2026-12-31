"""CLI wrapper to build or extend an offline OpenTopoMap MBTiles pack for Morocco routes."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.tile_downloader import (
    download_tiles_to_mbtiles,
    extract_points_from_gpx,
    plan_bbox_tiles,
    plan_corridor_tiles,
)

MAIN_FOUR = [
    "Morocco_2027_OSM_Hybrid_v3.gpx",
    "Morocco_2027_OSM_Max_Sand.gpx",
    "Morocco_2027_OSM_Master_Expedition.gpx",
    "Dakhla_Challenge_2012.gpx",
]


def main() -> None:
    parser = argparse.ArgumentParser(description="Build/extend Offline OpenTopoMap MBTiles pack")
    parser.add_argument(
        "--output",
        default=str(REPO_ROOT / "data" / "tiles" / "morocco_opentopo.mbtiles"),
        help="Destination .mbtiles path",
    )
    parser.add_argument(
        "--mode",
        choices=("starter", "corridor"),
        default="corridor",
        help="starter = Morocco z5-8 + all-route z9 + main-4 z10; corridor = custom zoom range along routes",
    )
    parser.add_argument("--routes-dir", default=str(REPO_ROOT / "routes"))
    parser.add_argument("--route", action="append", help="Specific GPX filename(s) inside routes/")
    parser.add_argument("--minzoom", type=int, default=10)
    parser.add_argument("--maxzoom", type=int, default=11)
    parser.add_argument("--pad", type=int, default=0, help="Tile padding around corridor points (0 or 1)")
    parser.add_argument("--delay", type=float, default=0.22, help="Delay between requests (seconds)")
    args = parser.parse_args()

    routes_dir = Path(args.routes_dir)
    out_path = Path(args.output)
    tiles = []

    if args.mode == "starter":
        # Full Morocco + Western Sahara z5-z8
        tiles.extend(plan_bbox_tiles(21.8, -17.0, 36.1, -1.0, 5, 8))
        # All 5 routes corridor z9 (pad=1)
        all_pts = []
        for gpx in sorted(routes_dir.glob("*.gpx")):
            all_pts.extend(extract_points_from_gpx(gpx))
        tiles.extend(plan_corridor_tiles(all_pts, 9, 9, pad=1))
        # Main 4 expedition routes exact corridor z10 (pad=0)
        main_pts = []
        for name in MAIN_FOUR:
            p = routes_dir / name
            if p.exists():
                main_pts.extend(extract_points_from_gpx(p))
        tiles.extend(plan_corridor_tiles(main_pts, 10, 10, pad=0))
    else:
        selected = args.route or MAIN_FOUR
        pts = []
        for name in selected:
            p = routes_dir / name
            if p.exists():
                pts.extend(extract_points_from_gpx(p))
        if not pts:
            raise SystemExit("No GPX points found for selected routes.")
        tiles.extend(plan_corridor_tiles(pts, args.minzoom, args.maxzoom, pad=args.pad))

    unique_count = len(set(tiles))
    print(f"Planning {unique_count} OpenTopoMap tiles -> {out_path}")

    def _progress(p: dict) -> None:
        total = p["total"]
        processed = p["done"] + p["skipped"] + p["failed"]
        if processed % 25 == 0 or processed == total:
            print(
                f"  [{processed}/{total}] z={p['current_zoom']} "
                f"new={p['done']} cached={p['skipped']} failed={p['failed']}",
                flush=True,
            )

    res = download_tiles_to_mbtiles(out_path, tiles, delay_secs=args.delay, progress_cb=_progress)
    print(
        f"Done! new={res['done']} skipped={res['skipped']} failed={res['failed']} "
        f"total_in_pack={res['stats']['total_tiles']} size={res['stats']['size_mb']} MB"
    )
    print("Zoom breakdown:", res["stats"]["zooms"])


if __name__ == "__main__":
    main()
