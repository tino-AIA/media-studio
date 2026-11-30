import datetime
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mine_hidden_hd_movies import (
    BLOCKED_LGBT_RE,
    EPISODE_MARKER_RE,
    EXPLICIT_DUB_RE,
    JUNK_NOISE_RE,
    MAX_HD_FILE_SIZE_MB,
    MAX_VERSIONS_PER_MOVIE,
    MIN_HD_FILE_SIZE_MB,
    MIN_ITEM_SIZE_BYTES,
    MIN_MOVIE_YEAR,
    NARRATIVE_GENRE_IDS,
    PART1_MARKER_RE,
    PART2_ONLY_RE,
    _HTTP_SESSION,
    _supabase_headers,
    choose_streamable_video_file,
    classify_concert_route,
    direct_json_get,
    extract_candidates_for_file,
    flush_rejected,
    group_multi_movie_files,
    has_non_original_dub_audio,
    is_allowed_east_asian_movie,
    lookup_tmdb_by_imdb_id,
    mark_rejected,
    search_tmdb_by_filename_title,
)
from sync_common import (
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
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
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    supabase_deactivate_archive_id,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)

MAX_TRUSTED_MINE_SECONDS = 50 * 60
MAX_PAGES_PER_UPLOADER = 100
MAX_ITEMS_PER_RUN = 3000

MIN_TURKISH_TMDB_RATING = 7.6
MIN_TURKISH_TMDB_POPULARITY = 12.0

mem_lock = threading.RLock()


def is_allowed_turkish_movie(details, target_media_type):
    """Propušta turske filmove samo ako su vrhunski klasici po TMDB-u."""
    if target_media_type != "movie":
        return True
    orig_lang = (details.get("original_language") or "").lower()
    if orig_lang == "tr":
        vote_avg = float(details.get("vote_average") or 0.0)
        tmdb_pop = float(details.get("popularity") or 0.0)
        if vote_avg < MIN_TURKISH_TMDB_RATING or tmdb_pop < MIN_TURKISH_TMDB_POPULARITY:
            return False
    return True


def fetch_trusted_uploaders(limit=250):
    """Dohvaća aktivne uploadere iz Supabase tablice trusted_uploaders (najprije neskenirane)."""
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        print("  ! Nedostaje SUPABASE_URL ili SUPABASE_SERVICE_KEY.", flush=True)
        return []
    try:
        r = _HTTP_SESSION.get(
            f"{SUPABASE_URL}/rest/v1/trusted_uploaders",
            params={
                "select": "id,email,total_items_seen,valid_movies_found,is_active,last_mined_at",
                "or": "(is_active.eq.true,is_active.is.null)",
                "order": "last_mined_at.asc.nullsfirst,total_items_seen.desc",
                "limit": limit,
            },
            headers=_supabase_headers(),
            timeout=(5, 25),
        )
        if r.status_code == 200:
            return r.json() or []
        print(f"  ! Supabase odgovor ({r.status_code}): {r.text[:250]}", flush=True)
    except Exception as exc:
        print(f"  ! Greška dohvaćanja trusted_uploaders: {exc}", flush=True)
    return []


def update_trusted_uploader_stats(row_id, total_seen, added_valid, mark_mined=True):
    if not row_id or not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return
    payload = {
        "total_items_seen": int(total_seen),
        "valid_movies_found": int(added_valid),
        "is_active": True,
    }
    if mark_mined:
        payload["last_mined_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    try:
        _HTTP_SESSION.patch(
            f"{SUPABASE_URL}/rest/v1/trusted_uploaders",
            params={"id": f"eq.{row_id}"},
            headers=_supabase_headers(prefer="return=minimal"),
            json=payload,
            timeout=(5, 20),
        )
    except Exception:
        pass


def fetch_all_uploader_items(email, existing_archive_ids, deadline_ts):
    """Povlači sve nepregledane stavke s profila pojedinog uploadera."""
    q = (
        f'mediatype:(movies OR data) AND uploader:"{email}" '
        f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
        f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO *]'
    )
    docs_by_id = {}
    total_on_profile = 0
    finished_all = True

    for page in range(1, MAX_PAGES_PER_UPLOADER + 1):
        if time.monotonic() > deadline_ts:
            finished_all = False
            break
        data = direct_json_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": q,
                "fl[]": ["identifier", "title", "year", "downloads", "description", "subject", "uploader"],
                "sort[]": "downloads desc",
                "rows": 100,
                "page": page,
                "output": "json",
            },
        )
        if data is None:
            finished_all = False
            break
        resp = data.get("response") or {}
        if page == 1:
            total_on_profile = int(resp.get("numFound") or 0)
        docs = resp.get("docs") or []
        if not docs:
            break
        for doc in docs:
            ident = (doc.get("identifier") or "").strip()
            if not ident or ident in existing_archive_ids or ident in docs_by_id:
                continue
            if ident.lower().startswith(("youtube-", "yt-")):
                continue
            blob = f"{ident} {doc.get('title') or ''} {doc.get('subject') or ''}"
            if EPISODE_MARKER_RE.search(blob) or JUNK_NOISE_RE.search(blob) or EXPLICIT_DUB_RE.search(blob):
                mark_rejected(ident, doc.get("title") or ident, 0, existing_archive_ids)
                continue
            if (
                BLOCKED_LGBT_RE.search(blob)
                or contains_hentai_or_adult(ident, blob)
                or contains_blocked_regional_or_arabic(ident, blob)
            ):
                mark_rejected(ident, doc.get("title") or ident, 0, existing_archive_ids)
                continue
            docs_by_id[ident] = doc
        if page * 100 >= total_on_profile:
            break

    return list(docs_by_id.values()), total_on_profile, finished_all


def mine_trusted_uploaders():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_TRUSTED_MINE_SECONDS
    print("=== [TRUSTED UPLOADERS MINER] Ciljano skeniranje provjerenih profila iz Supabasea ===", flush=True)

    uploaders = fetch_trusted_uploaders(limit=250)
    if not uploaders:
        print("  Nema aktivnih uploadera u tablici 'trusted_uploaders'.", flush=True)
        return

    existing_archive_ids, seen_tmdb_ids, seen_title_years, all_movie_rows = fetch_existing_catalog_state("movie")
    c_arch_ids, c_tmdb_ids, c_title_years, _ = fetch_existing_catalog_state("concert")
    existing_archive_ids.update(c_arch_ids)
    seen_concert_tmdb_ids = set(c_tmdb_ids)
    seen_concert_title_years = set(c_title_years)

    tmdb_versions = {}
    existing_stream_urls = set()
    for r in all_movie_rows:
        s_url = str(r.get("stream_url") or "")
        if s_url:
            existing_stream_urls.add(s_url)
        if not r.get("is_valid", True):
            continue
        mid = int(r.get("tmdb_id") or 0)
        if mid > 0:
            arch_id = str(r.get("archive_id") or "")
            fn_guess = unquote(s_url.split("/")[-1]) if "/" in s_url else arch_id
            q_est = compute_true_quality_score(fn_guess)
            pop_val = float(r.get("popularity_score") or 0.0)
            tmdb_versions.setdefault(mid, []).append({
                "archive_id": arch_id,
                "quality_score": q_est,
                "pop_score": pop_val,
            })

    for mid in tmdb_versions:
        tmdb_versions[mid].sort(key=lambda x: (x["quality_score"], x["pop_score"]), reverse=True)

    never_mined_cnt = sum(1 for u in uploaders if not u.get("last_mined_at"))
    print(
        f"  Učitano {len(uploaders)} trusted uploadera (nikad skeniranih: {never_mined_cnt}) | "
        f"Katalog: {len(seen_tmdb_ids)} filmova, {len(seen_concert_tmdb_ids)} koncerata.",
        flush=True,
    )

    total_added_movies = [0]
    total_upgraded_movies = [0]
    total_added_concerts = [0]

    def process_video_for_uploader(ident, doc, arch_md, raw_title, best, sibling_videos, is_multi_package, uploader_hits_counter):
        if time.monotonic() > deadline_ts:
            return False
        if not best or float(best.get("size_mb") or 0) > MAX_HD_FILE_SIZE_MB:
            return False
        if best["stream_url"] in existing_stream_urls:
            return False
        if JUNK_NOISE_RE.search(best["filename"]):
            return False
        if BLOCKED_LGBT_RE.search(f"{ident} {best['filename']} {raw_title}"):
            return False

        imdb_id, title_candidates, parsed_y = extract_candidates_for_file(
            ident, doc, best, arch_md, allow_item_fallback=(not is_multi_package)
        )
        if not imdb_id and not title_candidates:
            return False

        chosen_hit = lookup_tmdb_by_imdb_id(imdb_id) if imdb_id else None
        match_via = f"IMDb:{imdb_id}" if chosen_hit else ("MULTI-PKG/TMDB" if is_multi_package else "FILENAME/TMDB")
        if chosen_hit is None and title_candidates:
            chosen_hit = search_tmdb_by_filename_title(title_candidates, parsed_y)
        if chosen_hit is None:
            return False

        mid = int(chosen_hit["id"])
        save_archive_id = f"{ident},tmdb-{mid}" if (is_multi_package or ident in existing_archive_ids) else ident

        with mem_lock:
            if save_archive_id in existing_archive_ids:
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
                ident,
                best.get("filename") or "",
                raw_title,
                details.get("orig_title") or "",
                details.get("hr_title") or "",
                details.get("overview_hr") or "",
                arch_md.get("subject") or "",
                arch_md.get("description") or "",
            ] if x
        )
        if BLOCKED_LGBT_RE.search(full_check_blob):
            return False

        concert_mtype, concert_genres = classify_concert_route(details, arch_md, ident, best["filename"], str(raw_title))
        target_media_type = concert_mtype or "movie"

        if not is_allowed_east_asian_movie(details, target_media_type):
            return False

        if not is_allowed_turkish_movie(details, target_media_type):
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
        if not imdb_id:
            if has_sequel_number_mismatch(expected_titles, best["filename"], "" if is_multi_package else ident):
                return False
            ok, _ = validate_movie_match(
                ident,
                {} if is_multi_package else arch_md,
                arch_rt,
                details,
                expected_titles,
                rel_year,
                require_credits=has_multiple_tmdb_versions(details["orig_title"]),
                chosen_filename=best["filename"],
                chosen_size_mb=best["size_mb"],
            )
            if not ok:
                return False

        if target_media_type == "movie":
            if has_non_original_dub_audio(
                {} if is_multi_package else arch_md,
                ident,
                best["filename"],
                "" if is_multi_package else str(raw_title),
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
            uploader_hits_counter[0] += 1
            if replaced_arch_id:
                total_upgraded_movies[0] += 1
            elif target_media_type == "concert":
                total_added_concerts[0] += 1
            else:
                total_added_movies[0] += 1
        tag = "ZAMJENA" if replaced_arch_id else ("KONCERT" if target_media_type == "concert" else "HD")
        print(
            f"    + [{tag} {int(best['size_mb'])}MB | {res_lbl} | Q:{q_score} | {match_via}] "
            f"{details['hr_title']} ({rel_year}) [{os.path.basename(best['filename'])}]",
            flush=True,
        )
        return True

    def inspect_doc_for_uploader(doc, uploader_hits_counter):
        if time.monotonic() > deadline_ts:
            return
        ident = doc.get("identifier") or ""
        raw_title = doc.get("title") or ident
        if isinstance(raw_title, list):
            raw_title = raw_title[0]

        videos, arch_md = get_archive_item_details(ident, min_size_mb=MIN_HD_FILE_SIZE_MB, allow_mkv=True)
        if not videos:
            if ident not in existing_archive_ids:
                mark_rejected(ident, raw_title, 0, existing_archive_ids)
            return

        ep_hits = sum(1 for v in videos if EPISODE_MARKER_RE.search(v.get("filename") or ""))
        if ep_hits >= 2:
            if ident not in existing_archive_ids:
                mark_rejected(ident, raw_title, 0, existing_archive_ids)
            return

        grouped_movies = group_multi_movie_files(videos)
        if not grouped_movies:
            if ident not in existing_archive_ids:
                mark_rejected(ident, raw_title, 0, existing_archive_ids)
            return

        if len(grouped_movies) >= 2:
            for best_vid, sibling_grp in grouped_movies:
                if time.monotonic() > deadline_ts:
                    break
                process_video_for_uploader(
                    ident, doc, arch_md, raw_title, best_vid, sibling_grp, True, uploader_hits_counter
                )
            if ident not in existing_archive_ids:
                mark_rejected(ident, f"[MULTI-PKG {len(grouped_movies)}] {raw_title}", 0, existing_archive_ids)
            return

        if ident in existing_archive_ids:
            return

        part1_videos = [v for v in videos if PART1_MARKER_RE.search(v.get("filename") or "")]
        if part1_videos:
            best = choose_streamable_video_file(part1_videos)
        else:
            non_part2 = [v for v in videos if not PART2_ONLY_RE.search(v.get("filename") or "")]
            if not non_part2:
                mark_rejected(ident, raw_title, 0, existing_archive_ids)
                return
            best = choose_streamable_video_file(non_part2)

        ok_saved = process_video_for_uploader(
            ident, doc, arch_md, raw_title, best, videos, False, uploader_hits_counter
        )
        if not ok_saved:
            mark_rejected(ident, raw_title, 0, existing_archive_ids)

    inspected_items_in_run = 0
    processed_uploaders_cnt = 0

    for idx, u_row in enumerate(uploaders, start=1):
        if time.monotonic() > deadline_ts - 60 or inspected_items_in_run >= MAX_ITEMS_PER_RUN:
            break

        u_id = u_row.get("id")
        email = (u_row.get("email") or "").strip().lower()
        prev_valid = int(u_row.get("valid_movies_found") or 0)
        prev_seen = int(u_row.get("total_items_seen") or 0)
        if not email:
            continue

        docs, total_on_profile, finished_listing = fetch_all_uploader_items(email, existing_archive_ids, deadline_ts - 45)
        flush_rejected(force=True)

        print(
            f"[{idx}/{len(uploaders)}] Uploader '{email}': ukupno {total_on_profile} na profilu, "
            f"novih nepregledanih: {len(docs)}",
            flush=True,
        )

        uploader_hits = [0]
        completed_full_inspection = finished_listing

        if docs:
            pool = ThreadPoolExecutor(max_workers=16)
            try:
                for start_i in range(0, len(docs), 32):
                    if time.monotonic() > deadline_ts - 30 or inspected_items_in_run >= MAX_ITEMS_PER_RUN:
                        completed_full_inspection = False
                        break
                    chunk = docs[start_i:start_i + 32]
                    inspected_items_in_run += len(chunk)
                    futs = [pool.submit(inspect_doc_for_uploader, d, uploader_hits) for d in chunk]
                    try:
                        for fut in as_completed(futs, timeout=min(45, max(2.0, deadline_ts - time.monotonic()))):
                            try:
                                fut.result(timeout=1)
                            except Exception:
                                pass
                    except Exception:
                        for f in futs:
                            f.cancel()
                    flush_rejected(force=True)
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

        new_total_seen = max(prev_seen, total_on_profile)
        new_valid_found = prev_valid + uploader_hits[0]
        update_trusted_uploader_stats(
            u_id,
            new_total_seen,
            new_valid_found,
            mark_mined=completed_full_inspection,
        )
        if completed_full_inspection:
            processed_uploaders_cnt += 1

    flush_rejected(force=True)
    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [TRUSTED UPLOADERS MINER] Završeno za {elapsed:.1f} min! "
        f"Dovršeno profila: {processed_uploaders_cnt}, pregledano stavki: {inspected_items_in_run} | "
        f"Dodano {total_added_movies[0]} filmova, nadograđeno {total_upgraded_movies[0]} verzija, "
        f"dodano {total_added_concerts[0]} koncerata | Ukupno filmova u bazi: {len(seen_tmdb_ids)}. ===",
        flush=True,
    )


if __name__ == "__main__":
    mine_trusted_uploaders()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
