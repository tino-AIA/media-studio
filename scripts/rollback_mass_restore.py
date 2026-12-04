import os
import sys
from concurrent.futures import ThreadPoolExecutor
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sync_common import (
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    supabase_patch_row,
)

WHITELIST_RESTORED_IDS = {
    "2-fast-2-furious-2003_20260822",
    "despicable-me-3-2017-fixed",
    "despicable-me-2-2013-fixed",
    "v-for-vendetta-2006-1080p",
    "peterpan-2-return-to-never-land",
    "7.7-blue-velvet-1986-mystery_202310",
    "emmanuelle-2-1975_202607",
    "emmanuelle-3-goodbye-emmanuelle-1977",
    "TheBalloonatic_697",
}


def rollback_mass_restored_movies():
    print("=== [PONIŠTAVANJE MASOVNOG VRAĆANJA v2 - BRZO] Čišćenje preostalih TV/opskurnih filmova ===", flush=True)
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
    }
    all_valid = []
    offset = 0
    page_size = 1000
    while True:
        h = dict(headers)
        h["Range"] = f"{offset}-{offset + page_size - 1}"
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,archive_id,tmdb_id,title,media_type,release_year,popularity_score,genres,is_valid&media_type=eq.movie&is_valid=eq.true&order=id.asc",
            headers=h,
            timeout=(5, 20),
        )
        if r.status_code not in (200, 206):
            break
        batch = r.json() or []
        if not batch:
            break
        all_valid.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size

    print(f"  Ukupno aktivnih filmova za provjeru: {len(all_valid)}", flush=True)

    by_tmdb = {}
    for row in all_valid:
        mid = int(row.get("tmdb_id") or 0)
        if mid > 0:
            by_tmdb.setdefault(mid, []).append(row)

    to_disable = []
    seen_ids = set()

    for mid, rows in by_tmdb.items():
        if len(rows) > 3:
            rows_sorted = sorted(rows, key=lambda x: float(x.get("popularity_score") or 0.0), reverse=True)
            for extra in rows_sorted[3:]:
                if extra["archive_id"] not in WHITELIST_RESTORED_IDS and extra["id"] not in seen_ids:
                    seen_ids.add(extra["id"])
                    to_disable.append((extra, "višak verzije (>3)"))

    for row in all_valid:
        if row["id"] in seen_ids:
            continue
        aid = str(row.get("archive_id") or "")
        if aid in WHITELIST_RESTORED_IDS:
            continue
        g_low = {str(g).lower() for g in (row.get("genres") or [])}
        if g_low & {"18+ soft", "18+ hard", "ex-yu filmovi", "ex-yu crtići", "klasični crtići", "disney kratki crtići"}:
            continue
        pop = float(row.get("popularity_score") or 0.0)
        mid = int(row.get("tmdb_id") or 0)
        if mid > 0 and pop <= 50.0:
            seen_ids.add(row["id"])
            to_disable.append((row, f"TV/opskurni film (popularity={pop})"))

    print(f"  Pronađeno ukupno {len(to_disable)} zapisa za gašenje u 24 paralelne niti...", flush=True)

    def disable_one(item):
        row, reason = item
        supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
        print(f"  ✕ Isključen ({reason}): {row['title']} ({row['archive_id']})", flush=True)

    with ThreadPoolExecutor(max_workers=24) as pool:
        list(pool.map(disable_one, to_disable))

    print(f"=== Gotovo! Ponovno isključeno {len(to_disable)} filmova. ===", flush=True)


if __name__ == "__main__":
    rollback_mass_restored_movies()
