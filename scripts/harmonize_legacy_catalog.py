import os
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import requests.api

socket.setdefaulttimeout(15)

_ORIG_SESSION_REQUEST = requests.Session.request
_ORIG_API_REQUEST = requests.api.request


def _fast_timeout_request(self, method, url, *args, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (5, 25)
        return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)
    kwargs["timeout"] = (3, 6)
    return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)


def _fast_api_request(method, url, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (5, 25)
        return _ORIG_API_REQUEST(method, url, **kwargs)
    kwargs["timeout"] = (3, 6)
    return _ORIG_API_REQUEST(method, url, **kwargs)


requests.Session.request = _fast_timeout_request
requests.api.request = _fast_api_request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sync_common import (
    is_archive_outage_active,
    verify_archive_org_available,
    SB_HEADERS,
    NON_LATIN_TITLE_RE,
    SUPABASE_URL,
    TMDB_API_KEY,
    TMDB_BASE,
    TMDB_IMG_BACKDROP,
    CURATED_CANON_ARCHIVE_SLUGS,
    TALK_SHOW_OR_GAME_SHOW_RE,
    TMDB_IMG_POSTER,
    is_future_release,
    clean_filename_to_title,
    compute_hollywood_popularity_score,
    compute_true_quality_score,
    determine_primary_genres,
    extract_year_from_text,
    flush_audit_log,
    get_archive_item_details,
    get_tmdb_movie_details,
    is_allowed_mainstream_production,
    is_foreign_dub_without_english,
    is_text_untranslated_to_croatian,
    normalize_for_exact_title_compare,
    titles_match_flexibly,
    pick_best_video_file,
    safe_get,
    sanitize_tmdb_rating,
    supabase_patch_row,
    supabase_upsert,
    translate_to_croatian,
    verify_stream_url_playable,
)
from sync_authors import AUTHORS
from sync_series_and_cartoons import (
    determine_tv_primary_genres,
    ensure_croatian_overview,
    extract_series_core_title,
    parse_season_and_episodes,
)

mem_lock = threading.RLock()
MAX_DURATION_SECONDS = 52 * 60

PROTECTED_GENRE_SET = {
    "18+ soft", "18+ hard", "18+",
    "ex-yu filmovi", "ex-yu crtići",
    "disney i pixar klasici", "disney kratki crtići",
    "božićni",
}

RECOGNIZED_MOVIE_GENRES = {
    "Sci-Fi klasici", "Akcija i avantura", "Triler i misterija", "Komedija",
    "Božićni", "Drama", "Krimi", "Romantični", "Vestern", "Ratni", "Vremeplov",
    "Horor", "Ex-Yu filmovi", "Ex-Yu klasici", "Ex-Yu crtići",
    "Animirani klasici", "Disney i Pixar klasici", "Disney kratki crtići",
    "Animirani filmovi", "Klasični crtići", "18+ Soft", "18+ Hard", "18+",
}

RECOGNIZED_SERIES_GENRES = {
    "Ex-Yu serije",
    "Krimi, detektivske i triler serije",
    "Sci-Fi i fantastika serije",
    "Komedije i sitcomi",
    "Avanturističke serije",
    "Dramske i obiteljske serije",
    "Animirane serije",
}

PROTECTED_AUTHOR_BASE_IDS = {aid.strip().lower() for _, aid in AUTHORS if aid}


def is_protected_author_item(archive_id):
    aid_low = str(archive_id or "").strip().lower()
    if not aid_low:
        return False
    if "filmography" in aid_low or "complete-films" in aid_low:
        return True
    base_ident = aid_low.split(",tmdb-")[0].split(",mp4")[0].strip()
    return base_ident in PROTECTED_AUTHOR_BASE_IDS


def fetch_paged_rows(select_cols, filter_query, page_size=1000):
    rows = []
    offset = 0
    while True:
        h = dict(SB_HEADERS)
        h["Range"] = f"{offset}-{offset + page_size - 1}"
        url = f"{SUPABASE_URL}/rest/v1/catalog_items?select={select_cols}&{filter_query}&order=id.asc"
        r = requests.get(url, headers=h, timeout=(5, 25))
        if r.status_code not in (200, 206):
            break
        batch = r.json() or []
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return rows


def map_movie_genre_to_series_genre(old_genres, is_exyu=False):
    if is_exyu:
        return ["Ex-Yu serije"]
    g_low = [str(g).strip().lower() for g in (old_genres or []) if g]
    if any("animiran" in g or "crtić" in g or "crtic" in g for g in g_low):
        return ["Animirane serije"]
    if any("krimi" in g or "triler" in g or "misterij" in g or "horor" in g for g in g_low):
        return ["Krimi, detektivske i triler serije"]
    if any("sci-fi" in g or "fantast" in g for g in g_low):
        return ["Sci-Fi i fantastika serije"]
    if any("komedij" in g or "sitcom" in g for g in g_low):
        return ["Komedije i sitcomi"]
    if any("akcij" in g or "avantur" in g or "vestern" in g or "ratni" in g for g in g_low):
        return ["Avanturističke serije"]
    return ["Dramske i obiteljske serije"]


def resolve_vremeplov_decade(year):
    yr = int(year or 0)
    if yr >= 1960:
        return "60-e"
    if yr >= 1950:
        return "50-e"
    if yr >= 1940:
        return "40-e"
    if yr >= 1930:
        return "30-e"
    return "Nijemi film"


NON_FILM_REPAIR_RE = re.compile(
    r"(?i)(?:^(?:youtube-|yt-)|\b(?:europython|scikit-image|tout\s+le\s+monde\s+en\s+parle|"
    r"rendez-vous\s+de\s+la\s+lecture|hagan\s+reviews|xvideos|360p|behind\s+the\s+scenes|"
    r"making\s+of|dvd\s+extras|siterip|biodiversit[eé])\b)"
)


def search_archive_stream_for_row(row, tmdb_det=None):
    """Pokušava pronaći igriv Archive.org stream_url za zapis bez stream_url-a (prvo po vlastitom archive_id-u, zatim pretragom po naslovu/godini)."""
    aid = str(row.get("archive_id") or "").strip()
    mtype = str(row.get("media_type") or "movie")
    title = str(row.get("title") or "").strip()
    rel_year = int(row.get("release_year") or 0)
    tmdb_rt = int((tmdb_det or {}).get("runtime") or row.get("tmdb_runtime") or 0)
    orig_lang = str((tmdb_det or {}).get("original_language") or row.get("original_language") or "en").lower()

    if NON_FILM_REPAIR_RE.search(f"{aid} {title}"):
        return "", 0, None

    expected_norms = {
        normalize_for_exact_title_compare(x)
        for x in [
            title,
            clean_filename_to_title(title)[0],
            (tmdb_det or {}).get("orig_title") or "",
            (tmdb_det or {}).get("en_title") or "",
            (tmdb_det or {}).get("hr_title") or "",
        ]
        if x
    }
    expected_norms.discard("")

    # Korak 1: Provjeri bazni archive_id iz samog retka
    base_ident = aid.split(",tmdb-")[0].split(",mp4")[0].strip()
    if base_ident and not base_ident.startswith(("http", "tmdb-tv-", "checkpoint:", "tv_queue:", "series_seed:")):
        min_mb = 30 if mtype == "series" else 120
        vids, arch_md = get_archive_item_details(base_ident, min_size_mb=min_mb, allow_mkv=True)
        if vids:
            if mtype == "series":
                eps = []
                for v in vids:
                    s_num, ep_nums = parse_season_and_episodes(base_ident, v["filename"])
                    if s_num >= 1 and ep_nums:
                        for e_no in ep_nums:
                            eps.append({
                                "season": s_num,
                                "episode": e_no,
                                "title": f"S{s_num:02d}E{e_no:02d}",
                                "url": v["stream_url"],
                                "duration": "",
                            })
                if eps:
                    eps.sort(key=lambda x: (x["season"], x["episode"]))
                    if verify_stream_url_playable(eps[0]["url"]):
                        return eps[0]["url"], int(vids[0].get("duration_mins") or 0), eps
            else:
                is_bundle_pkg = "filmography" in base_ident.lower() or "complete-films" in base_ident.lower() or len(vids) >= 3
                cand_vids = vids
                if is_bundle_pkg:
                    if title.lower().startswith("filmography"):
                        # Skupna kartica same filmografije nema vlastiti pojedinačni film
                        return "", 0, None
                    matched_vids = []
                    for v in vids:
                        fn_clean, _ = clean_filename_to_title(v.get("filename") or "")
                        fn_norm = normalize_for_exact_title_compare(fn_clean)
                        if fn_norm and titles_match_flexibly(fn_norm, expected_norms):
                            matched_vids.append(v)
                    cand_vids = matched_vids
                best = pick_best_video_file(cand_vids) if cand_vids else None
                if best and verify_stream_url_playable(best["stream_url"]):
                    return best["stream_url"], int(best.get("duration_mins") or 0), None

    # Korak 2: Pretraga Archive.org po engleskom/izvornom naslovu i godini
    search_titles = []
    if tmdb_det:
        for t in (tmdb_det.get("orig_title"), tmdb_det.get("en_title"), tmdb_det.get("hr_title")):
            if t and t not in search_titles:
                search_titles.append(t)
    clean_t, parsed_y = clean_filename_to_title(title)
    if clean_t and clean_t not in search_titles:
        search_titles.append(clean_t)
    target_y = rel_year or parsed_y

    for st in search_titles[:2]:
        clean_q = re.sub(r"[^\w\s]", " ", str(st)).strip()
        if len(clean_q) < 3:
            continue
        y_clause = f" AND year:[{target_y - 1} TO {target_y + 1}]" if target_y > 0 else ""
        q = f'title:"{clean_q}"{y_clause} AND mediatype:(movies OR data) AND -subject:trailer AND -subject:news'
        data = safe_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": q,
                "fl[]": ["identifier", "title", "downloads"],
                "sort[]": "downloads desc",
                "rows": 6,
                "output": "json",
            },
            timeout=5,
        )
        for doc in ((data or {}).get("response") or {}).get("docs") or []:
            cand_id = str(doc.get("identifier") or "").strip()
            if not cand_id or cand_id.lower().startswith(("youtube-", "yt-")):
                continue
            min_mb = 30 if mtype == "series" else 140
            vids, arch_md = get_archive_item_details(cand_id, min_size_mb=min_mb, allow_mkv=True)
            if not vids:
                continue
            if mtype == "series":
                eps = []
                for v in vids:
                    s_num, ep_nums = parse_season_and_episodes(cand_id, v["filename"])
                    if s_num >= 1 and ep_nums:
                        for e_no in ep_nums:
                            eps.append({
                                "season": s_num,
                                "episode": e_no,
                                "title": f"S{s_num:02d}E{e_no:02d}",
                                "url": v["stream_url"],
                                "duration": "",
                            })
                if eps:
                    eps.sort(key=lambda x: (x["season"], x["episode"]))
                    if verify_stream_url_playable(eps[0]["url"]):
                        return eps[0]["url"], int(vids[0].get("duration_mins") or 0), eps
            else:
                best = pick_best_video_file(vids)
                if not best:
                    continue
                if is_foreign_dub_without_english(arch_md, cand_id, best["filename"], orig_lang=orig_lang):
                    continue
                arch_rt = int(best.get("duration_mins") or 0)
                if tmdb_rt >= 65 and arch_rt > 0:
                    if arch_rt < int(tmdb_rt * 0.72) or arch_rt > int(tmdb_rt * 1.45):
                        continue
                if verify_stream_url_playable(best["stream_url"]):
                    return best["stream_url"], arch_rt, None

    return "", 0, None


def repair_missing_stream_urls(deadline_ts):
    """Korak 1: Za sve aktivne zapise bez stream_url (213 kom.) pokušava pronaći Archive.org video link,
    a ako ne postoji nigdje na Archive.org-u, postavlja is_valid = false."""
    print("1/5 Provjera i oporavak aktivnih zapisa bez stream_url na Archive.org...", flush=True)
    missing_rows = fetch_paged_rows(
        "id,archive_id,tmdb_id,title,media_type,genres,release_year,tmdb_runtime,original_language,episodes",
        "is_valid=eq.true&or=(stream_url.is.null,stream_url.eq.,stream_url.not.like.http*)",
        page_size=500,
    )
    if not missing_rows:
        print("  ✓ Nema aktivnih zapisa bez stream_url.", flush=True)
        return 0, 0

    print(f"  Pronađeno {len(missing_rows)} aktivnih zapisa bez stream_url — pretražujem Archive.org...", flush=True)
    repaired = [0]
    disabled = [0]

    def process_missing(row):
        if time.monotonic() > deadline_ts:
            return
        # Ako je serija, provjeri ima li stvarne epizode; prazne serije odmah gasi
        eps = row.get("episodes") or []
        if row.get("media_type") == "series":
            if not isinstance(eps, list) or not eps:
                supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
                with mem_lock:
                    disabled[0] += 1
                print(f"  ✕ [SERIJA BEZ EPIZODA -> FALSE] {row.get('title')} [{row.get('archive_id')}]", flush=True)
                return
            first_u = next((str(e.get("url") or "").strip() for e in eps if isinstance(e, dict) and str(e.get("url") or "").startswith("http")), "")
            if first_u and verify_stream_url_playable(first_u):
                supabase_patch_row("catalog_items", row["id"], {"stream_url": first_u})
                with mem_lock:
                    repaired[0] += 1
                print(f"  ✓ [POPUNJEN STREAM IZ EPIZODA] {row.get('title')} [{row.get('archive_id')}]", flush=True)
            else:
                supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
                with mem_lock:
                    disabled[0] += 1
            return

        mid = int(row.get("tmdb_id") or 0)
        tmdb_det = get_tmdb_movie_details(mid) if (mid > 0 and row.get("media_type") == "movie") else None
        found_url, found_rt, found_eps = search_archive_stream_for_row(row, tmdb_det=tmdb_det)
        if found_url:
            patch = {"stream_url": found_url}
            if found_rt > 0:
                patch["archive_runtime"] = found_rt
            if found_eps:
                patch["episodes"] = found_eps
            supabase_patch_row("catalog_items", row["id"], patch)
            with mem_lock:
                repaired[0] += 1
            print(f"  ✓ [STREAM PRONAĐEN] {row.get('title')} ({row.get('release_year') or '?'}) -> {found_url}", flush=True)
        else:
            supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
            with mem_lock:
                disabled[0] += 1
            print(f"  ✕ [NEMA VIDEA -> FALSE] {row.get('title')} [{row.get('archive_id')}]", flush=True)

    pool = ThreadPoolExecutor(max_workers=12)
    try:
        for start_i in range(0, len(missing_rows), 24):
            if time.monotonic() > deadline_ts:
                break
            chunk = missing_rows[start_i:start_i + 24]
            futs = [pool.submit(process_missing, r) for r in chunk]
            try:
                for fut in as_completed(futs, timeout=45):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                for f in futs:
                    if not f.done():
                        f.cancel()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    flush_audit_log(force=True)
    print(f"  ✓ Oporavljeno linkova: {repaired[0]} | Ugašeno bez videa: {disabled[0]}.", flush=True)
    return repaired[0], disabled[0]


def fix_ghosted_series_and_enrich_tv(deadline_ts):
    """Korak 2: Ispravlja ghostane serije s filmskim žanrovima (Seinfeld, Dr. House, Moderna obitelj...)
    i dopunjuje original_language + production_countries za sve serije."""
    print("2/5 Usklađivanje žanrova i TMDB metapodataka (jezik/država) za sve serije...", flush=True)
    series_rows = fetch_paged_rows(
        "id,archive_id,tmdb_id,title,genres,release_year,description_hr,original_language,production_countries",
        "media_type=eq.series&is_valid=eq.true",
        page_size=1000,
    )
    fixed_genres = [0]
    enriched_tv = [0]

    def process_series(sr):
        if time.monotonic() > deadline_ts:
            return
        s_title = str(sr.get("title") or "")
        s_aid = str(sr.get("archive_id") or "")
        if TALK_SHOW_OR_GAME_SHOW_RE.search(f"{s_title} {s_aid}"):
            supabase_patch_row("catalog_items", sr["id"], {"is_valid": False})
            with mem_lock:
                fixed_genres[0] += 1
            print(f"  ✕ [TALK-SHOW / KVIZ UGAŠEN] {s_title} [{s_aid}]", flush=True)
            return

        mid = int(sr.get("tmdb_id") or 0)
        old_g = list(sr.get("genres") or [])
        has_valid_series_g = bool(set(old_g) & RECOGNIZED_SERIES_GENRES)
        needs_meta = (
            not str(sr.get("original_language") or "").strip()
            or not (sr.get("production_countries") or [])
            or is_text_untranslated_to_croatian(sr.get("description_hr") or "")
            or bool(NON_LATIN_TITLE_RE.search(s_title))
        )
        if has_valid_series_g and not needs_meta:
            return

        tv_det = None
        if mid > 0:
            tv_det = safe_get(
                f"{TMDB_BASE}/tv/{mid}",
                {"api_key": TMDB_API_KEY, "language": "hr-HR"},
                timeout=5,
            )

        patch = {}
        if tv_det:
            tv_type = str(tv_det.get("type") or "").strip().lower()
            if tv_type in {"talk show", "news"} or TALK_SHOW_OR_GAME_SHOW_RE.search(
                f"{tv_det.get('original_name') or ''} {tv_det.get('name') or ''}"
            ):
                supabase_patch_row("catalog_items", sr["id"], {"is_valid": False})
                with mem_lock:
                    fixed_genres[0] += 1
                print(f"  ✕ [TALK-SHOW / VIJESTI UGAŠEN] {s_title} [{s_aid}]", flush=True)
                return
            orig_lang = str(tv_det.get("original_language") or "").lower().strip()
            countries = sorted({str(c).upper().strip() for c in (tv_det.get("origin_country") or []) if c})
            if orig_lang and str(sr.get("original_language") or "").lower() != orig_lang:
                patch["original_language"] = orig_lang
            if countries and sorted(str(c).upper() for c in (sr.get("production_countries") or [])) != countries:
                patch["production_countries"] = countries

            g_ids = [g.get("id") for g in (tv_det.get("genres") or []) if g.get("id")]
            orig_name = tv_det.get("original_name") or sr.get("title") or ""
            hr_name = tv_det.get("name") or sr.get("title") or ""
            if NON_LATIN_TITLE_RE.search(s_title):
                resolved_tv_title = hr_name if not NON_LATIN_TITLE_RE.search(hr_name) else translate_to_croatian(s_title)
                if resolved_tv_title and not NON_LATIN_TITLE_RE.search(resolved_tv_title):
                    patch["title"] = resolved_tv_title
            is_exyu = "Ex-Yu serije" in old_g or orig_lang in {"hr", "sr", "bs", "sl", "mk", "sh"}
            new_g = ["Ex-Yu serije"] if is_exyu else determine_tv_primary_genres(g_ids, orig_name, hr_name)
            if not has_valid_series_g or new_g != old_g:
                patch["genres"] = new_g

            old_desc = str(sr.get("description_hr") or "").strip()
            if not old_desc or is_text_untranslated_to_croatian(old_desc):
                ov_hr = ensure_croatian_overview(tv_det.get("overview") or "", tmdb_id=mid)
                if ov_hr and ov_hr != old_desc:
                    patch["description_hr"] = ov_hr
        elif not has_valid_series_g:
            is_exyu = "Ex-Yu serije" in old_g or "ex-yu" in " ".join(old_g).lower()
            patch["genres"] = map_movie_genre_to_series_genre(old_g, is_exyu=is_exyu)

        if patch:
            supabase_patch_row("catalog_items", sr["id"], patch)
            with mem_lock:
                if "genres" in patch and not has_valid_series_g:
                    fixed_genres[0] += 1
                    print(f"  📺 [GHOSTANA SERIJA POPRAVLJENA] {sr.get('title')} {old_g} -> {patch['genres']}", flush=True)
                else:
                    enriched_tv[0] += 1

    pool = ThreadPoolExecutor(max_workers=20)
    try:
        for start_i in range(0, len(series_rows), 80):
            if time.monotonic() > deadline_ts:
                break
            chunk = series_rows[start_i:start_i + 80]
            futs = [pool.submit(process_series, s) for s in chunk]
            try:
                for fut in as_completed(futs, timeout=40):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                for f in futs:
                    if not f.done():
                        f.cancel()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    flush_audit_log(force=True)
    print(f"  ✓ Popravljeno ghostanih serija: {fixed_genres[0]} | Dopunjeno metapodataka serija: {enriched_tv[0]}.", flush=True)


def promote_missing_author_and_franchise_movies(deadline_ts):
    """Korak 3: Promovira sve autorske (321) i franšizne (8) filmove koji rade u svojim kolekcijama,
    a još nisu aktivni u glavnom catalog_items katalogu."""
    print("3/5 Promocija autorskih i franšiznih filmova u glavni katalog...", flush=True)
    active_movies = fetch_paged_rows("tmdb_id,stream_url", "media_type=eq.movie&is_valid=eq.true", page_size=1000)
    active_tmdbs = {int(r["tmdb_id"]) for r in active_movies if int(r.get("tmdb_id") or 0) > 0}
    active_urls = {str(r["stream_url"]).strip() for r in active_movies if r.get("stream_url")}

    # 1) Franšizni filmovi
    try:
        r_fm = requests.get(
            f"{SUPABASE_URL}/rest/v1/franchise_movies?select=tmdb_id,title,release_year,stream_url,poster_url,backdrop_url,description_hr,rating&order=id.asc&limit=2000",
            headers=SB_HEADERS,
            timeout=(5, 20),
        )
        fm_rows = r_fm.json() if r_fm.status_code == 200 else []
    except Exception:
        fm_rows = []

    promoted_fm = 0
    for fm in fm_rows:
        if time.monotonic() > deadline_ts:
            break
        mid = int(fm.get("tmdb_id") or 0)
        s_url = str(fm.get("stream_url") or "").strip()
        if mid <= 0 or mid in active_tmdbs or not s_url.startswith("http"):
            continue
        det = get_tmdb_movie_details(mid)
        if not det or not verify_stream_url_playable(s_url):
            continue
        rel_y = extract_year_from_text(det.get("release_date") or "") or int(fm.get("release_year") or 0)
        orig_lang = str(det.get("original_language") or "").lower().strip()
        countries = sorted({str(c).upper().strip() for c in (det.get("countries") or []) if c})
        genres = determine_primary_genres(
            det["genre_ids"], det["companies"], det["orig_title"], det["hr_title"], det["overview_hr"],
            None, orig_lang=orig_lang, countries=countries, rel_year=rel_y,
            vote_average=float(det.get("vote_average") or 0.0), has_backdrop=bool(det.get("backdrop_path")),
        )[:3]
        ident_part = s_url.split("/download/", 1)[1].split("/", 1)[0] if "/download/" in s_url else f"franchise-tmdb-{mid}"
        save_aid = f"{ident_part},tmdb-{mid}"
        supabase_upsert(
            "catalog_items",
            [{
                "archive_id": save_aid,
                "tmdb_id": mid,
                "title": det["hr_title"],
                "media_type": "movie",
                "genres": genres,
                "release_year": rel_y,
                "rating": sanitize_tmdb_rating(det),
                "popularity_score": compute_hollywood_popularity_score(det, rel_y, 75),
                "description_hr": det["overview_hr"],
                "poster_url": f"{TMDB_IMG_POSTER}{det['poster_path']}" if det.get("poster_path") else (fm.get("poster_url") or ""),
                "backdrop_url": f"{TMDB_IMG_BACKDROP}{det['backdrop_path']}" if det.get("backdrop_path") else (fm.get("backdrop_url") or ""),
                "stream_url": s_url,
                "is_featured": float(det.get("vote_average") or 0.0) >= 7.8,
                "is_valid": True,
                "tmdb_runtime": int(det.get("runtime") or 0),
                "archive_runtime": 0,
                "original_language": orig_lang,
                "production_countries": countries,
            }],
            "archive_id",
        )
        active_tmdbs.add(mid)
        active_urls.add(s_url)
        promoted_fm += 1
        print(f"  + [FRANŠIZA -> KATALOG] {det['hr_title']} ({rel_y})", flush=True)

    # 2) Autorski filmovi
    try:
        r_am = requests.get(
            f"{SUPABASE_URL}/rest/v1/author_movies?select=id,title,release_year,stream_url,poster_url,description_hr&order=id.asc&limit=3000",
            headers=SB_HEADERS,
            timeout=(5, 20),
        )
        am_rows = r_am.json() if r_am.status_code == 200 else []
    except Exception:
        am_rows = []

    missing_am = [
        am for am in am_rows
        if str(am.get("stream_url") or "").startswith("http")
        and str(am.get("stream_url") or "").strip() not in active_urls
    ]
    promoted_am = [0]

    def promote_one_author_movie(am):
        if time.monotonic() > deadline_ts:
            return
        s_url = str(am.get("stream_url") or "").strip()
        raw_t = str(am.get("title") or "").strip()
        yr = int(am.get("release_year") or 0)
        clean_t, parsed_y = clean_filename_to_title(raw_t)
        target_y = yr or parsed_y
        if not clean_t or len(clean_t) < 2:
            return

        params = {"api_key": TMDB_API_KEY, "query": clean_t, "language": "hr-HR", "include_adult": "false"}
        if target_y > 0:
            params["year"] = target_y
        res = safe_get(f"{TMDB_BASE}/search/movie", params=params, timeout=5)
        hits = (res or {}).get("results") or []
        if not hits and target_y > 0:
            params.pop("year", None)
            res = safe_get(f"{TMDB_BASE}/search/movie", params=params, timeout=5)
            hits = (res or {}).get("results") or []
        if not hits:
            return

        mid = int(hits[0].get("id") or 0)
        if mid <= 0:
            return
        with mem_lock:
            if mid in active_tmdbs or s_url in active_urls:
                return
        det = get_tmdb_movie_details(mid)
        if not det or not verify_stream_url_playable(s_url):
            return

        rel_y = extract_year_from_text(det.get("release_date") or "") or target_y
        orig_lang = str(det.get("original_language") or "").lower().strip()
        countries = sorted({str(c).upper().strip() for c in (det.get("countries") or []) if c})
        genres = determine_primary_genres(
            det["genre_ids"], det["companies"], det["orig_title"], det["hr_title"], det["overview_hr"],
            None, orig_lang=orig_lang, countries=countries, rel_year=rel_y,
            vote_average=float(det.get("vote_average") or 0.0), has_backdrop=bool(det.get("backdrop_path")),
        )[:3]
        ident_part = s_url.split("/download/", 1)[1].split("/", 1)[0] if "/download/" in s_url else f"author-tmdb-{mid}"
        save_aid = f"{ident_part},tmdb-{mid}"
        with mem_lock:
            if mid in active_tmdbs or s_url in active_urls:
                return
            active_tmdbs.add(mid)
            active_urls.add(s_url)

        supabase_upsert(
            "catalog_items",
            [{
                "archive_id": save_aid,
                "tmdb_id": mid,
                "title": det["hr_title"],
                "media_type": "movie",
                "genres": genres,
                "release_year": rel_y,
                "rating": sanitize_tmdb_rating(det),
                "popularity_score": max(2000.0, compute_hollywood_popularity_score(det, rel_y, 75)),
                "description_hr": det["overview_hr"],
                "poster_url": f"{TMDB_IMG_POSTER}{det['poster_path']}" if det.get("poster_path") else (am.get("poster_url") or ""),
                "backdrop_url": f"{TMDB_IMG_BACKDROP}{det['backdrop_path']}" if det.get("backdrop_path") else "",
                "stream_url": s_url,
                "is_featured": float(det.get("vote_average") or 0.0) >= 8.0,
                "is_valid": True,
                "tmdb_runtime": int(det.get("runtime") or 0),
                "archive_runtime": 0,
                "original_language": orig_lang,
                "production_countries": countries,
            }],
            "archive_id",
        )
        with mem_lock:
            promoted_am[0] += 1
        print(f"  + [AUTOR -> KATALOG] {det['hr_title']} ({rel_y})", flush=True)

    pool = ThreadPoolExecutor(max_workers=14)
    try:
        for start_i in range(0, len(missing_am), 35):
            if time.monotonic() > deadline_ts:
                break
            chunk = missing_am[start_i:start_i + 35]
            futs = [pool.submit(promote_one_author_movie, am) for am in chunk]
            try:
                for fut in as_completed(futs, timeout=40):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                for f in futs:
                    if not f.done():
                        f.cancel()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    flush_audit_log(force=True)
    print(f"  ✓ Promovirano u glavni katalog: {promoted_am[0]} autorskih + {promoted_fm} franšiznih filmova.", flush=True)


def match_zero_tmdb_movies(deadline_ts):
    """Korak 4: Pokušava upariti aktivne filmove s tmdb_id=0 (izvan kratkih crtića i 18+) s TMDB-om."""
    print("4/5 Uparivanje starih filmova bez tmdb_id (tmdb_id=0) s TMDB-om...", flush=True)
    zero_rows = fetch_paged_rows(
        "id,archive_id,tmdb_id,title,genres,release_year,description_hr,poster_url,stream_url,archive_runtime",
        "media_type=eq.movie&is_valid=eq.true&or=(tmdb_id.is.null,tmdb_id.lte.0)",
        page_size=1000,
    )
    candidates = []
    for r in zero_rows:
        g_low = {str(g).lower() for g in (r.get("genres") or [])}
        if g_low & {"klasični crtići", "disney kratki crtići", "18+ soft", "18+ hard", "18+"}:
            continue
        candidates.append(r)

    if not candidates:
        print("  ✓ Nema neuparenih filmova izvan kratkih crtića i 18+.", flush=True)
        return

    active_existing = fetch_paged_rows("tmdb_id", "media_type=eq.movie&is_valid=eq.true&tmdb_id=gt.0", page_size=1000)
    existing_active_tmdbs = {int(x["tmdb_id"]) for x in active_existing if int(x.get("tmdb_id") or 0) > 0}

    print(f"  Provjeravam {len(candidates)} filmova bez tmdb_id na TMDB-u...", flush=True)
    matched = [0]

    def try_match_zero(row):
        if time.monotonic() > deadline_ts:
            return
        raw_t = str(row.get("title") or "").strip()
        yr = int(row.get("release_year") or 0)
        clean_t, parsed_y = clean_filename_to_title(raw_t)
        target_y = yr or parsed_y
        if not clean_t or len(clean_t) < 2:
            return

        params = {"api_key": TMDB_API_KEY, "query": clean_t, "language": "hr-HR", "include_adult": "false"}
        if target_y > 0:
            params["year"] = target_y
        res = safe_get(f"{TMDB_BASE}/search/movie", params=params, timeout=5)
        hits = (res or {}).get("results") or []
        if not hits:
            return

        best_hit = hits[0]
        if is_future_release(best_hit.get("release_date") or ""):
            return
        hit_y = extract_year_from_text(best_hit.get("release_date") or "")
        if hit_y > 2026:
            return
        if target_y > 0 and hit_y > 0 and abs(target_y - hit_y) > 1:
            return

        norm_q = normalize_for_exact_title_compare(clean_t)
        norm_h1 = normalize_for_exact_title_compare(best_hit.get("title") or "")
        norm_h2 = normalize_for_exact_title_compare(best_hit.get("original_title") or "")
        if norm_q and norm_q not in (norm_h1, norm_h2):
            return

        mid = int(best_hit.get("id") or 0)
        if mid <= 0:
            return
        with mem_lock:
            if mid in existing_active_tmdbs:
                supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
                print(f"  🧹 [DUPLIKAT UGAŠEN] {raw_t} (tmdb={mid} već aktivan u bazi)", flush=True)
                return
            existing_active_tmdbs.add(mid)
        det = get_tmdb_movie_details(mid)
        if not det:
            return

        orig_lang = str(det.get("original_language") or "").lower().strip()
        countries = sorted({str(c).upper().strip() for c in (det.get("countries") or []) if c})
        rel_y = extract_year_from_text(det.get("release_date") or "") or target_y
        genres = determine_primary_genres(
            det["genre_ids"], det["companies"], det["orig_title"], det["hr_title"], det["overview_hr"],
            None, orig_lang=orig_lang, countries=countries, rel_year=rel_y,
            vote_average=float(det.get("vote_average") or 0.0), has_backdrop=bool(det.get("backdrop_path")),
        )[:3]
        patch = {
            "tmdb_id": mid,
            "title": det["hr_title"],
            "release_year": rel_y,
            "genres": genres,
            "rating": sanitize_tmdb_rating(det),
            "popularity_score": compute_hollywood_popularity_score(det, rel_y, 65),
            "original_language": orig_lang,
            "production_countries": countries,
        }
        if det.get("overview_hr"):
            patch["description_hr"] = det["overview_hr"]
        if det.get("poster_path"):
            patch["poster_url"] = f"{TMDB_IMG_POSTER}{det['poster_path']}"
        if det.get("backdrop_path"):
            patch["backdrop_url"] = f"{TMDB_IMG_BACKDROP}{det['backdrop_path']}"

        supabase_patch_row("catalog_items", row["id"], patch)
        with mem_lock:
            matched[0] += 1
        print(f"  🔗 [TMDB UPAREN] {raw_t} -> {det['hr_title']} (tmdb={mid}, {rel_y})", flush=True)

    pool = ThreadPoolExecutor(max_workers=16)
    try:
        for start_i in range(0, len(candidates), 40):
            if time.monotonic() > deadline_ts:
                break
            chunk = candidates[start_i:start_i + 40]
            futs = [pool.submit(try_match_zero, r) for r in chunk]
            try:
                for fut in as_completed(futs, timeout=40):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                for f in futs:
                    if not f.done():
                        f.cancel()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    flush_audit_log(force=True)
    print(f"  ✓ Novo upareno s TMDB-om: {matched[0]} filmova.", flush=True)


def harmonize_all_incomplete_movies(deadline_ts):
    """Korak 5: Usklađuje SVE preostale filmove s tmdb_id > 0 kojima nedostaje jezik, država,
    priznati žanr ili Vremeplov tag (bez 8.000 limita)."""
    print("5/5 Usklađivanje preostalih filmova (jezik, država, žanrovi, Vremeplov)...", flush=True)
    cols = (
        "id,archive_id,tmdb_id,title,media_type,genres,release_year,rating,"
        "popularity_score,description_hr,poster_url,backdrop_url,stream_url,is_valid,archive_runtime,"
        "original_language,production_countries"
    )
    # Dohvati ciljano sve filmove s tmdb_id > 0 kojima nedostaje original_language ili production_countries
    incomplete_meta = fetch_paged_rows(
        cols,
        "media_type=eq.movie&is_valid=eq.true&tmdb_id=gt.0&or=(original_language.is.null,original_language.eq.,production_countries.is.null,production_countries.eq.%7B%7D)",
        page_size=1000,
    )
    # Dohvati i sve filmove koji već imaju jezik/državu, ali imaju ghostani žanr ili fali Vremeplov (<1970)
    all_with_meta = fetch_paged_rows(
        cols,
        "media_type=eq.movie&is_valid=eq.true&tmdb_id=gt.0&original_language=not.is.null&original_language=neq.",
        page_size=1000,
    )

    seen_ids = set()
    target_movies = []
    for m in incomplete_meta:
        if m["id"] not in seen_ids:
            seen_ids.add(m["id"])
            target_movies.append(m)

    for m in all_with_meta:
        if m["id"] in seen_ids:
            continue
        gs = set(m.get("genres") or [])
        yr = int(m.get("release_year") or 0)
        has_recognized = bool(gs & RECOGNIZED_MOVIE_GENRES)
        has_non_latin_t = bool(NON_LATIN_TITLE_RE.search(str(m.get("title") or "")))
        needs_vremeplov = (1890 <= yr <= 1969) and ("Vremeplov" not in gs) and not (
            gs & {"Klasični crtići", "Disney kratki crtići", "Disney i Pixar klasici", "Animirani filmovi", "Ex-Yu crtići", "18+ Soft", "18+ Hard", "18+"}
        )
        if not has_recognized or needs_vremeplov or has_non_latin_t:
            seen_ids.add(m["id"])
            target_movies.append(m)

    print(f"  Ukupno za obradu u ovom prolazu: {len(target_movies)} filmova.", flush=True)

    stats = {"enriched": 0, "blocked_non_mainstream": 0, "protected_kept": 0}

    def harmonize_movie(row):
        if time.monotonic() > deadline_ts:
            return
        mid = int(row.get("tmdb_id") or 0)
        if mid <= 0:
            return

        aid = str(row.get("archive_id") or "")
        old_genres = list(row.get("genres") or [])
        protected_tags = [g for g in old_genres if str(g).lower() in PROTECTED_GENRE_SET]
        is_author_protected = is_protected_author_item(aid) or any(s in aid.lower() for s in CURATED_CANON_ARCHIVE_SLUGS)
        is_protected = bool(protected_tags) or is_author_protected

        details = get_tmdb_movie_details(mid)
        if not details:
            return

        orig_lang = str(details.get("original_language") or "").lower().strip()
        countries = sorted({str(c).upper().strip() for c in (details.get("countries") or []) if c})
        rel_year = extract_year_from_text(details.get("release_date") or "") or int(row.get("release_year") or 0)
        hr_title = (details.get("hr_title") or "").strip()
        hr_overview = (details.get("overview_hr") or "").strip()

        if not is_protected and not is_allowed_mainstream_production(details):
            patch_blk = {"is_valid": False}
            if orig_lang:
                patch_blk["original_language"] = orig_lang
            if countries:
                patch_blk["production_countries"] = countries
            supabase_patch_row("catalog_items", row["id"], patch_blk)
            with mem_lock:
                stats["blocked_non_mainstream"] += 1
            print(
                f"  ✕ [LEGACY BLOKADA | lang:{orig_lang or '?'} | zemlje:{','.join(countries) or '?'}] "
                f"{row.get('title')} ({rel_year}) [{aid}]",
                flush=True,
            )
            return

        patch = {}
        if orig_lang and str(row.get("original_language") or "").strip().lower() != orig_lang:
            patch["original_language"] = orig_lang
        if countries and sorted(str(c).upper() for c in (row.get("production_countries") or [])) != countries:
            patch["production_countries"] = countries

        new_rating = sanitize_tmdb_rating(details)
        if abs(new_rating - float(row.get("rating") or 0.0)) >= 0.1:
            patch["rating"] = new_rating

        s_url = str(row.get("stream_url") or "")
        q_est = compute_true_quality_score(s_url, duration_mins=int(row.get("archive_runtime") or 0))
        new_pop = compute_hollywood_popularity_score(details, rel_year, q_est)
        if is_author_protected:
            new_pop = max(new_pop, 1800.0 + (float(details.get("vote_average") or 0.0) * 150.0))
        if abs(new_pop - float(row.get("popularity_score") or 0.0)) >= 50.0:
            patch["popularity_score"] = round(new_pop, 2)

        old_poster = str(row.get("poster_url") or "").strip()
        if details.get("poster_path") and (not old_poster or "archive.org/services/img/" in old_poster):
            patch["poster_url"] = f"{TMDB_IMG_POSTER}{details['poster_path']}"
        old_backdrop = str(row.get("backdrop_url") or "").strip()
        if details.get("backdrop_path") and not old_backdrop:
            patch["backdrop_url"] = f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}"

        old_title_str = str(row.get("title") or "").strip()
        if NON_LATIN_TITLE_RE.search(old_title_str):
            latin_title = hr_title if (hr_title and not NON_LATIN_TITLE_RE.search(hr_title)) else (details.get("en_title") or "").strip()
            if latin_title and not NON_LATIN_TITLE_RE.search(latin_title):
                patch["title"] = latin_title
                print(f"  🌐 [LATINIČNI NASLOV] {old_title_str} -> {latin_title}", flush=True)

        old_desc = str(row.get("description_hr") or "").strip()
        if hr_overview and (not old_desc or is_text_untranslated_to_croatian(old_desc)) and not is_text_untranslated_to_croatian(hr_overview):
            patch["description_hr"] = hr_overview

        if not protected_tags:
            computed_genres = determine_primary_genres(
                details["genre_ids"],
                details["companies"],
                details["orig_title"],
                hr_title,
                hr_overview,
                None,
                orig_lang=orig_lang,
                countries=countries,
                rel_year=rel_year,
                vote_average=float(details.get("vote_average") or 0.0),
                has_backdrop=bool(details.get("backdrop_path")),
            )[:3]
            if not computed_genres or computed_genres == ["Koncerti"]:
                computed_genres = ["Drama"]
            if 1890 <= rel_year <= 1969 and "Vremeplov" not in computed_genres and not (
                set(computed_genres) & {"Animirani klasici", "Disney i Pixar klasici", "Animirani filmovi", "Ex-Yu crtići"}
            ):
                dec = resolve_vremeplov_decade(rel_year)
                computed_genres = ["Vremeplov", dec] + [g for g in computed_genres if g not in {"Vremeplov", dec}][:1]

            if computed_genres and computed_genres != old_genres:
                patch["genres"] = computed_genres
        else:
            with mem_lock:
                stats["protected_kept"] += 1

        if patch:
            supabase_patch_row("catalog_items", row["id"], patch)
            with mem_lock:
                stats["enriched"] += 1

    pool = ThreadPoolExecutor(max_workers=22)
    try:
        for start_i in range(0, len(target_movies), 80):
            if time.monotonic() > deadline_ts:
                print("  ⏱ Dostignut vremenski limit — uredno spremam i završavam...", flush=True)
                break
            chunk = target_movies[start_i:start_i + 80]
            futs = [pool.submit(harmonize_movie, r) for r in chunk]
            try:
                for fut in as_completed(futs, timeout=45):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                for f in futs:
                    if not f.done():
                        f.cancel()
            if (start_i // 80 + 1) % 5 == 0:
                flush_audit_log(force=True)
                print(
                    f"  ... Obrada {min(start_i + 80, len(target_movies))}/{len(target_movies)} | "
                    f"Usklađeno: {stats['enriched']}, blokirano starih ne-mainstream: {stats['blocked_non_mainstream']}...",
                    flush=True,
                )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    flush_audit_log(force=True)
    print(
        f"  ✓ Filmovi usklađeni: {stats['enriched']} | Zaštićeni očuvani: {stats['protected_kept']} | "
        f"Ne-mainstream blokirani: {stats['blocked_non_mainstream']}.",
        flush=True,
    )


def run_harmonize_legacy_catalog():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_DURATION_SECONDS
    print("=== [HARMONIZE LEGACY CATALOG v4] Potpuna harmonizacija cijelog kataloga (filmovi, serije, streamovi, autori) ===", flush=True)
    if not verify_archive_org_available(max_rounds=3, pause_between_rounds=12.0):
        return

    # Poseban popravak: Song Of The South (4K) iz koncerata u Disney filmove (tmdb_id=12312)
    try:
        r_sots = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,media_type,tmdb_id&archive_id=eq.Songofthesouth4K",
            headers=SB_HEADERS,
            timeout=(5, 15),
        )
        if r_sots.status_code == 200:
            for item in (r_sots.json() or []):
                if item.get("media_type") != "movie" or int(item.get("tmdb_id") or 0) != 12312:
                    det_sots = get_tmdb_movie_details(12312)
                    supabase_patch_row(
                        "catalog_items",
                        item["id"],
                        {
                            "media_type": "movie",
                            "tmdb_id": 12312,
                            "title": (det_sots or {}).get("hr_title") or "Pjesma s juga",
                            "release_year": 1946,
                            "genres": ["Animirani klasici", "Disney i Pixar klasici"],
                            "original_language": "en",
                            "production_countries": ["US"],
                            "description_hr": (det_sots or {}).get("overview_hr") or "",
                            "poster_url": f"{TMDB_IMG_POSTER}{det_sots['poster_path']}" if (det_sots or {}).get("poster_path") else "",
                            "is_valid": True,
                        },
                    )
                    print("  ↺ [ISPRAVAK] Song Of The South (4K) premješten iz koncerata u Disney filmove.", flush=True)
    except Exception:
        pass

    # Popravak sintetičkog ID-a 841001 za Dina: Alternative Edition Redux (Spicediver) -> pravi tmdb_id=841
    try:
        r_dune = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,archive_id,tmdb_id,is_valid&archive_id=ilike.*dune-1984-alternative-edition-redux*",
            headers=SB_HEADERS,
            timeout=(5, 15),
        )
        if r_dune.status_code == 200:
            det_dune = get_tmdb_movie_details(841)
            for item in (r_dune.json() or []):
                supabase_patch_row(
                    "catalog_items",
                    item["id"],
                    {
                        "tmdb_id": 841,
                        "title": "Dina: Alternative Edition Redux (Spicediver)",
                        "release_year": 1984,
                        "genres": ["Sci-Fi klasici", "Akcija i avantura"],
                        "original_language": "en",
                        "production_countries": ["US"],
                        "description_hr": (det_dune or {}).get("overview_hr") or "",
                        "poster_url": f"{TMDB_IMG_POSTER}{det_dune['poster_path']}" if (det_dune or {}).get("poster_path") else "",
                        "is_valid": True,
                    },
                )
                print("  ↺ [ISPRAVAK] Dina: Alternative Edition Redux vraćena pod tmdb_id=841.", flush=True)
    except Exception:
        pass

    # Prebacivanje Eine Armee Gretchen (Ona Vragovi SS-a) u 18+ Soft i povrat kultnih klasika / crtića
    canon_restore_slugs = [
        "hausu-1977-obayashi",
        "aelita-queen-of-mars-1924",
        "storm-over-asia-1928",
        "the-house-on-trubnaya-1928",
        "zvenigora.-1928",
        "about-dry-grasses-ceylan",
        "max-and-ruby-dvd-collection",
        "vintage-vhs-scamper-the-penguin",
        "vintage-vhs-aladdin-and-his-magic-lamp",
        "the.-monkey.-king.-conquers.-the.-demon.-1985",
    ]
    for slug in canon_restore_slugs:
        try:
            r_c = requests.get(
                f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,archive_id,is_valid&archive_id=ilike.*{slug}*",
                headers=SB_HEADERS,
                timeout=(5, 15),
            )
            if r_c.status_code == 200:
                for it in (r_c.json() or []):
                    if not it.get("is_valid", True):
                        supabase_patch_row("catalog_items", it["id"], {"is_valid": True})
                        print(f"  ↺ [VRAĆEN KLASIK/CRTIĆ] {it.get('archive_id')}", flush=True)
        except Exception:
            pass

    try:
        r_gretchen = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,title&tmdb_id=eq.86493",
            headers=SB_HEADERS,
            timeout=(5, 15),
        )
        if r_gretchen.status_code == 200:
            for it in (r_gretchen.json() or []):
                supabase_patch_row("catalog_items", it["id"], {"genres": ["18+ Soft", "Ratni"], "is_valid": True})
                print(f"  ↺ [PREBAČENO U 18+ SOFT] {it.get('title')}", flush=True)
    except Exception:
        pass

    # Vraćanje Conan the Adventurer (1992 i 1997) u serije
    for conan_tv_id in (13885, 13260):
        try:
            r_con = requests.get(
                f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,title,is_valid&tmdb_id=eq.{conan_tv_id}&media_type=eq.series",
                headers=SB_HEADERS,
                timeout=(5, 15),
            )
            if r_con.status_code == 200:
                for it in (r_con.json() or []):
                    if not it.get("is_valid", True):
                        supabase_patch_row("catalog_items", it["id"], {"is_valid": True, "genres": ["Animirane serije" if conan_tv_id == 13885 else "Avanturističke serije"]})
                        print(f"  ↺ [VRAĆENA SERIJA] {it.get('title')} (tmdb={conan_tv_id})", flush=True)
        except Exception:
            pass

    # Trajno brisanje starog sintetičkog ID-a 841001/841002 (Jasoosni) iz franchise_movies i gašenje u catalog_items
    try:
        requests.delete(
            f"{SUPABASE_URL}/rest/v1/franchise_movies?tmdb_id=in.(841001,841002)",
            headers=SB_HEADERS,
            timeout=(5, 15),
        )
        r_jas = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,title,is_valid&tmdb_id=eq.841001",
            headers=SB_HEADERS,
            timeout=(5, 15),
        )
        if r_jas.status_code == 200:
            for it in (r_jas.json() or []):
                if it.get("is_valid", True):
                    supabase_patch_row("catalog_items", it["id"], {"is_valid": False})
                    print(f"  ✕ [UGAŠEN STARI 841001] {it.get('title')}", flush=True)
    except Exception:
        pass

    # Gašenje ne-filmskih stavki i pogrešno uparenih filmografija iz prethodnog koraka 1/5
    try:
        r_bad = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,archive_id,title,stream_url,tmdb_id&media_type=eq.movie&is_valid=eq.true&or=("
            "title.ilike.Filmography:*,"
            "archive_id.ilike.youtube-*,"
            "archive_id.ilike.yt-*,"
            "archive_id.ilike.Europython_*,"
            "archive_id.ilike.xvideos-*,"
            "archive_id.ilike.506-emmanuelle-in-america,"
            "archive_id.ilike.crtbqc-le_rendez-vous*,"
            "archive_id.ilike.b-1-t-00_202409"
            ")",
            headers=SB_HEADERS,
            timeout=(5, 15),
        )
        if r_bad.status_code == 200:
            for it in (r_bad.json() or []):
                supabase_patch_row("catalog_items", it["id"], {"is_valid": False})
                print(f"  ✕ [UGAŠEN NE-FILM / PAKET] {it.get('title')} [{it.get('archive_id')}]", flush=True)
    except Exception:
        pass

    repair_missing_stream_urls(deadline_ts)
    if time.monotonic() < deadline_ts:
        fix_ghosted_series_and_enrich_tv(deadline_ts)
    if time.monotonic() < deadline_ts:
        promote_missing_author_and_franchise_movies(deadline_ts)
    if time.monotonic() < deadline_ts:
        match_zero_tmdb_movies(deadline_ts)
    if time.monotonic() < deadline_ts:
        harmonize_all_incomplete_movies(deadline_ts)

    flush_audit_log(force=True)
    elapsed = (time.monotonic() - start_ts) / 60.0
    print(f"=== [HARMONIZE LEGACY CATALOG v4] Završeno za {elapsed:.1f} min! ===", flush=True)


if __name__ == "__main__":
    run_harmonize_legacy_catalog()
    flush_audit_log(force=True)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
