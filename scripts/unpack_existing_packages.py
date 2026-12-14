import json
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
    EPISODE_MARKER_RE,
    JUNK_NOISE_RE,
    MAX_HD_FILE_SIZE_MB,
    MAX_MOVIE_YEAR,
    MAX_VERSIONS_PER_MOVIE,
    MIN_HD_FILE_SIZE_MB,
    MIN_MOVIE_YEAR,
    NARRATIVE_GENRE_IDS,
    PART2_ONLY_RE,
    classify_concert_route,
    choose_streamable_video_file,
    extract_candidates_for_file,
    has_non_original_dub_audio,
    is_allowed_east_asian_movie,
    is_pre_1970_cinema_classic_or_blockbuster,
    lookup_tmdb_by_imdb_id,
    search_tmdb_by_filename_title,
)
from sync_common import (
    is_archive_outage_active,
    verify_archive_org_available,
    PRO_WRESTLING_AND_PPV_RE,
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
    get_archive_item_details,
    get_tmdb_movie_details,
    has_multiple_tmdb_versions,
    has_sequel_number_mismatch,
    is_allowed_mainstream_production,
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    probe_video_container_title,
    sanitize_tmdb_rating,
    supabase_deactivate_archive_id,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)

MAX_UNPACK_SECONDS = 50 * 60
MAX_ITEMS_TO_SCAN = 2500
CHECKPOINT_ARCHIVE_ID = "checkpoint:package_unpacker_v3"

DOUBLE_FEATURE_MASHUP_RE = re.compile(
    r"(?i)(?:\b[a-z0-9][a-z0-9'\s:.-]{2,45}\s+(?:and|&|\+)\s+[a-z0-9][a-z0-9'\s:.-]{2,45}\s+full[\s._-]*(?:movie|film)\b)"
)

NOISY_PACKAGE_IDENT_RE = re.compile(
    r"(?i)(?:^(?:rumble_-_|odysee_-_|bitchute_-_|oakleytapes_|media-way2allah|cs50-|youtube|yt_|twitch|expedition[_-]|dn20\d{2}-|screen-recording|xrecorder|saveclips|captura-de-pantalla)|"
    r"(?:youtubechannelarchive|twitch-archive|cozy\.tv-archive|asmr|livestream|playoffs|stand-up-comedy))"
)

# Uski regex koji hvata ISKLJUČIVO prave zbirne pakete / trilogije / filmografije (bez generičkih riječi 'movies'/'collection' koje ima 140k odbijenih stavki)
TRUE_MEGA_PACKAGE_RE = re.compile(
    r"(?i)(?:,tmdb-|\[MULTI-PKG|trilog\w*|tetralog\w*|pentalog\w*|quadrilog\w*|antholog\w*|"
    r"filmograph\w*|movie[\s._-]*pack|film[\s._-]*collection|box[\s._-]*set|boxset|"
    r"zipped[\s._-]*movies|movies[\s._-]*zipped|complete[\s._-]*(?:saga|trilogy|series\s+of\s+films))"
)

mem_lock = threading.RLock()


def load_unpacker_checkpoint():
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return set()
    try:
        headers = {
            "apikey": SUPABASE_SERVICE_KEY,
            "Content-Type": "application/json",
        }
        if not SUPABASE_SERVICE_KEY.startswith("sb_"):
            headers["Authorization"] = f"Bearer {SUPABASE_SERVICE_KEY}"
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            headers=headers,
            params={
                "select": "description_hr",
                "archive_id": f"eq.{CHECKPOINT_ARCHIVE_ID}",
                "limit": 1,
            },
            timeout=(5, 15),
        )
        rows = r.json() if r.status_code == 200 else []
        if rows and rows[0].get("description_hr"):
            data = json.loads(rows[0]["description_hr"])
            if isinstance(data, dict):
                return set(data.get("scanned_idents") or [])
    except Exception:
        pass
    return set()


def save_unpacker_checkpoint(scanned_idents):
    recent_list = list(scanned_idents)[-45000:]
    supabase_upsert(
        "catalog_items",
        [{
            "archive_id": CHECKPOINT_ARCHIVE_ID,
            "tmdb_id": 0,
            "title": "Package Unpacker Checkpoint v3",
            "media_type": "movie",
            "genres": [],
            "release_year": 0,
            "rating": 0.0,
            "popularity_score": -9999.0,
            "description_hr": json.dumps({"scanned_idents": recent_list}),
            "poster_url": "",
            "backdrop_url": "",
            "stream_url": "",
            "is_featured": False,
            "is_valid": False,
        }],
        "archive_id",
    )


def group_all_package_movies(videos, max_groups=120):
    """Grupira do 120 različitih filmova unutar jednog Archive.org paketa (umjesto limita od 25 u mine_hidden_hd_movies)."""
    valid_sized = [
        v for v in videos
        if MIN_HD_FILE_SIZE_MB <= float(v.get("size_mb") or 0) <= MAX_HD_FILE_SIZE_MB
        and not JUNK_NOISE_RE.search(v.get("filename") or "")
        and not DOUBLE_FEATURE_MASHUP_RE.search(v.get("filename") or "")
        and not PART2_ONLY_RE.search(v.get("filename") or "")
    ]
    groups = {}
    for v in valid_sized:
        fn = unquote(str(v.get("filename") or ""))
        base = os.path.basename(fn)
        stem = os.path.splitext(base)[0]
        cleaned, y = clean_filename_to_title(stem, fallback_to_stem=True)
        norm = normalize_for_exact_title_compare(cleaned) or stem.lower()
        key = (norm, y)
        groups.setdefault(key, []).append(v)

    selected = []
    for _, grp in list(groups.items())[:max_groups]:
        best = choose_streamable_video_file(grp)
        if best:
            selected.append((best, grp))
    return selected


def unpack_existing_packages():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_UNPACK_SECONDS
    print("=== [PACKAGE UNPACKER v3] Ciljano raspakiravanje mega-paketa (movies-zipped, trilogije, filmografije) ===", flush=True)
    if not verify_archive_org_available(max_rounds=3, pause_between_rounds=12.0):
        return

    existing_archive_ids, seen_tmdb_ids, seen_title_years, all_movie_rows = fetch_existing_catalog_state("movie")
    c_arch_ids, c_tmdb_ids, c_title_years, _ = fetch_existing_catalog_state("concert")
    existing_archive_ids.update(c_arch_ids)
    seen_concert_tmdb_ids = set(c_tmdb_ids)
    seen_concert_title_years = set(c_title_years)

    scanned_checkpoint = load_unpacker_checkpoint()

    tmdb_versions = {}
    existing_stream_urls = set()
    base_items_map = {}

    for r in all_movie_rows:
        s_url = str(r.get("stream_url") or "")
        is_row_valid = bool(r.get("is_valid", True))
        if s_url and is_row_valid:
            existing_stream_urls.add(s_url)

        arch_id = str(r.get("archive_id") or "").strip()
        if not arch_id or arch_id.startswith(("http", "checkpoint:", "series_seed:")):
            continue

        raw_row_title = str(r.get("title") or "")
        is_true_pkg = bool(TRUE_MEGA_PACKAGE_RE.search(f"{arch_id} {raw_row_title}"))
        if not is_row_valid and not is_true_pkg:
            continue

        mid = int(r.get("tmdb_id") or 0)
        if mid > 0:
            fn_guess = unquote(s_url.split("/")[-1]) if "/" in s_url else arch_id
            q_est = compute_true_quality_score(fn_guess)
            pop_val = float(r.get("popularity_score") or 0.0)
            tmdb_versions.setdefault(mid, []).append({
                "archive_id": arch_id,
                "quality_score": q_est,
                "pop_score": pop_val,
            })

        base_ident = arch_id.split(",")[0].strip()
        if not base_ident or NOISY_PACKAGE_IDENT_RE.search(base_ident):
            continue

        is_rejected_mega_pkg = (not is_row_valid) and is_true_pkg
        entry = base_items_map.get(base_ident)
        if entry is None:
            base_items_map[base_ident] = {
                "base_ident": base_ident,
                "is_rejected_mega_pkg": is_rejected_mega_pkg,
                "is_true_pkg": is_true_pkg,
                "sample_title": raw_row_title or base_ident,
                "pop_score": float(r.get("popularity_score") or 0.0),
            }
        else:
            if is_rejected_mega_pkg:
                entry["is_rejected_mega_pkg"] = True
            if is_true_pkg:
                entry["is_true_pkg"] = True
            entry["pop_score"] = max(entry["pop_score"], float(r.get("popularity_score") or 0.0))

    for mid in tmdb_versions:
        tmdb_versions[mid].sort(key=lambda x: (x["quality_score"], x["pop_score"]), reverse=True)

    unscanned_entries = [x for x in base_items_map.values() if x["base_ident"] not in scanned_checkpoint]
    if not unscanned_entries:
        scanned_checkpoint.clear()
        unscanned_entries = list(base_items_map.values())

    candidates = sorted(
        unscanned_entries,
        key=lambda x: (x["is_rejected_mega_pkg"], x["is_true_pkg"], x["pop_score"]),
        reverse=True,
    )[:MAX_ITEMS_TO_SCAN]

    rej_pkg_cnt = sum(1 for c in candidates if c["is_rejected_mega_pkg"])
    true_pkg_cnt = sum(1 for c in candidates if c["is_true_pkg"])
    print(
        f"  Ukupno itema za analizu: {len(base_items_map)} | Već skenirano (checkpoint): {len(scanned_checkpoint)} | "
        f"Odabrano sada: {len(candidates)} (neotpakirani mega-paketi: {rej_pkg_cnt}, aktivni paketi/trilogije: {true_pkg_cnt}).",
        flush=True,
    )

    added_movies = [0]
    upgraded_movies = [0]
    added_concerts = [0]
    multi_items_found = [0]
    diag_logged = [0]

    def log_diag(msg):
        with mem_lock:
            if diag_logged[0] < 25:
                diag_logged[0] += 1
                print(f"    [DIAG] {msg}", flush=True)

    def process_unpacked_video(base_ident, arch_md, sample_title, best, sibling_videos, is_mega_pkg=False):
        if time.monotonic() > deadline_ts:
            return False
        if not best or float(best.get("size_mb") or 0) > MAX_HD_FILE_SIZE_MB:
            return False
        if best["stream_url"] in existing_stream_urls:
            return False
        if JUNK_NOISE_RE.search(best["filename"]) or DOUBLE_FEATURE_MASHUP_RE.search(best["filename"]):
            return False
        if BLOCKED_LGBT_RE.search(f"{base_ident} {best['filename']} {sample_title}"):
            return False

        # Ispravan redoslijed raspakiravanja iz extract_candidates_for_file: (imdb_id, title_candidates, parsed_y)
        imdb_id, title_candidates, parsed_y = extract_candidates_for_file(
            base_ident, {}, best, arch_md, allow_item_fallback=False
        )
        used_container_probe = False
        if not imdb_id and not title_candidates:
            c_title, c_year = probe_video_container_title(best.get("stream_url") or "")
            if c_title:
                if re.match(r"^tt\d{7,8}$", c_title, re.I):
                    imdb_id = c_title.lower()
                else:
                    title_candidates = [c_title]
                if not parsed_y and c_year:
                    parsed_y = c_year
                used_container_probe = True
        if not imdb_id and not title_candidates:
            if is_mega_pkg:
                log_diag(f"Nema kandidata naslova za '{best['filename']}' u '{base_ident}'")
            return False

        chosen_hit = lookup_tmdb_by_imdb_id(imdb_id) if imdb_id else None
        match_via = f"IMDb:{imdb_id}" if chosen_hit else ("CONTAINER-HDR/TMDB" if used_container_probe else "UNPACK/TMDB")
        if chosen_hit is None and title_candidates:
            chosen_hit = search_tmdb_by_filename_title(title_candidates, parsed_y)
        if chosen_hit is None:
            if is_mega_pkg:
                log_diag(f"TMDB nije našao pogodak za {title_candidates} (y={parsed_y}) iz '{best['filename']}'")
            return False

        mid = int(chosen_hit["id"])
        save_archive_id = f"{base_ident},tmdb-{mid}"

        with mem_lock:
            if save_archive_id in existing_archive_ids or best["stream_url"] in existing_stream_urls:
                return False

        is_mp4_only = best["filename"].lower().endswith((".mp4", ".m4v"))
        arch_rt = int(best.get("duration_mins") or 0)
        q_score = best.get("quality_score") or compute_true_quality_score(
            best["filename"],
            best.get("size_mb", 0),
            arch_rt,
            best.get("width", 0),
            best.get("height", 0),
            best.get("is_derivative", False),
        )

        with mem_lock:
            existing_vers = tmdb_versions.get(mid, [])
            if len(existing_vers) >= MAX_VERSIONS_PER_MOVIE and q_score <= existing_vers[-1]["quality_score"]:
                return False

        details = get_tmdb_movie_details(mid)
        if not details or not details.get("poster_path"):
            return False

        full_check_blob = " ".join(
            str(x) for x in [
                base_ident,
                best.get("filename") or "",
                details.get("orig_title") or "",
                details.get("hr_title") or "",
                details.get("overview_hr") or "",
            ] if x
        )
        if BLOCKED_LGBT_RE.search(full_check_blob) or PRO_WRESTLING_AND_PPV_RE.search(full_check_blob) or DOCTOR_WHO_RE.search(full_check_blob):
            return False

        concert_mtype, concert_genres = classify_concert_route(details, arch_md, base_ident, best["filename"], sample_title)
        target_media_type = concert_mtype or "movie"

        if target_media_type == "movie" and not is_allowed_mainstream_production(details):
            if is_mega_pkg:
                log_diag(f"Odbijen ne-mainstream/opskurni '{details['hr_title']}' (lang={details.get('original_language')}, votes={details.get('vote_count')})")
            return False

        if not is_allowed_east_asian_movie(details, target_media_type):
            return False

        g_ids_set = set(details.get("genre_ids") or [])
        if target_media_type == "movie" and 99 in g_ids_set and not (g_ids_set & (NARRATIVE_GENRE_IDS - {10770})):
            return False

        with mem_lock:
            if target_media_type == "concert":
                if mid in seen_concert_tmdb_ids:
                    return False
            else:
                existing_vers = tmdb_versions.get(mid, [])
                if len(existing_vers) >= MAX_VERSIONS_PER_MOVIE and q_score <= existing_vers[-1]["quality_score"]:
                    return False

        rel_year = extract_year_from_text(details.get("release_date") or "") or parsed_y
        if target_media_type == "movie" and 0 < rel_year < MIN_MOVIE_YEAR:
            if rel_year < ABSOLUTE_MIN_CLASSIC_YEAR or not is_pre_1970_cinema_classic_or_blockbuster(details):
                return False

        tmdb_rt = int(details.get("runtime") or 0)
        if tmdb_rt >= 65 and arch_rt > 0:
            if not (int(tmdb_rt * 0.72) <= arch_rt <= int(tmdb_rt * 1.30)):
                if is_mega_pkg:
                    log_diag(f"Runtime mismatch '{details['hr_title']}': arch={arch_rt}m vs tmdb={tmdb_rt}m")
                return False
        elif 0 < arch_rt < 45:
            return False

        expected_titles = list({details["orig_title"], details["hr_title"], details.get("en_title", "")} | set(title_candidates) - {""})
        effective_fn = title_candidates[0] if (used_container_probe and title_candidates) else best["filename"]
        if not imdb_id:
            if has_sequel_number_mismatch(expected_titles, effective_fn, ""):
                return False
            # Kod paketa (npr. movies-zipped) za validaciju koristimo čisti naziv datoteke kao archive_id i title, da ime paketa ne ruši provjeru!
            clean_stem_id = os.path.splitext(os.path.basename(effective_fn))[0]
            ok, reason = validate_movie_match(
                clean_stem_id,
                {"title": clean_stem_id},
                arch_rt,
                details,
                expected_titles,
                rel_year,
                require_credits=False,
                chosen_filename=effective_fn,
                chosen_size_mb=best["size_mb"],
            )
            if not ok:
                if is_mega_pkg:
                    log_diag(f"validate_movie_match odbio '{clean_stem_id}' -> '{details['hr_title']}': {reason}")
                return False

        if target_media_type == "movie":
            if has_non_original_dub_audio(
                {},
                base_ident,
                best["filename"],
                "",
                details.get("original_language", ""),
            ):
                return False

        if not verify_stream_url_playable(best["stream_url"]):
            return False

        pop_score = compute_hollywood_popularity_score(details, rel_year, q_score)
        norm_t = normalize_for_exact_title_compare(details["hr_title"])
        ty_key = (norm_t, rel_year)
        replaced_arch_id = None

        with mem_lock:
            if save_archive_id in existing_archive_ids or best["stream_url"] in existing_stream_urls:
                return False
            if target_media_type == "concert":
                if mid in seen_concert_tmdb_ids or (norm_t and ty_key in seen_concert_title_years):
                    return False
                existing_archive_ids.add(save_archive_id)
                existing_stream_urls.add(best["stream_url"])
                seen_concert_tmdb_ids.add(mid)
                if norm_t:
                    seen_concert_title_years.add(ty_key)
            else:
                existing_vers = tmdb_versions.setdefault(mid, [])
                if not existing_vers and norm_t and ty_key in seen_title_years:
                    return False
                if len(existing_vers) >= MAX_VERSIONS_PER_MOVIE:
                    weakest = existing_vers[-1]
                    if q_score <= weakest["quality_score"]:
                        return False
                    replaced_arch_id = weakest["archive_id"]
                    existing_vers.pop()

                existing_archive_ids.add(save_archive_id)
                existing_stream_urls.add(best["stream_url"])
                seen_tmdb_ids.add(mid)
                existing_vers.append({
                    "archive_id": save_archive_id,
                    "quality_score": q_score,
                    "pop_score": pop_score,
                })
                existing_vers.sort(key=lambda x: (x["quality_score"], x["pop_score"]), reverse=True)
                if norm_t:
                    seen_title_years.add(ty_key)

        if replaced_arch_id:
            supabase_deactivate_archive_id(replaced_arch_id)

        genres = concert_genres if target_media_type == "concert" else determine_primary_genres(
            details["genre_ids"],
            details["companies"],
            details["orig_title"],
            details["hr_title"],
            details["overview_hr"],
            None,
            orig_lang=details.get("original_language", ""),
            countries=details.get("countries"),
            rel_year=rel_year,
            vote_average=details.get("vote_average", 0.0),
            has_backdrop=bool(details.get("backdrop_path")),
        )[:3]

        rows = [{
            "archive_id": save_archive_id,
            "tmdb_id": mid,
            "title": details["hr_title"],
            "media_type": target_media_type,
            "genres": genres,
            "release_year": rel_year,
            "rating": sanitize_tmdb_rating(details),
            "popularity_score": pop_score,
            "description_hr": details["overview_hr"],
            "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
            "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
            "stream_url": best["stream_url"],
            "is_featured": target_media_type == "movie" and details["vote_average"] >= 7.8 and 16 not in details["genre_ids"],
            "is_valid": True,
            "tmdb_runtime": tmdb_rt,
            "archive_runtime": arch_rt,
        }]

        if not is_mp4_only:
            with mem_lock:
                can_add_fb = target_media_type == "concert" or len(tmdb_versions.get(mid, [])) < MAX_VERSIONS_PER_MOVIE
            if can_add_fb:
                mp4_alt = pick_best_mp4_alternative(sibling_videos, exclude_url=best["stream_url"])
                if mp4_alt and mp4_alt.get("stream_url") and f"{save_archive_id},mp4" not in existing_archive_ids:
                    alt_q = mp4_alt.get("quality_score") or max(10, q_score - 5)
                    alt_pop = compute_hollywood_popularity_score(details, rel_year, alt_q)
                    with mem_lock:
                        existing_archive_ids.add(f"{save_archive_id},mp4")
                        existing_stream_urls.add(mp4_alt["stream_url"])
                        if target_media_type == "movie":
                            tmdb_versions[mid].append({
                                "archive_id": f"{save_archive_id},mp4",
                                "quality_score": alt_q,
                                "pop_score": alt_pop,
                            })
                            tmdb_versions[mid].sort(key=lambda x: (x["quality_score"], x["pop_score"]), reverse=True)
                    rows.append({
                        "archive_id": f"{save_archive_id},mp4",
                        "tmdb_id": mid,
                        "title": details["hr_title"],
                        "media_type": target_media_type,
                        "genres": genres,
                        "release_year": rel_year,
                        "rating": sanitize_tmdb_rating(details),
                        "popularity_score": alt_pop,
                        "description_hr": details["overview_hr"],
                        "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
                        "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
                        "stream_url": mp4_alt["stream_url"],
                        "is_featured": False,
                        "is_valid": True,
                        "tmdb_runtime": tmdb_rt,
                        "archive_runtime": mp4_alt.get("duration_mins") or arch_rt,
                    })

        supabase_upsert("catalog_items", rows, "archive_id")
        res_lbl = f"{best['height']}p" if best.get("height") else "SD/HD"
        with mem_lock:
            if replaced_arch_id:
                upgraded_movies[0] += 1
            elif target_media_type == "concert":
                added_concerts[0] += 1
            else:
                added_movies[0] += 1
        tag = "ZAMJENA" if replaced_arch_id else ("KONCERT" if target_media_type == "concert" else "UNPACK")
        print(
            f"  + [{tag} {int(best['size_mb'])}MB | {res_lbl} | Q:{q_score} | {match_via}] "
            f"{details['hr_title']} ({rel_year}) iz paketa '{base_ident}' [{os.path.basename(best['filename'])}]",
            flush=True,
        )
        return True

    def inspect_existing_item(entry):
        if time.monotonic() > deadline_ts:
            return
        base_ident = entry["base_ident"]
        sample_title = entry["sample_title"]
        is_mega_pkg = bool(entry.get("is_rejected_mega_pkg"))

        videos, arch_md = get_archive_item_details(base_ident, min_size_mb=MIN_HD_FILE_SIZE_MB, allow_mkv=True)
        with mem_lock:
            scanned_checkpoint.add(base_ident)
        if not videos or len(videos) < 2:
            return

        ep_hits = sum(1 for v in videos if EPISODE_MARKER_RE.search(v.get("filename") or ""))
        feature_len_hits = sum(1 for v in videos if 68 <= int(v.get("duration_mins") or 0) <= 210)
        looks_like_movie_pack = bool(TRUE_MEGA_PACKAGE_RE.search(f"{base_ident} {sample_title}")) and feature_len_hits >= 2
        if ep_hits >= 3 and not looks_like_movie_pack:
            return

        grouped_movies = group_all_package_movies(videos, max_groups=120)
        if len(grouped_movies) < 2:
            return

        with mem_lock:
            multi_items_found[0] += 1
        if is_mega_pkg:
            print(f"  * [MEGA-PAKET DETEKTIRAN] '{base_ident}' ({len(grouped_movies)} različitih filmova unutra)", flush=True)

        for best_vid, sibling_grp in grouped_movies:
            if time.monotonic() > deadline_ts:
                break
            process_unpacked_video(base_ident, arch_md, sample_title, best_vid, sibling_grp, is_mega_pkg=is_mega_pkg)

    pool = ThreadPoolExecutor(max_workers=16)
    try:
        for start_i in range(0, len(candidates), 32):
            if time.monotonic() > deadline_ts - 30:
                break
            chunk = candidates[start_i:start_i + 32]
            futs = [pool.submit(inspect_existing_item, c) for c in chunk]
            try:
                for fut in as_completed(futs, timeout=min(45, max(2.0, deadline_ts - time.monotonic()))):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                for f in futs:
                    f.cancel()

            if (start_i // 32 + 1) % 5 == 0:
                save_unpacker_checkpoint(scanned_checkpoint)
                print(
                    f"  ... Provjereno {min(start_i + 32, len(candidates))}/{len(candidates)} itema "
                    f"(paketa s više filmova: {multi_items_found[0]}, novih filmova: {added_movies[0]}, "
                    f"nadograđeno: {upgraded_movies[0]}, koncerata: {added_concerts[0]})...",
                    flush=True,
                )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    save_unpacker_checkpoint(scanned_checkpoint)
    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [PACKAGE UNPACKER v3] Završeno za {elapsed:.1f} min! "
        f"Pronađeno multi-movie paketa: {multi_items_found[0]} | "
        f"Izvučeno novih filmova: {added_movies[0]}, nadograđeno verzija: {upgraded_movies[0]}, "
        f"koncerata: {added_concerts[0]} | Ukupno filmova u bazi: {len(seen_tmdb_ids)}. ===",
        flush=True,
    )


if __name__ == "__main__":
    unpack_existing_packages()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
