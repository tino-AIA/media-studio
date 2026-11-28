import os
import random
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

import sync_common as sc
from sync_common import (
    TMDB_API_KEY,
    TMDB_BASE,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    clean_filename_to_title,
    compute_aspect_tier,
    contains_blocked_regional_or_arabic,
    contains_hentai_or_adult,
    determine_primary_genres,
    extract_year_from_text,
    fetch_existing_catalog_state,
    get_archive_item_details,
    get_tmdb_movie_details,
    has_multiple_tmdb_versions,
    has_sequel_number_mismatch,
    is_foreign_dub_without_english,
    is_future_release,
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    pick_best_video_file,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)

mem_lock = threading.RLock()


def _create_fresh_http_session():
    sess = requests.Session()
    adp = requests.adapters.HTTPAdapter(pool_connections=24, pool_maxsize=24, max_retries=0)
    sess.mount("https://", adp)
    sess.mount("http://", adp)
    if hasattr(sc, "session"):
        sc.session = sess
    return sess


_HTTP_SESSION = _create_fresh_http_session()

MAX_MINE_DURATION_SECONDS = 36 * 60
MIN_MOVIE_YEAR = 1970
MAX_MOVIE_YEAR = 2026
MIN_HD_FILE_SIZE_MB = 420
MIN_ITEM_SIZE_BYTES = 500_000_000  # 500 MB u Archive.org indeksu

# (kolekcija, max_stranica_za_pretragu) prilagođeno stvarnoj veličini svake grane
DEEP_HD_TARGET_COLLECTIONS = [
    ("opensource_movies", 65),
    ("additional_collections_video", 65),
    ("community_media", 65),
    ("moviesandfilms", 40),
    ("feature_films", 30),
    ("feature_films_unsorted", 25),
    ("dvdtray", 20),
    ("dvdtray_inbox", 15),
    ("vhsvault", 30),
    ("vhsmovies", 15),
    ("anime_miscellaneous", 25),
    ("colorized-movies", 10),
    ("SciFi_Horror", 10),
    ("Comedy_Films", 12),
    ("film_scifi", 8),
    ("TheVideoCellarCollection", 5),
    ("feature_films_picfixer", 6),
    ("laserdiscs", 8),
]

# Tehnički upiti + čisti upiti bez ključnih riječi (samo po veličini datoteke >= 650 MB i MP4/MKV formatu)
HD_TECHNICAL_CLAUSES = [
    "",  # Bez ikakve ključne riječi: hvata filmove gdje je naslov skriven isključivo u imenu .mp4/.mkv datoteke!
    '(1080p OR 2160p OR 4k OR BluRay OR BDRip OR BRRip)',
    '(WEB-DL OR WEBRip OR HDRip OR x265 OR HEVC OR REMUX)',
    '(x264 OR H264 OR AAC5.1 OR DTS OR TrueHD OR Atmos)',
    '(Criterion OR Arrow OR Eureka OR "Kino Lorber" OR Imprint OR Radiance)',
    '("Cinema Guild" OR "Disk Kino" OR BFI OR "Vinegar Syndrome" OR "Shout Factory" OR Indicator)',
    '(Carlotta OR Capricci OR "Second Sight" OR "Twilight Time" OR "Film Movement" OR Koch)',
    '(Umbrella OR Severin OR "Blue Underground" OR Mondo OR "88 Films" OR "101 Films")',
    '(2020 OR 2021 OR 2022 OR 2023 OR 2024 OR 2025 OR 2026)',
    '(2010 OR 2011 OR 2012 OR 2013 OR 2014 OR 2015 OR 2016 OR 2017 OR 2018 OR 2019)',
    '(2000 OR 2001 OR 2002 OR 2003 OR 2004 OR 2005 OR 2006 OR 2007 OR 2008 OR 2009)',
    '(1990 OR 1991 OR 1992 OR 1993 OR 1994 OR 1995 OR 1996 OR 1997 OR 1998 OR 1999)',
    '(1980 OR 1981 OR 1982 OR 1983 OR 1984 OR 1985 OR 1986 OR 1987 OR 1988 OR 1989)',
    '(1970 OR 1971 OR 1972 OR 1973 OR 1974 OR 1975 OR 1976 OR 1977 OR 1978 OR 1979)',
]

IMDB_ID_RE = re.compile(r"\b(tt\d{7,8})\b", re.IGNORECASE)
EPISODE_MARKER_RE = re.compile(
    r"(?i)(?:\b\d{1,2}x(?!264\b|265\b|480\b|540\b|576\b|720\b|1080\b)\d{2,3}\b|\bs\d{1,2}e\d{1,3}\b|\bseason\s*\d+\b|\bepisode\s*\d+\b)"
)
PART2_ONLY_RE = re.compile(r"(?i)(?:^|[\s._(\[-])(?:part|pt|disc|disk|cd|side)[\s._-]*([2-9])\b")
PART1_MARKER_RE = re.compile(r"(?i)(?:^|[\s._(\[-])(?:part|pt|disc|disk|cd|side)[\s._-]*1\b")
JUNK_NOISE_RE = re.compile(
    r"(?i)(?:\b(?:trailer|sample|teaser|camrip|telesync|featurette|parody|rifftrax|"
    r"commentary|walkthrough|longplay|gameplay|playthrough|speedrun|olympic|championship|"
    r"tournament|sermon|church|prayer|lecture|course|podcast|vlog|karaoke|concert|live\s+at)\b|"
    r"making[\s._-]+of|behind[\s._-]+the[\s._-]+scenes)"
)
GENERIC_STEM_RE = re.compile(
    r"(?i)^(?:img|vid|mov|dsc|dcim|title|dvd[\s._-]*video|video|screen[\s._-]*recording|"
    r"snapsave|rumble|original|m4v\d+|nveexport|[a-z]\d+[\s._-]*t\d+|\d+[\s._-]*\d+|"
    r"[0-9a-f]{12,}|[a-z0-9]{10,}|movie|film|output|final|encode)$"
)

_REJECTED_BUFFER = []


def direct_json_get(url, params=None, timeout=(2.5, 4)):
    try:
        r = _HTTP_SESSION.get(
            url,
            params=params,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            timeout=timeout,
        )
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


def flush_rejected(force=False):
    batch = []
    with mem_lock:
        if len(_REJECTED_BUFFER) >= 80 or (force and _REJECTED_BUFFER):
            batch = list(_REJECTED_BUFFER)
            _REJECTED_BUFFER.clear()
    if batch:
        try:
            supabase_upsert("catalog_items", batch, "archive_id")
        except Exception:
            pass


def mark_rejected(ident, title, year, existing_archive_ids):
    if not ident or ident.startswith("http"):
        return
    with mem_lock:
        if ident in existing_archive_ids:
            return
        existing_archive_ids.add(ident)
        _REJECTED_BUFFER.append({
            "archive_id": ident,
            "tmdb_id": 0,
            "title": str(title or ident)[:180],
            "media_type": "movie",
            "genres": [],
            "release_year": int(year or 0),
            "rating": 0.0,
            "popularity_score": -1000.0,
            "description_hr": "",
            "poster_url": "",
            "backdrop_url": "",
            "stream_url": "",
            "is_featured": False,
            "is_valid": False,
            "tmdb_runtime": 0,
            "archive_runtime": 0,
        })
    flush_rejected(force=False)


def lookup_tmdb_by_imdb_id(imdb_id):
    if not imdb_id:
        return None
    res = direct_json_get(
        f"{TMDB_BASE}/find/{imdb_id.lower()}",
        params={"api_key": TMDB_API_KEY, "external_source": "imdb_id", "language": "hr-HR"},
    )
    hits = (res or {}).get("movie_results") or []
    return hits[0] if hits else None


def search_tmdb_by_filename_title(title_candidates, parsed_y):
    cand_norms = {normalize_for_exact_title_compare(c) for c in title_candidates if c}
    cand_norms.discard("")

    for q in title_candidates[:3]:
        for lang in ("en-US", "hr-HR"):
            params = {
                "api_key": TMDB_API_KEY,
                "query": q,
                "language": lang,
                "include_adult": "false",
            }
            if parsed_y > 0:
                params["year"] = parsed_y
            data = direct_json_get(f"{TMDB_BASE}/search/movie", params=params)
            results = (data or {}).get("results") or []
            if not results and parsed_y > 0:
                params.pop("year", None)
                data = direct_json_get(f"{TMDB_BASE}/search/movie", params=params)
                results = (data or {}).get("results") or []

            best = None
            best_score = None
            for hit in results[:6]:
                if is_future_release(hit.get("release_date") or ""):
                    continue
                h_orig = hit.get("original_title") or ""
                h_hr = hit.get("title") or ""
                if has_sequel_number_mismatch([h_orig, h_hr], *title_candidates):
                    continue
                hy = extract_year_from_text(hit.get("release_date") or "")
                if parsed_y > 0 and hy > 0 and abs(hy - parsed_y) > 2:
                    continue
                n1 = normalize_for_exact_title_compare(h_orig)
                n2 = normalize_for_exact_title_compare(h_hr)
                exact = 1 if (cand_norms and (n1 in cand_norms or n2 in cand_norms)) else 0
                votes = int(hit.get("vote_count") or 0)
                if exact == 0 and votes < 20:
                    continue
                ydiff = abs(hy - parsed_y) if (parsed_y > 0 and hy > 0) else 1
                score = (exact, 1 if votes >= 15 else 0, -ydiff, votes, float(hit.get("popularity") or 0.0))
                if best_score is None or score > best_score:
                    best_score = score
                    best = hit
            if best is not None:
                return best
    return None


def extract_hidden_movie_candidates(ident, doc, videos, arch_md):
    meta_blob = " ".join(
        str(x) for x in [
            ident,
            doc.get("title"),
            doc.get("description"),
            doc.get("subject"),
            arch_md.get("title"),
            arch_md.get("description"),
            arch_md.get("external-identifier"),
        ] if x
    )
    imdb_match = IMDB_ID_RE.search(meta_blob)
    imdb_id = imdb_match.group(1).lower() if imdb_match else ""

    title_candidates = []
    detected_year = 0

    sorted_vids = sorted(videos, key=lambda v: float(v.get("size_mb") or 0), reverse=True)
    for v in sorted_vids[:3]:
        fn = unquote(str(v.get("filename") or ""))
        parts = [p for p in fn.split("/") if p]
        for part in reversed(parts):
            stem = os.path.splitext(part)[0]
            if GENERIC_STEM_RE.match(stem):
                continue
            cleaned, y = clean_filename_to_title(stem, fallback_to_stem=False)
            if cleaned and len(cleaned) >= 2 and not GENERIC_STEM_RE.match(cleaned):
                if cleaned.lower() not in {t.lower() for t in title_candidates}:
                    title_candidates.append(cleaned)
                if not detected_year and y:
                    detected_year = y

    raw_title = arch_md.get("title") or doc.get("title") or ""
    if isinstance(raw_title, list):
        raw_title = raw_title[0]
    for fallback_src in (str(raw_title), ident.replace("-", " ").replace("_", " ")):
        cleaned, y = clean_filename_to_title(fallback_src, fallback_to_stem=False)
        if cleaned and len(cleaned) >= 3 and not GENERIC_STEM_RE.match(cleaned):
            if cleaned.lower() not in {t.lower() for t in title_candidates}:
                title_candidates.append(cleaned)
            if not detected_year and y:
                detected_year = y

    if not detected_year:
        detected_year = extract_year_from_text(str(arch_md.get("year") or doc.get("year") or ""))

    return imdb_id, title_candidates, detected_year


def mine_hidden_hd_movies():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_MINE_DURATION_SECONDS
    print("=== [DEEP HD MINER] Rudarenje skrivenih 1080p/4K/BluRay filmova (> 500 MB) po tehničkim oznakama ===", flush=True)

    existing_archive_ids, seen_tmdb_ids, seen_title_years, all_movie_rows = fetch_existing_catalog_state("movie")
    tmdb_counts = {}
    tmdb_has_mp4 = {}
    tmdb_best_tier = {}
    for r in all_movie_rows:
        if not r.get("is_valid", True):
            continue
        mid = int(r.get("tmdb_id") or 0)
        if mid > 0:
            tmdb_counts[mid] = tmdb_counts.get(mid, 0) + 1
            s_url = str(r.get("stream_url") or "")
            if s_url.lower().split("?")[0].endswith((".mp4", ".m4v")):
                tmdb_has_mp4[mid] = True
            t_val = compute_aspect_tier(f"{r.get('archive_id') or ''} {s_url} {r.get('title') or ''}")
            if t_val > tmdb_best_tier.get(mid, -1):
                tmdb_best_tier[mid] = t_val

    print(f"  Trenutno u katalogu: {len(seen_tmdb_ids)} filmova ({sum(tmdb_counts.values())} verzija).", flush=True)

    tasks = []
    sort_modes = ["downloads desc", "addeddate desc", "reviewdate desc", "title asc", "title desc"]
    for col, max_pages in DEEP_HD_TARGET_COLLECTIONS:
        for clause in HD_TECHNICAL_CLAUSES:
            size_floor = 650_000_000 if not clause else MIN_ITEM_SIZE_BYTES
            clause_part = f"AND {clause} " if clause else ""
            q = (
                f'mediatype:movies AND collection:{col} '
                f'AND format:("MPEG4" OR "Matroska") '
                f'AND item_size:[{size_floor} TO *] '
                f'{clause_part}'
                f'AND -subject:trailer AND -subject:news AND -subject:"video games" AND -subject:television'
            )
            for s_mode in random.sample(sort_modes, k=3):
                p_lim = max_pages if s_mode == "downloads desc" else max(4, max_pages // 2)
                tasks.append((q, s_mode, random.randint(1, p_lim), 100))

    random.shuffle(tasks)
    tasks = tasks[:420]

    candidate_docs = {}

    def fetch_hd_docs(t):
        if time.monotonic() > deadline_ts:
            return []
        q, sort_by, page, rows = t
        data = direct_json_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": q,
                "fl[]": ["identifier", "title", "year", "downloads", "description", "subject"],
                "sort[]": sort_by,
                "rows": rows,
                "page": page,
                "output": "json",
            },
        )
        return (data or {}).get("response", {}).get("docs") or []

    print(f"1/2 Skeniranje {len(tasks)} HD/4K/BluRay indeksnih upita (>= 500 MB)...", flush=True)
    with ThreadPoolExecutor(max_workers=6) as pool:
        for docs in pool.map(fetch_hd_docs, tasks):
            for doc in docs:
                ident = (doc.get("identifier") or "").strip()
                if not ident or ident in existing_archive_ids or ident in candidate_docs:
                    continue
                if ident.lower().startswith(("youtube-", "yt-")):
                    continue
                blob = f"{ident} {doc.get('title') or ''} {doc.get('subject') or ''}"
                if EPISODE_MARKER_RE.search(blob) or JUNK_NOISE_RE.search(blob):
                    mark_rejected(ident, doc.get("title") or ident, 0, existing_archive_ids)
                    continue
                if contains_hentai_or_adult(ident, blob) or contains_blocked_regional_or_arabic(ident, blob):
                    mark_rejected(ident, doc.get("title") or ident, 0, existing_archive_ids)
                    continue
                candidate_docs[ident] = doc

    flush_rejected(force=True)
    cand_list = sorted(
        candidate_docs.values(),
        key=lambda d: float(d.get("downloads") or 0),
        reverse=True,
    )[:4500]

    print(f"2/2 Dubinska inspekcija metapodataka i datoteka za {len(cand_list)} HD/4K kandidata (paketi po 12)...", flush=True)

    added_count = [0]

    def inspect_hd_candidate(doc):
        if time.monotonic() > deadline_ts:
            return
        ident = doc.get("identifier") or ""
        raw_title = doc.get("title") or ident
        if isinstance(raw_title, list):
            raw_title = raw_title[0]

        videos, arch_md = get_archive_item_details(ident, min_size_mb=MIN_HD_FILE_SIZE_MB, allow_mkv=True)
        if not videos:
            mark_rejected(ident, raw_title, 0, existing_archive_ids)
            return

        ep_hits = sum(1 for v in videos if EPISODE_MARKER_RE.search(v.get("filename") or ""))
        stems = {os.path.splitext(os.path.basename(v.get("filename") or ""))[0].lower() for v in videos}
        if ep_hits >= 2 or len(stems) > 4:
            mark_rejected(ident, raw_title, 0, existing_archive_ids)
            return

        part1_videos = [v for v in videos if PART1_MARKER_RE.search(v.get("filename") or "")]
        if part1_videos:
            best = pick_best_video_file(part1_videos)
        else:
            non_part2 = [v for v in videos if not PART2_ONLY_RE.search(v.get("filename") or "")]
            if not non_part2:
                mark_rejected(ident, raw_title, 0, existing_archive_ids)
                return
            best = pick_best_video_file(non_part2)

        if JUNK_NOISE_RE.search(best["filename"]):
            mark_rejected(ident, raw_title, 0, existing_archive_ids)
            return

        imdb_id, title_candidates, parsed_y = extract_hidden_movie_candidates(ident, doc, videos, arch_md)
        if not imdb_id and not title_candidates:
            mark_rejected(ident, raw_title, parsed_y, existing_archive_ids)
            return

        chosen_hit = lookup_tmdb_by_imdb_id(imdb_id) if imdb_id else None
        match_via = f"IMDb:{imdb_id}" if chosen_hit else "FILENAME/TMDB"
        if chosen_hit is None and title_candidates:
            chosen_hit = search_tmdb_by_filename_title(title_candidates, parsed_y)

        if chosen_hit is None:
            mark_rejected(ident, title_candidates[0] if title_candidates else raw_title, parsed_y, existing_archive_ids)
            return

        mid = int(chosen_hit["id"])
        is_mp4_only = best["filename"].lower().endswith((".mp4", ".m4v"))
        tier = max(best.get("aspect_tier", 1), compute_aspect_tier(f"{ident} {best['filename']}"))

        with mem_lock:
            cnt_now = tmdb_counts.get(mid, 0)
            if cnt_now >= 1:
                needs_mp4_fb = is_mp4_only and not tmdb_has_mp4.get(mid, False)
                upgrades_tier = tier > tmdb_best_tier.get(mid, 1)
                if cnt_now >= 2 or (not needs_mp4_fb and not upgrades_tier):
                    return

        details = get_tmdb_movie_details(mid)
        if not details or not details.get("poster_path"):
            mark_rejected(ident, raw_title, parsed_y, existing_archive_ids)
            return

        rel_year = extract_year_from_text(details.get("release_date") or "") or parsed_y
        if 0 < rel_year < MIN_MOVIE_YEAR:
            mark_rejected(ident, raw_title, rel_year, existing_archive_ids)
            return

        tmdb_rt = int(details.get("runtime") or 0)
        arch_rt = int(best.get("duration_mins") or 0)
        if tmdb_rt >= 65 and arch_rt > 0:
            if not (int(tmdb_rt * 0.72) <= arch_rt <= int(tmdb_rt * 1.30)):
                mark_rejected(ident, raw_title, rel_year, existing_archive_ids)
                return
        elif 0 < arch_rt < 50:
            mark_rejected(ident, raw_title, rel_year, existing_archive_ids)
            return

        expected_titles = list({details["orig_title"], details["hr_title"], details.get("en_title", "")} | set(title_candidates))
        if not imdb_id:
            if has_sequel_number_mismatch(expected_titles, ident, best["filename"], str(raw_title)):
                mark_rejected(ident, raw_title, rel_year, existing_archive_ids)
                return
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
                mark_rejected(ident, raw_title, rel_year, existing_archive_ids)
                return

        if is_foreign_dub_without_english(arch_md, ident, best["filename"], details.get("original_language", "")):
            mark_rejected(ident, raw_title, rel_year, existing_archive_ids)
            return

        if not verify_stream_url_playable(best["stream_url"]):
            mark_rejected(ident, raw_title, rel_year, existing_archive_ids)
            return

        norm_t = normalize_for_exact_title_compare(details["hr_title"])
        ty_key = (norm_t, rel_year)
        with mem_lock:
            if ident in existing_archive_ids:
                return
            cnt_now = tmdb_counts.get(mid, 0)
            if cnt_now == 0 and norm_t and ty_key in seen_title_years:
                return
            if cnt_now >= 1:
                needs_mp4_fb = is_mp4_only and not tmdb_has_mp4.get(mid, False)
                upgrades_tier = tier > tmdb_best_tier.get(mid, 1)
                if cnt_now >= 2 or (not needs_mp4_fb and not upgrades_tier):
                    return
            existing_archive_ids.add(ident)
            seen_tmdb_ids.add(mid)
            tmdb_counts[mid] = cnt_now + 1
            if is_mp4_only:
                tmdb_has_mp4[mid] = True
            if tier > tmdb_best_tier.get(mid, -1):
                tmdb_best_tier[mid] = tier
            if norm_t:
                seen_title_years.add(ty_key)

        genres = determine_primary_genres(
            details["genre_ids"],
            details["companies"],
            details["orig_title"],
            details["hr_title"],
            details["overview_hr"],
            None,
        )[:3]

        pop_score = max(float(details["popularity"]) * 100.0, 2500.0) + (rel_year * 2) + (400.0 if tier == 2 else 0.0)

        rows = [{
            "archive_id": ident,
            "tmdb_id": mid,
            "title": details["hr_title"],
            "media_type": "movie",
            "genres": genres,
            "release_year": rel_year,
            "rating": round(details["vote_average"], 1),
            "popularity_score": pop_score,
            "description_hr": details["overview_hr"],
            "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
            "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
            "stream_url": best["stream_url"],
            "is_featured": details["vote_average"] >= 7.8 and 16 not in details["genre_ids"],
            "is_valid": True,
            "tmdb_runtime": tmdb_rt,
            "archive_runtime": arch_rt,
        }]

        if not is_mp4_only:
            mp4_alt = pick_best_mp4_alternative(videos, exclude_url=best["stream_url"])
            if mp4_alt and mp4_alt.get("stream_url") and f"{ident},mp4" not in existing_archive_ids:
                with mem_lock:
                    existing_archive_ids.add(f"{ident},mp4")
                    tmdb_has_mp4[mid] = True
                rows.append({
                    "archive_id": f"{ident},mp4",
                    "tmdb_id": mid,
                    "title": details["hr_title"],
                    "media_type": "movie",
                    "genres": genres,
                    "release_year": rel_year,
                    "rating": round(details["vote_average"], 1),
                    "popularity_score": pop_score - 150.0,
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
        with mem_lock:
            added_count[0] += 1
        print(
            f"  + [HD {int(best['size_mb'])}MB | {match_via}] {details['hr_title']} ({rel_year}) "
            f"[{os.path.basename(best['filename'])}] -> {', '.join(genres)}",
            flush=True,
        )

    pool = ThreadPoolExecutor(max_workers=6)
    try:
        for start_i in range(0, len(cand_list), 12):
            if time.monotonic() > deadline_ts:
                break
            chunk = cand_list[start_i:start_i + 12]
            futs = [pool.submit(inspect_hd_candidate, d) for d in chunk]
            try:
                for fut in as_completed(futs, timeout=min(30, max(2.0, deadline_ts - time.monotonic()))):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                for f in futs:
                    f.cancel()
            flush_rejected(force=True)
            if (start_i // 12 + 1) % 10 == 0:
                print(
                    f"  ... Obrađeno {min(start_i + 12, len(cand_list))}/{len(cand_list)} kandidata "
                    f"(pronađeno skrivenih HD filmova: {added_count[0]})...",
                    flush=True,
                )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    flush_rejected(force=True)
    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [DEEP HD MINER] Završeno za {elapsed:.1f} min! "
        f"Pronađeno i dodano {added_count[0]} skrivenih HD/4K filmova (ukupno u bazi: {len(seen_tmdb_ids)}). ===",
        flush=True,
    )


if __name__ == "__main__":
    mine_hidden_hd_movies()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
