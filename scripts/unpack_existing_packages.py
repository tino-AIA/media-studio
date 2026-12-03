import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mine_hidden_hd_movies import (
    BLOCKED_LGBT_RE,
    EPISODE_MARKER_RE,
    JUNK_NOISE_RE,
    MAX_HD_FILE_SIZE_MB,
    MAX_VERSIONS_PER_MOVIE,
    MIN_HD_FILE_SIZE_MB,
    MIN_MOVIE_YEAR,
    NARRATIVE_GENRE_IDS,
    classify_concert_route,
    extract_candidates_for_file,
    group_multi_movie_files,
    has_non_original_dub_audio,
    is_allowed_east_asian_movie,
    lookup_tmdb_by_imdb_id,
    search_tmdb_by_filename_title,
)
from sync_common import (
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    compute_true_quality_score,
    determine_primary_genres,
    extract_year_from_text,
    fetch_existing_catalog_state,
    get_archive_item_details,
    probe_video_container_title,
    get_tmdb_movie_details,
    has_multiple_tmdb_versions,
    has_sequel_number_mismatch,
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    supabase_deactivate_archive_id,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)

MAX_UNPACK_SECONDS = 50 * 60
MAX_ITEMS_TO_SCAN = 2500

PACKAGE_HINT_RE = re.compile(
    r"(?i)(?:,tmdb-|trilog|tetralog|pentalog|quadrilog|antholog|collection|complete|saga|pack|boxset|1[\s._-]*[2-9]|part[\s._-]*1)"
)

mem_lock = threading.RLock()


def unpack_existing_packages():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_UNPACK_SECONDS
    print("=== [PACKAGE UNPACKER] Traženje skrivenih nastavaka unutar postojećih Archive.org itema ===", flush=True)

    existing_archive_ids, seen_tmdb_ids, seen_title_years, all_movie_rows = fetch_existing_catalog_state("movie")
    c_arch_ids, c_tmdb_ids, c_title_years, _ = fetch_existing_catalog_state("concert")
    existing_archive_ids.update(c_arch_ids)
    seen_concert_tmdb_ids = set(c_tmdb_ids)
    seen_concert_title_years = set(c_title_years)

    tmdb_versions = {}
    existing_stream_urls = set()
    base_items_map = {}

    for r in all_movie_rows:
        s_url = str(r.get("stream_url") or "")
        is_row_valid = bool(r.get("is_valid", True))
        if s_url and is_row_valid:
            existing_stream_urls.add(s_url)

        arch_id = str(r.get("archive_id") or "").strip()
        if not arch_id or arch_id.startswith(("http", "checkpoint:")):
            continue

        raw_row_title = str(r.get("title") or "")
        is_multi_tag = "[MULTI-PKG" in raw_row_title or bool(PACKAGE_HINT_RE.search(f"{arch_id} {raw_row_title}"))
        if not is_row_valid and not is_multi_tag:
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
        if not base_ident:
            continue

        is_hint = bool(PACKAGE_HINT_RE.search(f"{arch_id} {s_url}"))
        entry = base_items_map.get(base_ident)
        if entry is None:
            base_items_map[base_ident] = {
                "base_ident": base_ident,
                "is_hint": is_hint,
                "sample_title": str(r.get("title") or base_ident),
                "pop_score": float(r.get("popularity_score") or 0.0),
            }
        else:
            if is_hint:
                entry["is_hint"] = True
            entry["pop_score"] = max(entry["pop_score"], float(r.get("popularity_score") or 0.0))

    for mid in tmdb_versions:
        tmdb_versions[mid].sort(key=lambda x: (x["quality_score"], x["pop_score"]), reverse=True)

    candidates = sorted(
        base_items_map.values(),
        key=lambda x: (x["is_hint"], x["pop_score"]),
        reverse=True,
    )[:MAX_ITEMS_TO_SCAN]

    hint_cnt = sum(1 for c in candidates if c["is_hint"])
    print(
        f"  Ukupno jedinstvenih Archive.org itema u bazi: {len(base_items_map)} | "
        f"Odabrano za provjeru: {len(candidates)} (prioritetni paketi: {hint_cnt}).",
        flush=True,
    )

    added_movies = [0]
    upgraded_movies = [0]
    added_concerts = [0]
    multi_items_found = [0]

    def process_unpacked_video(base_ident, arch_md, sample_title, best, sibling_videos):
        if time.monotonic() > deadline_ts:
            return False
        if not best or float(best.get("size_mb") or 0) > MAX_HD_FILE_SIZE_MB:
            return False
        if best["stream_url"] in existing_stream_urls:
            return False
        if JUNK_NOISE_RE.search(best["filename"]):
            return False
        if BLOCKED_LGBT_RE.search(f"{base_ident} {best['filename']} {sample_title}"):
            return False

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
            return False

        chosen_hit = lookup_tmdb_by_imdb_id(imdb_id) if imdb_id else None
        match_via = f"IMDb:{imdb_id}" if chosen_hit else ("CONTAINER-HDR/TMDB" if used_container_probe else "UNPACK/TMDB")
        if chosen_hit is None and title_candidates:
            chosen_hit = search_tmdb_by_filename_title(title_candidates, parsed_y)
        if chosen_hit is None:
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
        if BLOCKED_LGBT_RE.search(full_check_blob):
            return False

        concert_mtype, concert_genres = classify_concert_route(details, arch_md, base_ident, best["filename"], sample_title)
        target_media_type = concert_mtype or "movie"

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
        if 0 < rel_year < MIN_MOVIE_YEAR:
            return False

        tmdb_rt = int(details.get("runtime") or 0)
        if tmdb_rt >= 65 and arch_rt > 0:
            if not (int(tmdb_rt * 0.72) <= arch_rt <= int(tmdb_rt * 1.30)):
                return False
        elif 0 < arch_rt < 45:
            return False

        expected_titles = list({details["orig_title"], details["hr_title"], details.get("en_title", "")} | set(title_candidates))
        effective_fn = title_candidates[0] if (used_container_probe and title_candidates) else best["filename"]
        if not imdb_id:
            if has_sequel_number_mismatch(expected_titles, effective_fn, ""):
                return False
            ok, _ = validate_movie_match(
                base_ident,
                {},
                arch_rt,
                details,
                expected_titles,
                rel_year,
                require_credits=has_multiple_tmdb_versions(details["orig_title"]),
                chosen_filename=effective_fn,
                chosen_size_mb=best["size_mb"],
            )
            if not ok:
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

        pop_score = max(float(details["popularity"]) * 100.0, 2500.0) + (rel_year * 2) + (q_score * 10.0)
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
        )[:3]

        rows = [{
            "archive_id": save_archive_id,
            "tmdb_id": mid,
            "title": details["hr_title"],
            "media_type": target_media_type,
            "genres": genres,
            "release_year": rel_year,
            "rating": round(details["vote_average"], 1),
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
                    alt_pop = max(float(details["popularity"]) * 100.0, 2500.0) + (rel_year * 2) + (alt_q * 10.0)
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
                        "rating": round(details["vote_average"], 1),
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

        videos, arch_md = get_archive_item_details(base_ident, min_size_mb=MIN_HD_FILE_SIZE_MB, allow_mkv=True)
        if not videos or len(videos) < 2:
            return

        ep_hits = sum(1 for v in videos if EPISODE_MARKER_RE.search(v.get("filename") or ""))
        if ep_hits >= 2:
            return

        grouped_movies = group_multi_movie_files(videos)
        if len(grouped_movies) < 2:
            return

        with mem_lock:
            multi_items_found[0] += 1

        for best_vid, sibling_grp in grouped_movies:
            if time.monotonic() > deadline_ts:
                break
            process_unpacked_video(base_ident, arch_md, sample_title, best_vid, sibling_grp)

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
                print(
                    f"  ... Provjereno {min(start_i + 32, len(candidates))}/{len(candidates)} itema "
                    f"(paketa s više filmova: {multi_items_found[0]}, novih filmova: {added_movies[0]}, "
                    f"nadograđeno: {upgraded_movies[0]}, koncerata: {added_concerts[0]})...",
                    flush=True,
                )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [PACKAGE UNPACKER] Završeno za {elapsed:.1f} min! "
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
