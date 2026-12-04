import os
import sys
from concurrent.futures import ThreadPoolExecutor
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sync_common import (
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    get_tmdb_movie_details,
    is_allowed_mainstream_production,
    supabase_patch_row,
    verify_stream_url_playable,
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
    print("=== [PONIŠTAVANJE MASOVNOG VRAĆANJA] Čišćenje lažno vraćenih TV/nevažećih filmova ===", flush=True)
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
    }
    all_valid = []
    offset = 0
    page_size = 1000
    while True:
        h = dict(headers)
        h["Range"] = f"{offset}-{offset + page_size - 1}"
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,archive_id,tmdb_id,title,media_type,release_year,popularity_score,genres,stream_url,is_valid&media_type=eq.movie&is_valid=eq.true&order=id.asc",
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

    # 1) Prvo: svi zapisi s popularity_score <= 50.0 (opskurni / TV filmovi koje su raniji auditi isključili, a nemaju 18+ oznaku)
    # te višak verzija (> 3 po tmdb_id)
    by_tmdb = {}
    for row in all_valid:
        mid = int(row.get("tmdb_id") or 0)
        if mid > 0:
            by_tmdb.setdefault(mid, []).append(row)

    disabled_cnt = 0
    already_disabled = set()

    for mid, rows in by_tmdb.items():
        if len(rows) > 3:
            rows_sorted = sorted(rows, key=lambda x: float(x.get("popularity_score") or 0.0), reverse=True)
            for extra in rows_sorted[3:]:
                if extra["archive_id"] not in WHITELIST_RESTORED_IDS:
                    supabase_patch_row("catalog_items", extra["id"], {"is_valid": False})
                    already_disabled.add(extra["id"])
                    disabled_cnt += 1
                    print(f"  ✕ Uklonjen višak verzije (>3): {extra['title']} ({extra['archive_id']})", flush=True)

    suspect_rows = []
    for row in all_valid:
        if row["id"] in already_disabled:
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
            suspect_rows.append(row)

    print(f"  Pronađeno {len(suspect_rows)} niskopopularnih / TV filmova za provjeru (popularity <= 50)...", flush=True)

    def check_suspect(row):
        mid = int(row.get("tmdb_id") or 0)
        det = get_tmdb_movie_details(mid)
        if not det or not is_allowed_mainstream_production(det):
            return row, "izvan mainstream produkcije / premalo glasova"
        if int(det.get("vote_count") or 0) < 35:
            return row, f"TV/opskurni film (vote_count={det.get('vote_count')})"
        if not verify_stream_url_playable(row.get("stream_url") or ""):
            return row, "nedostupan stream"
        return None, ""

    with ThreadPoolExecutor(max_workers=8) as pool:
        for res_row, reason in pool.map(check_suspect, suspect_rows):
            if res_row:
                supabase_patch_row("catalog_items", res_row["id"], {"is_valid": False})
                disabled_cnt += 1
                print(f"  ✕ Ponovno isključen ({reason}): {res_row['title']} ({res_row['archive_id']})", flush=True)

    print(f"=== Gotovo! Ponovno isključeno {disabled_cnt} filmova. ===", flush=True)


if __name__ == "__main__":
    rollback_mass_restored_movies()
