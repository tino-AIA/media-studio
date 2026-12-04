import os
import sys
from concurrent.futures import ThreadPoolExecutor
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sync_common import (
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    compute_hollywood_popularity_score,
    get_tmdb_movie_details,
    is_allowed_mainstream_production,
    supabase_patch_row,
    verify_stream_url_playable,
)


def restore_good_movies_with_score_50():
    print("=== [POVRAT DOBRIH FILMOVA (popularity=50)] Provjera na TMDB-u i vraćanje pravih filmova ===", flush=True)
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
    }

    all_movies = []
    offset = 0
    page_size = 1000
    while True:
        h = dict(headers)
        h["Range"] = f"{offset}-{offset + page_size - 1}"
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,archive_id,tmdb_id,title,media_type,release_year,popularity_score,genres,stream_url,tmdb_runtime,archive_runtime,is_valid&media_type=eq.movie&order=id.asc",
            headers=h,
            timeout=(5, 20),
        )
        if r.status_code not in (200, 206):
            break
        batch = r.json() or []
        if not batch:
            break
        all_movies.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size

    active_counts = {}
    candidates = []
    for row in all_movies:
        mid = int(row.get("tmdb_id") or 0)
        if row.get("is_valid", True):
            if mid > 0:
                active_counts[mid] = active_counts.get(mid, 0) + 1
            continue
        pop = float(row.get("popularity_score") or 0.0)
        s_url = str(row.get("stream_url") or "")
        aid = str(row.get("archive_id") or "")
        if mid > 0 and pop == 50.0 and s_url.startswith("http") and not aid.startswith(("youtube-", "yt-", "bundle_checked:", "tv_queue:")):
            candidates.append(row)

    print(f"  Pronađeno {len(candidates)} neaktivnih filmova s popularity_score=50.0 za TMDB provjeru...", flush=True)

    filtered_candidates = []
    planned_adds = {}
    for row in candidates:
        mid = int(row.get("tmdb_id") or 0)
        cur = active_counts.get(mid, 0) + planned_adds.get(mid, 0)
        if cur >= 3:
            continue
        planned_adds[mid] = planned_adds.get(mid, 0) + 1
        filtered_candidates.append(row)

    print(f"  Nakon provjere limita od 3 verzije po filmu, provjeravam {len(filtered_candidates)} kandidata...", flush=True)

    restored_cnt = [0]

    def inspect_and_restore(row):
        mid = int(row.get("tmdb_id") or 0)
        rel_year = int(row.get("release_year") or 0)
        tmdb_rt = int(row.get("tmdb_runtime") or 0)
        arch_rt = int(row.get("archive_runtime") or 0)

        if tmdb_rt >= 65 and arch_rt > 0:
            if arch_rt < int(tmdb_rt * 0.72) or arch_rt > max(int(tmdb_rt * 1.35), min(245, int(tmdb_rt * 1.65))):
                return

        det = get_tmdb_movie_details(mid)
        if not det or not det.get("poster_path"):
            return
        if not is_allowed_mainstream_production(det):
            return

        vote_cnt = int(det.get("vote_count") or 0)
        vote_avg = float(det.get("vote_average") or 0.0)
        if vote_cnt < 60 or vote_avg < 5.5:
            return

        if not verify_stream_url_playable(row.get("stream_url") or ""):
            return

        new_pop = max(250.0, compute_hollywood_popularity_score(det, rel_year, 70))
        supabase_patch_row(
            "catalog_items",
            row["id"],
            {
                "is_valid": True,
                "popularity_score": new_pop,
            },
        )
        restored_cnt[0] += 1
        print(f"  ♻ Vraćen pravi film (TMDB {vote_avg}/10, {vote_cnt} glasova): {row['title']} ({row['archive_id']})", flush=True)

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(inspect_and_restore, filtered_candidates))

    print(f"=== Gotovo! Sigurno vraćeno {restored_cnt[0]} pravih filmova. ===", flush=True)


if __name__ == "__main__":
    restore_good_movies_with_score_50()
