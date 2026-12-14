import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import unquote

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mine_hidden_hd_movies import (
    ABSOLUTE_MIN_CLASSIC_YEAR,
    BLOCKED_LGBT_RE,
    DOCTOR_WHO_RE,
    JUNK_NOISE_RE,
    MAX_VERSIONS_PER_MOVIE,
    MIN_MOVIE_YEAR,
    NARRATIVE_GENRE_IDS,
    has_non_original_dub_audio,
    is_allowed_east_asian_movie,
    is_pre_1970_cinema_classic_or_blockbuster,
    search_tmdb_by_filename_title,
)
from sync_common import (
    is_archive_outage_active,
    verify_archive_org_available,
    PRO_WRESTLING_AND_PPV_RE,
    SB_HEADERS,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    clean_filename_to_title,
    compute_hollywood_popularity_score,
    compute_true_quality_score,
    contains_blocked_regional_or_arabic,
    contains_hentai_or_adult,
    determine_primary_genres,
    extract_year_from_text,
    fetch_existing_catalog_state,
    get_tmdb_movie_details,
    has_sequel_number_mismatch,
    is_allowed_mainstream_production,
    normalize_for_exact_title_compare,
    sanitize_tmdb_rating,
    supabase_patch_row,
    validate_movie_match,
    verify_stream_url_playable,
)
from sync_franchises import run_franchises_sync

mem_lock = threading.RLock()

BLOCKED_NOISE_BASE_IDENTS = {
    "mp4videocf1", "mp4videocf2", "mp4videocf3", "mp4videocf4", "mp4videocf5",
    "mp4videofromcloudfront1", "mp4videofromcloudfront2", "mp4videofromcloudfront3",
    "vhs_tape_archive",
}
RANDOM_HASH_STEM_RE = re.compile(r"^[0-9a-f]{6,}[-_][0-9a-z]{8,}(?:[-_][0-9a-z]+)*(?:\.ia)?$", re.I)

EX_YU_GENRES_LOW = {"ex-yu filmovi", "ex-yu crtići", "klasični crtići", "disney kratki crtići"}


def fetch_disabled_rows_with_streams():
    """Dohvaća isključivo neaktivne (is_valid=false) zapise koji imaju spremljen http stream_url (preskače >300k praznih negative-cache redaka)."""
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return []

    rows = []
    offset = 0
    page_size = 1000
    cols = "id,archive_id,tmdb_id,title,media_type,genres,release_year,popularity_score,stream_url,tmdb_runtime,archive_runtime"
    while True:
        headers = dict(SB_HEADERS)
        headers["Range"] = f"{offset}-{offset + page_size - 1}"
        url = (
            f"{SUPABASE_URL}/rest/v1/catalog_items"
            f"?select={cols}&is_valid=eq.false&media_type=eq.movie&stream_url=like.http*&order=id.asc"
        )
        try:
            r = requests.get(url, headers=headers, timeout=(6, 20))
            if r.status_code not in (200, 206):
                break
            batch = r.json() or []
            if not batch:
                break
            rows.extend(batch)
            if len(batch) < page_size:
                break
            offset += page_size
        except Exception as e:
            print(f"[Upozorenje kod dohvata] {e}", flush=True)
            break
    return rows


def rescue_disabled_items(dry_run=False, max_minutes=30):
    start_ts = time.monotonic()
    deadline_ts = start_ts + (max_minutes * 60)
    mode_lbl = "DRY-RUN (samo provjera bez upisa)" if dry_run else "AKTIVNO SPAŠAVANJE"
    print(f"=== [RESCUE DISABLED ITEMS v1.0 - {mode_lbl}] Provjera is_valid=false zapisa po novim pravilima ===", flush=True)
    if not verify_archive_org_available(max_rounds=3, pause_between_rounds=12.0):
        return

    _, _, seen_title_years, all_movie_rows = fetch_existing_catalog_state("movie")

    active_by_tmdb = {}
    active_stream_urls = set()
    for r in all_movie_rows:
        if not r.get("is_valid", True):
            continue
        s_url = str(r.get("stream_url") or "").strip()
        if s_url:
            active_stream_urls.add(s_url)
        mid = int(r.get("tmdb_id") or 0)
        if mid > 0:
            fn_guess = unquote(s_url.split("/")[-1]) if "/" in s_url else str(r.get("archive_id") or "")
            q_est = compute_true_quality_score(fn_guess)
            active_by_tmdb.setdefault(mid, []).append({
                "id": r.get("id"),
                "archive_id": r.get("archive_id"),
                "quality_score": q_est,
                "popularity_score": float(r.get("popularity_score") or 0.0),
            })

    for mid in active_by_tmdb:
        active_by_tmdb[mid].sort(key=lambda x: (x["quality_score"], x["popularity_score"]), reverse=True)

    disabled_candidates = fetch_disabled_rows_with_streams()
    print(
        f"  Aktivnih filmova u bazi: {len(active_by_tmdb)} | Neaktivnih zapisa sa stream_url-om za reviziju: {len(disabled_candidates)}",
        flush=True,
    )

    rescued_missing = [0]
    rescued_upgrades = [0]
    rescued_unmatched = [0]
    checked_count = [0]

    def evaluate_row(row):
        if time.monotonic() > deadline_ts:
            return

        with mem_lock:
            checked_count[0] += 1

        row_id = row.get("id")
        aid = str(row.get("archive_id") or "").strip()
        s_url = str(row.get("stream_url") or "").strip()
        old_title = str(row.get("title") or "").strip()
        mid = int(row.get("tmdb_id") or 0)
        arch_rt = int(row.get("archive_runtime") or 0)
        old_genres_low = {str(g).lower() for g in (row.get("genres") or [])}

        if not aid or not s_url.startswith("http"):
            return
        if aid.startswith(("checkpoint:", "series_seed:", "tv_queue:", "tv_queue_done:", "bundle_checked:")):
            return
        if aid.endswith(",mp4"):
            return

        base_ident = aid.split(",")[0].strip().lower()
        if base_ident in BLOCKED_NOISE_BASE_IDENTS:
            return

        fn_from_url = unquote(s_url.split("/")[-1]) if "/" in s_url else aid
        stem = os.path.splitext(os.path.basename(fn_from_url))[0]
        if RANDOM_HASH_STEM_RE.match(stem):
            return

        with mem_lock:
            if s_url in active_stream_urls:
                return

        if JUNK_NOISE_RE.search(f"{aid} {fn_from_url} {old_title}"):
            return
        if BLOCKED_LGBT_RE.search(f"{aid} {fn_from_url} {old_title}"):
            return
        if DOCTOR_WHO_RE.search(f"{aid} {fn_from_url} {old_title}"):
            return
        if PRO_WRESTLING_AND_PPV_RE.search(f"{aid} {fn_from_url} {old_title}"):
            return
        if contains_hentai_or_adult(old_title, "", aid) or contains_blocked_regional_or_arabic(old_title, "", aid):
            return

        # Ako film već ima >= 3 aktivne kopije, preskoči odmah prije TMDB poziva
        if mid > 0:
            with mem_lock:
                existing_vers = active_by_tmdb.get(mid, [])
                if len(existing_vers) >= MAX_VERSIONS_PER_MOVIE:
                    return

        # Ako je tmdb_id == 0 (stari neupareni zapis), pokušaj ponovno uparivanje po imenu datoteke/naslovu
        matched_from_zero = False
        if mid <= 0:
            c1, y1 = clean_filename_to_title(stem, fallback_to_stem=False)
            c2, y2 = clean_filename_to_title(old_title, fallback_to_stem=False)
            cands = [x for x in [c1, c2] if x and len(x.strip()) >= 4]
            parsed_y = y1 or y2 or int(row.get("release_year") or 0)
            if not cands:
                return
            hit = search_tmdb_by_filename_title(cands, parsed_y)
            if not hit:
                return
            mid = int(hit["id"])
            matched_from_zero = True
            with mem_lock:
                if len(active_by_tmdb.get(mid, [])) >= MAX_VERSIONS_PER_MOVIE:
                    return

        details = get_tmdb_movie_details(mid)
        if not isinstance(details, dict) or not details.get("poster_path"):
            return

        orig_title = details.get("orig_title") or ""
        hr_title = details.get("hr_title") or ""
        overview_hr = details.get("overview_hr") or ""
        orig_lang = str(details.get("original_language") or "").lower()

        full_blob = f"{aid} {fn_from_url} {orig_title} {hr_title} {overview_hr}"
        if (
            BLOCKED_LGBT_RE.search(full_blob)
            or PRO_WRESTLING_AND_PPV_RE.search(full_blob)
            or DOCTOR_WHO_RE.search(full_blob)
            or contains_hentai_or_adult(hr_title, overview_hr, aid)
            or contains_blocked_regional_or_arabic(hr_title, overview_hr, aid)
        ):
            return

        if not is_allowed_mainstream_production(details):
            return
        if not is_allowed_east_asian_movie(details, "movie"):
            return

        g_ids_set = set(details.get("genre_ids") or [])
        if 99 in g_ids_set and not (g_ids_set & (NARRATIVE_GENRE_IDS - {10770})):
            return

        rel_year = extract_year_from_text(details.get("release_date") or "") or int(row.get("release_year") or 0)
        if 0 < rel_year < MIN_MOVIE_YEAR:
            if rel_year < ABSOLUTE_MIN_CLASSIC_YEAR or not is_pre_1970_cinema_classic_or_blockbuster(details):
                return

        tmdb_rt = int(details.get("runtime") or 0)
        if tmdb_rt >= 65 and arch_rt > 0:
            if not (int(tmdb_rt * 0.72) <= arch_rt <= max(int(tmdb_rt * 1.35), min(245, int(tmdb_rt * 1.65)))):
                return
        elif 0 < arch_rt < 45 and not (old_genres_low & EX_YU_GENRES_LOW):
            return

        expected_titles = list({orig_title, hr_title, details.get("en_title", "")} - {""})
        if has_sequel_number_mismatch(expected_titles, fn_from_url, old_title):
            return

        clean_stem_id = stem or aid.split(",")[0]
        ok, _ = validate_movie_match(
            clean_stem_id,
            {"title": old_title or clean_stem_id},
            arch_rt,
            details,
            expected_titles,
            rel_year,
            require_credits=False,
            chosen_filename=fn_from_url,
            chosen_size_mb=0,
        )
        if not ok:
            return

        if has_non_original_dub_audio({}, aid, fn_from_url, old_title, orig_lang):
            return

        q_score = compute_true_quality_score(fn_from_url, 0, arch_rt)
        pop_score = compute_hollywood_popularity_score(details, rel_year, q_score)
        is_special_exyu = bool(old_genres_low & EX_YU_GENRES_LOW)

        # Odbaci TV/opskurne filmove s premalo glasova (osim Ex-Yu/klasičnih crtića)
        if pop_score <= 50.0 and not is_special_exyu:
            return

        norm_t = normalize_for_exact_title_compare(hr_title)
        ty_key = (norm_t, rel_year)

        with mem_lock:
            existing_vers = active_by_tmdb.get(mid, [])
            if len(existing_vers) >= MAX_VERSIONS_PER_MOVIE:
                return
            if not existing_vers and norm_t and ty_key in seen_title_years:
                return
            # Ako već postoji barem 1 verzija, vrati ovu samo ako donosi bolju ili jednaku kvalitetu
            if existing_vers and q_score < existing_vers[0]["quality_score"]:
                return

        if not verify_stream_url_playable(s_url):
            return

        genres = determine_primary_genres(
            details["genre_ids"],
            details["companies"],
            orig_title,
            hr_title,
            overview_hr,
            None,
            orig_lang=orig_lang,
            countries=details.get("countries"),
            rel_year=rel_year,
            vote_average=details.get("vote_average", 0.0),
            has_backdrop=bool(details.get("backdrop_path")),
        )[:3]

        with mem_lock:
            if s_url in active_stream_urls:
                return
            existing_vers = active_by_tmdb.setdefault(mid, [])
            if len(existing_vers) >= MAX_VERSIONS_PER_MOVIE:
                return
            is_new_movie = len(existing_vers) == 0
            active_stream_urls.add(s_url)
            existing_vers.append({
                "id": row_id,
                "archive_id": aid,
                "quality_score": q_score,
                "popularity_score": pop_score,
            })
            existing_vers.sort(key=lambda x: (x["quality_score"], x["popularity_score"]), reverse=True)
            if norm_t:
                seen_title_years.add(ty_key)

            if is_new_movie:
                rescued_missing[0] += 1
            else:
                rescued_upgrades[0] += 1
            if matched_from_zero:
                rescued_unmatched[0] += 1

        reason_tag = "NOVI FILM (bio tmdb=0)" if matched_from_zero else ("VRAĆEN NEDOSTAJUĆI FILM" if is_new_movie else "DODANA BOLJA VERZIJA")
        print(
            f"  + [{reason_tag}] {hr_title} ({rel_year}) [tmdb={mid} | pop={int(pop_score)} | Q={q_score}] <- {aid} -> {genres}",
            flush=True,
        )

        if not dry_run:
            supabase_patch_row(
                "catalog_items",
                row_id,
                {
                    "tmdb_id": mid,
                    "title": hr_title,
                    "genres": genres,
                    "release_year": rel_year,
                    "rating": sanitize_tmdb_rating(details),
                    "popularity_score": pop_score,
                    "description_hr": overview_hr,
                    "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
                    "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details.get("backdrop_path") else "",
                    "is_featured": details.get("vote_average", 0.0) >= 7.8 and 16 not in details.get("genre_ids", []),
                    "is_valid": True,
                    "tmdb_runtime": tmdb_rt,
                },
            )

    pool = ThreadPoolExecutor(max_workers=12)
    try:
        for i in range(0, len(disabled_candidates), 48):
            if time.monotonic() > deadline_ts - 20:
                break
            chunk = disabled_candidates[i:i + 48]
            futs = [pool.submit(evaluate_row, r) for r in chunk]
            try:
                for fut in as_completed(futs, timeout=45):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                for f in futs:
                    f.cancel()

            if (i // 48 + 1) % 10 == 0:
                print(
                    f"  ... Pregledano {checked_count[0]}/{len(disabled_candidates)} kandidata "
                    f"(vraćeno novih: {rescued_missing[0]}, boljih verzija: {rescued_upgrades[0]}, upareno iz tmdb=0: {rescued_unmatched[0]})...",
                    flush=True,
                )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    total_rescued = rescued_missing[0] + rescued_upgrades[0]
    print(
        f"=== [RESCUE DISABLED ITEMS v1.0] Gotovo! Pregledano: {checked_count[0]}/{len(disabled_candidates)} | "
        f"Vraćeno nedostajućih filmova: {rescued_missing[0]} | Dodano boljih verzija: {rescued_upgrades[0]} | "
        f"Od toga nanovo prepoznato (tmdb=0): {rescued_unmatched[0]}. ===",
        flush=True,
    )

    if not dry_run and rescued_missing[0] > 0:
        if os.environ.get("PIPELINE_MANAGED", "").strip() == "1":
            print("  ℹ [PIPELINE_MANAGED=1] Vraćeni filmovi će ući u franšize u koraku sync-franchises.", flush=True)
        else:
            print("  -> Pokrećem sinkronizaciju franšiza za vraćene filmove...", flush=True)
            run_franchises_sync()


if __name__ == "__main__":
    is_dry = "--dry-run" in sys.argv
    rescue_disabled_items(dry_run=is_dry)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
