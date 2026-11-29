import os
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import unquote

import requests
import requests.api

socket.setdefaulttimeout(15)

_ORIG_SESSION_REQUEST = requests.Session.request
_ORIG_API_REQUEST = requests.api.request


def _enforced_timeout_request(self, method, url, *args, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (5, 25)
        return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)
    t = kwargs.get("timeout")
    if t is None or (isinstance(t, (int, float)) and t > 5):
        kwargs["timeout"] = (2.5, 4)
    return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)


def _enforced_api_request(method, url, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (5, 25)
        return _ORIG_API_REQUEST(method, url, **kwargs)
    t = kwargs.get("timeout")
    if t is None or (isinstance(t, (int, float)) and t > 5):
        kwargs["timeout"] = (2.5, 4)
    return _ORIG_API_REQUEST(method, url, **kwargs)


requests.Session.request = _enforced_timeout_request
requests.api.request = _enforced_api_request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sync_common import (
    TMDB_API_KEY,
    TMDB_BASE,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    compute_true_quality_score,
    determine_primary_genres,
    extract_year_from_text,
    fetch_existing_catalog_state,
    get_archive_item_details,
    get_tmdb_movie_details,
    has_animation_live_action_mismatch,
    has_multiple_tmdb_versions,
    inspect_stream_audio_tracks,
    is_foreign_dub_without_english,
    pick_best_video_file,
    safe_get,
    supabase_patch_row,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)

mem_lock = threading.RLock()

PARODY_OR_SPOOF_RE = re.compile(
    r"(?i)(?:\b(?:parody|spoof|rifftrax|mockbuster|fan[\s._-]*film|fan[\s._-]*edit|brickfilm|lego|puppet)\b)"
)


def try_find_true_live_action_replacement(details, rel_year, existing_archive_ids):
    titles = []
    for t in (details.get("orig_title"), details.get("en_title"), details.get("hr_title")):
        if t and t not in titles:
            titles.append(t)

    for q_t in titles[:2]:
        safe_q = re.sub(r'["\\]', " ", q_t).strip()
        if len(safe_q) < 2:
            continue
        q = (
            f'mediatype:movies AND title:("{safe_q}") '
            f'AND format:("MPEG4" OR "Matroska") '
            f'AND -subject:animation AND -subject:cartoon AND -subject:anime '
            f'AND item_size:[500000000 TO *]'
        )
        data = safe_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": q,
                "fl[]": ["identifier", "title", "year", "downloads"],
                "sort[]": "downloads desc",
                "rows": 15,
                "page": 1,
                "output": "json",
            },
            timeout=5,
        )
        docs = ((data or {}).get("response") or {}).get("docs") or []
        for doc in docs:
            ident = (doc.get("identifier") or "").strip()
            if not ident or ident in existing_archive_ids or ident.lower().startswith(("youtube-", "yt-")):
                continue
            videos, arch_md = get_archive_item_details(ident, min_size_mb=450, allow_mkv=True)
            valid_vids = [v for v in videos if 450 <= float(v.get("size_mb") or 0) <= 9500]
            if not valid_vids:
                continue
            best = pick_best_video_file(valid_vids)
            if not best:
                continue
            arch_rt = int(best.get("duration_mins") or 0)
            expected_titles = list({details["orig_title"], details["hr_title"], details.get("en_title", "")})
            ok, _ = validate_movie_match(
                ident,
                arch_md,
                arch_rt,
                details,
                expected_titles,
                rel_year,
                require_credits=has_multiple_tmdb_versions(details["orig_title"]),
                chosen_filename=best["filename"],
                chosen_size_mb=best["size_mb"],
            )
            if not ok:
                continue
            if is_foreign_dub_without_english(arch_md, ident, best["stream_url"], details.get("original_language", "")):
                continue
            if not verify_stream_url_playable(best["stream_url"]):
                continue
            return ident, best, arch_rt
    return None, None, 0


def run_fix_cartoon_movie_mixups():
    start_ts = time.monotonic()
    print("=== [FIX CARTOON / MOVIE MIXUPS] Čišćenje crtića pod igranim filmovima i razdvajanje žanrova ===", flush=True)

    existing_archive_ids, _, _, all_rows = fetch_existing_catalog_state(None)
    active_movies = [r for r in all_rows if r.get("is_valid", True) and r.get("media_type") == "movie"]
    active_series = [r for r in all_rows if r.get("is_valid", True) and r.get("media_type") == "series"]

    print(f"  Aktivnih filmova: {len(active_movies)} | Aktivnih serija/crtića: {len(active_series)}", flush=True)

    stats = {
        "cartoon_removed_from_live_action": 0,
        "live_action_replaced_clean": 0,
        "live_action_removed_from_cartoon": 0,
        "retagged_to_animated": 0,
        "series_fixed": 0,
    }

    by_tmdb_movies = {}
    for r in active_movies:
        mid = int(r.get("tmdb_id") or 0)
        if mid > 0:
            by_tmdb_movies.setdefault(mid, []).append(r)

    def process_movie_group(item):
        mid, rows = item
        details = get_tmdb_movie_details(mid)
        if not details:
            return

        g_ids = set(details.get("genre_ids") or [])
        is_tmdb_anim = 16 in g_ids
        hr_title = details.get("hr_title") or rows[0].get("title") or ""
        rel_year = extract_year_from_text(details.get("release_date") or "") or int(rows[0].get("release_year") or 0)
        tmdb_rt = int(details.get("runtime") or 0)

        removed_any_for_live_action = False
        remaining_valid = 0

        for r in rows:
            arch_id = str(r.get("archive_id") or "")
            base_ident = arch_id.split(",")[0]
            s_url = str(r.get("stream_url") or "")
            fn_from_url = unquote(s_url.split("/")[-1]) if "/" in s_url else arch_id
            arch_rt = int(r.get("archive_runtime") or 0)
            existing_genres = list(r.get("genres") or [])

            # Brza provjera po nazivu/URL-u prije poziva prema Archive.org
            quick_mismatch = has_animation_live_action_mismatch(is_tmdb_anim, {}, arch_id, fn_from_url, r.get("title") or "")
            is_parody = (not is_tmdb_anim) and bool(PARODY_OR_SPOOF_RE.search(f"{arch_id} {fn_from_url}"))

            # Provjera velikog nesklada trajanja (npr. 22-minutna epizoda crtića pod 120-minutnim igranim filmom)
            severe_rt_mismatch = (
                not is_tmdb_anim
                and tmdb_rt >= 75
                and 0 < arch_rt < int(tmdb_rt * 0.65)
            )

            arch_md = {}
            if not quick_mismatch and not is_parody and not severe_rt_mismatch:
                # Dublja provjera metapodataka na Archive.org za naslove koji imaju sumnjive riječi
                if re.search(r"(?i)\b(?:star[\s._-]*wars|halloween|batman|superman|spider[\s._-]*man|x[\s._-]*men|transformers|teenage|turtle|ghostbusters|aladdin|mulan|tarzan|hercules|pinocchio|cinderella|beauty|jungle|robin[\s._-]*hood)\b", f"{hr_title} {details.get('orig_title', '')}"):
                    _, arch_md = get_archive_item_details(base_ident, min_size_mb=50, allow_mkv=True)

            full_mismatch = has_animation_live_action_mismatch(is_tmdb_anim, arch_md, arch_id, fn_from_url, r.get("title") or "")

            if quick_mismatch or is_parody or severe_rt_mismatch or full_mismatch:
                supabase_patch_row("catalog_items", r["id"], {"is_valid": False})
                with mem_lock:
                    if not is_tmdb_anim:
                        stats["cartoon_removed_from_live_action"] += 1
                    else:
                        stats["live_action_removed_from_cartoon"] += 1
                kind_lbl = "crtić/parodija pod igranim filmom" if not is_tmdb_anim else "igrani rip pod animiranim filmom"
                print(f"  ✕ Uklonjen krivi upar ({kind_lbl}): {hr_title} ({rel_year}) [{arch_id}]", flush=True)
                if not is_tmdb_anim:
                    removed_any_for_live_action = True
                continue

            remaining_valid += 1

            # Ako je film animirani na TMDB-u, a u Supabaseu nema oznaku "Animirani klasici", prebacujemo ga u Animirani
            if is_tmdb_anim and "Animirani klasici" not in existing_genres:
                new_genres = determine_primary_genres(
                    details["genre_ids"],
                    details["companies"],
                    details["orig_title"],
                    hr_title,
                    details["overview_hr"],
                    None,
                    orig_lang=details.get("original_language", ""),
                    countries=details.get("countries"),
                )
                supabase_patch_row("catalog_items", r["id"], {"genres": new_genres, "title": hr_title})
                with mem_lock:
                    stats["retagged_to_animated"] += 1
                print(f"  🎨 Prebačen iz Filmova u Animirane: {hr_title} ({rel_year}) -> {new_genres}", flush=True)

        # Ako smo igranom filmu upravo uklonili krivi crtić i ostao je bez kopije, odmah mu pronalazimo pravi igrani film
        if not is_tmdb_anim and removed_any_for_live_action and remaining_valid == 0:
            with mem_lock:
                snap_ids = set(existing_archive_ids)
            new_ident, best_vid, arch_rt = try_find_true_live_action_replacement(details, rel_year, snap_ids)
            if new_ident and best_vid:
                with mem_lock:
                    if new_ident in existing_archive_ids:
                        return
                    existing_archive_ids.add(new_ident)

                t_cnt, _ = inspect_stream_audio_tracks(best_vid["stream_url"])
                q_new = compute_true_quality_score(
                    best_vid["filename"],
                    size_mb=best_vid["size_mb"],
                    duration_mins=arch_rt,
                    width=best_vid.get("width", 0),
                    height=best_vid.get("height", 0),
                    is_derivative=best_vid.get("is_derivative", False),
                    is_multi_audio=(t_cnt >= 2),
                )
                pop_new = max(float(details["popularity"]) * 100.0, 2500.0) + (rel_year * 2) + (q_new * 10.0)
                genres = determine_primary_genres(
                    details["genre_ids"],
                    details["companies"],
                    details["orig_title"],
                    hr_title,
                    details["overview_hr"],
                    None,
                    orig_lang=details.get("original_language", ""),
                    countries=details.get("countries"),
                )[:3]
                supabase_upsert(
                    "catalog_items",
                    [{
                        "archive_id": new_ident,
                        "tmdb_id": mid,
                        "title": hr_title,
                        "media_type": "movie",
                        "genres": genres,
                        "release_year": rel_year,
                        "rating": round(details["vote_average"], 1),
                        "popularity_score": pop_new,
                        "description_hr": details["overview_hr"],
                        "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}" if details["poster_path"] else "",
                        "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
                        "stream_url": best_vid["stream_url"],
                        "is_featured": details["vote_average"] >= 7.8 and 16 not in g_ids,
                        "is_valid": True,
                        "tmdb_runtime": tmdb_rt,
                        "archive_runtime": arch_rt,
                    }],
                    "archive_id",
                )
                with mem_lock:
                    stats["live_action_replaced_clean"] += 1
                print(f"  + Pronađen pravi igrani film: {hr_title} ({rel_year}) [{new_ident}]", flush=True)

    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(process_movie_group, item) for item in by_tmdb_movies.items()]
        for fut in as_completed(futures):
            try:
                fut.result()
            except Exception:
                pass

    # Provjera serija i crtića (media_type = 'series')
    def process_series_row(r):
        mid = int(r.get("tmdb_id") or 0)
        if mid <= 0:
            return
        tv_data = safe_get(
            f"{TMDB_BASE}/tv/{mid}",
            {"api_key": TMDB_API_KEY, "language": "hr-HR"},
        )
        if not tv_data:
            return
        g_ids = {g.get("id") for g in (tv_data.get("genres") or []) if g.get("id")}
        is_tv_anim = 16 in g_ids
        arch_id = str(r.get("archive_id") or "")
        s_url = str(r.get("stream_url") or "")
        title = str(r.get("title") or "")
        existing_genres = list(r.get("genres") or [])

        if has_animation_live_action_mismatch(is_tv_anim, {}, arch_id, s_url, title):
            supabase_patch_row("catalog_items", r["id"], {"is_valid": False})
            with mem_lock:
                stats["series_fixed"] += 1
            print(f"  ✕ Uklonjen miješani upar u serijama/crtićima: {title} [{arch_id}]", flush=True)
            return

        if is_tv_anim and "Animirani klasici" not in existing_genres:
            supabase_patch_row("catalog_items", r["id"], {"genres": ["Animirani klasici", "Crtane serije"]})
            with mem_lock:
                stats["series_fixed"] += 1
            print(f"  🎨 Ispravljen žanr crtane serije: {title}", flush=True)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(process_series_row, r) for r in active_series]
        for fut in as_completed(futures):
            try:
                fut.result()
            except Exception:
                pass

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [FIX CARTOON / MOVIE MIXUPS] Završeno za {elapsed:.1f} min! "
        f"Uklonjeno crtića iz igranih filmova: {stats['cartoon_removed_from_live_action']} | "
        f"Odmah zamijenjeno pravim igranim filmom: {stats['live_action_replaced_clean']} | "
        f"Prebačeno u Animirane: {stats['retagged_to_animated']} | "
        f"Ispravljeno u serijama/crtićima: {stats['series_fixed']}. ===",
        flush=True,
    )


if __name__ == "__main__":
    run_fix_cartoon_movie_mixups()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
