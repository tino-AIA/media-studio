import json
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

socket.setdefaulttimeout(18)

_ORIG_SESSION_REQUEST = requests.Session.request
_ORIG_API_REQUEST = requests.api.request


def _enforced_timeout_request(self, method, url, *args, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (5, 25)
        return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)
    t = kwargs.get("timeout")
    if t is None:
        kwargs["timeout"] = (5, 14)
    return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)


def _enforced_api_request(method, url, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (5, 25)
        return _ORIG_API_REQUEST(method, url, *args, **kwargs)
    t = kwargs.get("timeout")
    if t is None:
        kwargs["timeout"] = (5, 14)
    return _ORIG_API_REQUEST(method, url, **kwargs)


requests.Session.request = _enforced_timeout_request
requests.api.request = _enforced_api_request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sync_common as sc
from sync_common import (
    is_archive_outage_active,
    verify_archive_org_available,
    PRO_WRESTLING_AND_PPV_RE,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_API_KEY,
    TMDB_BASE,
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
    is_future_release,
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    pick_best_video_file,
    probe_video_container_title,
    sanitize_tmdb_rating,
    supabase_deactivate_archive_id,
    supabase_upsert,
    translate_to_croatian,
    validate_movie_match,
    verify_stream_url_playable,
)
from mine_hidden_hd_movies import (
    ABSOLUTE_MIN_CLASSIC_YEAR,
    BLOCKED_LGBT_RE,
    DOCTOR_WHO_RE,
    EPISODE_MARKER_RE,
    JUNK_NOISE_RE,
    MAX_FILES_PER_MULTI_ITEM,
    MAX_MOVIE_YEAR,
    MAX_VERSIONS_PER_MOVIE,
    MIN_MOVIE_YEAR,
    MULTI_PACKAGE_HINT_RE,
    NARRATIVE_GENRE_IDS,
    choose_streamable_video_file,
    classify_concert_route,
    extract_candidates_for_file,
    group_multi_movie_files,
    has_non_original_dub_audio,
    is_allowed_east_asian_movie,
    is_pre_1970_cinema_classic_or_blockbuster,
    lookup_tmdb_by_imdb_id,
    search_tmdb_by_filename_title,
    sync_discovered_uploaders_to_supabase,
)
from mine_adult_hd_movies import (
    is_verified_non_tmdb_xxx,
    lookup_tmdb_adult_by_imdb,
    resolve_adult_genres,
    search_tmdb_adult_movie,
)

SITE_PREFIX_RE = re.compile(r"(?i)^(?:sanet\.st|www\.[a-z0-9\-]+\.[a-z]{2,4})[\s._-]+")
ADULT_HARD_HINT_RE = re.compile(
    r"(?i)(?:\b(?:xxx|porn|porno|erotic|erotica|softcore|soft[\s._-]*core|adult[\s._-]*vhs|adultfilm|pinku|sexploitation|playboy|penthouse|hustler|vivamax|emmanuelle)\b)"
)

NON_CONCERT_FAN_OR_KIDS_RE = re.compile(
    r"(?i)(?:\b(?:amv|pmv|amv[\s._-]*hell|bear[\s._-]*in[\s._-]*the[\s._-]*big[\s._-]*blue[\s._-]*house|"
    r"sesame[\s._-]*street|barney|wiggles|teletubbies|muppet\w*|fraggle[\s._-]*rock|"
    r"blue'?s[\s._-]*clues|peppa[\s._-]*pig|paw[\s._-]*patrol|fan[\s._-]*vid\w*|anime[\s._-]*music[\s._-]*video)\b)"
)

mem_lock = threading.RLock()


def _create_fresh_http_session():
    sess = requests.Session()
    adp = requests.adapters.HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=0)
    sess.mount("https://", adp)
    sess.mount("http://", adp)
    if hasattr(sc, "session"):
        sc.session = sess
    return sess


_HTTP_SESSION = _create_fresh_http_session()

CHECKPOINT_ARCHIVE_ID = "checkpoint:archive_radar_sniffer_v3"
MAX_RADAR_DURATION_SECONDS = 42 * 60
TARGET_CANDIDATES_PER_RUN = 1050
MIN_SNIFFER_FILE_SIZE_MB = 300
MAX_SNIFFER_FILE_SIZE_MB = 25000

KNOWN_CORE_COLLECTIONS = {
    "opensource_movies",
    "additional_collections_video",
    "moviesandfilms",
    "feature_films",
    "feature_films_unsorted",
    "dvdtray",
    "dvdtray_inbox",
    "vhsvault",
    "movies",
}

LIGHT_EXCLUSIONS = (
    "AND -collection:prelinger AND -collection:television AND -collection:vhskids "
    "AND -subject:trailer AND -subject:news AND -subject:television AND -subject:podcast"
)

RADAR_PROBES = [
    {
        "name": "Sonda-1: Mid-Size Clean Movies (320MB-650MB | week desc)",
        "q": f"mediatype:movies AND item_size:[335000000 TO 680000000] {LIGHT_EXCLUSIONS}",
        "sort": "week desc",
        "max_pages": 3,
        "quota": 160,
    },
    {
        "name": "Sonda-2: Movie Trilogies & Film Packs (2GB-120GB | downloads desc)",
        "q": (
            'mediatype:(movies OR data) '
            'AND (trilogy OR trilogia OR tetralogy OR quadrilogy OR saga OR boxset OR "complete collection" OR "movie pack" OR "film collection") '
            'AND item_size:[2000000000 TO 120000000000] AND -subject:news AND -subject:gameplay AND -subject:television'
        ),
        "sort": "downloads desc",
        "max_pages": 3,
        "quota": 170,
    },
    {
        "name": "Sonda-3: Mega-Paketi Filmova & Serija (14GB-250GB | downloads desc)",
        "q": (
            "mediatype:(movies OR data) AND item_size:[15000000000 TO 260000000000] "
            "AND -collection:prelinger AND -collection:anime AND -collection:television "
            "AND -subject:news AND -subject:gameplay AND -subject:longplay"
        ),
        "sort": "downloads desc",
        "max_pages": 3,
        "quota": 150,
    },
    {
        "name": "Sonda-4: No-ItemSize Index Clean Movies (week desc bez item_size filtra)",
        "q": f"mediatype:movies AND -collection:opensource_movies {LIGHT_EXCLUSIONS}",
        "sort": "week desc",
        "max_pages": 3,
        "quota": 150,
    },
    {
        "name": "Sonda-5: Grindhouse / Adult / Sexploitation / Pinku (HD/DVD downloads desc)",
        "q": (
            "mediatype:(movies OR data) AND format:(\"MPEG4\" OR \"Matroska\" OR \"h.264\") AND ("
            "collection:adultvhs OR collection:adultfilm OR collection:pinku-eiga-society "
            "OR collection:erotica OR collection:sexploitation "
            "OR subject:erotic OR subject:sexploitation OR subject:softcore OR subject:adult "
            "OR title:(emanuelle OR emmanuelle OR \"tinto brass\" OR softcore OR sexploitation OR pinku)"
            ") AND -collection:mensmagazines_post70s AND -collection:magazine_rack AND -collection:frank-moore-archives "
            "AND item_size:[450000000 TO 50000000000]"
        ),
        "sort": "downloads desc",
        "max_pages": 4,
        "quota": 200,
    },
    {
        "name": "Sonda-6: Tematske Filmske Kolekcije (SciFi_Horror/film_noir/silent_films/drivein_movies | week desc)",
        "q": (
            "(collection:SciFi_Horror OR collection:film_noir OR collection:silent_films "
            "OR collection:drivein_movies OR collection:comedy_films OR collection:ephemera) "
            "AND item_size:[350000000 TO 80000000000]"
        ),
        "sort": "week desc",
        "max_pages": 3,
        "quota": 140,
    },
    {
        "name": "Sonda-7: Hidden Data/Audio Video Vaults (month desc)",
        "q": (
            "mediatype:(audio OR data) AND item_size:[450000000 TO 120000000000] "
            "AND -collection:librivoxaudio AND -collection:audio_bookspoetry "
            "AND -subject:audiobook AND -subject:podcast AND -subject:news"
        ),
        "sort": "month desc",
        "max_pages": 2,
        "quota": 120,
    },
]

SERIES_SEASON_HINT_RE = re.compile(
    r"(?i)(?:\bs0?\d{1,2}e\d{1,3}\b|\bseason[\s._-]*\d+\b|\bcomplete[\s._-]*series\b|"
    r"\b\d{1,2}x(?!264\b|265\b|480\b|540\b|576\b|720\b|1080\b)\d{2,3}\b|\bepizod\w*\b|\bepisodes?\b)"
)


def _supabase_headers(prefer=""):
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Content-Type": "application/json",
    }
    if SUPABASE_SERVICE_KEY and not SUPABASE_SERVICE_KEY.startswith("sb_"):
        headers["Authorization"] = f"Bearer {SUPABASE_SERVICE_KEY}"
    if prefer:
        headers["Prefer"] = prefer
    return headers


def direct_json_get(url, params=None, timeout=(5, 14)):
    """Otporan HTTP GET s 1 automatskim ponavljanjem ako Archive.org tražilica trenutno kasni."""
    for attempt in range(2):
        try:
            r = _HTTP_SESSION.get(url, params=params, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                time.sleep(1.5)
                continue
        except Exception:
            if attempt == 0:
                time.sleep(1.0)
                continue
    return None


def load_radar_checkpoint():
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return {"probe_pages": {}}
    try:
        r = _HTTP_SESSION.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            headers=_supabase_headers(),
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
                data.setdefault("probe_pages", {})
                return data
    except Exception:
        pass
    return {"probe_pages": {}}


def save_radar_checkpoint(state):
    supabase_upsert(
        "catalog_items",
        [{
            "archive_id": CHECKPOINT_ARCHIVE_ID,
            "tmdb_id": 0,
            "title": "Archive Radar Sniffer Checkpoint",
            "media_type": "movie",
            "genres": [],
            "release_year": 0,
            "rating": 0.0,
            "popularity_score": -9999.0,
            "description_hr": json.dumps(state),
            "poster_url": "",
            "backdrop_url": "",
            "stream_url": "",
            "is_featured": False,
            "is_valid": False,
        }],
        "archive_id",
    )


def queue_series_seed_item(ident, raw_title, arch_md):
    """Sprema otkriveni paket serije u red čekanja kako bi ga sync_series_and_cartoons odmah uvezao."""
    seed_id = f"series_seed:{ident}"
    clean_t = str(raw_title or ident).strip()[:180]
    supabase_upsert(
        "catalog_items",
        [{
            "archive_id": seed_id,
            "tmdb_id": 0,
            "title": f"[SERIES-SEED] {clean_t}",
            "media_type": "movie",
            "genres": ["Serije"],
            "release_year": extract_year_from_text(clean_t) or 0,
            "rating": 0.0,
            "popularity_score": -5000.0,
            "description_hr": json.dumps({"ident": ident, "title": clean_t}),
            "poster_url": "",
            "backdrop_url": "",
            "stream_url": "",
            "is_featured": False,
            "is_valid": False,
        }],
        "archive_id",
    )


def run_archive_radar_sniffer():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_RADAR_DURATION_SECONDS
    print("=== [ARCHIVE RADAR SNIFFER v5.1] Stabilno sondiranje 7 slijepih pjega + 18+ fallback + uploaderi ===", flush=True)
    if not verify_archive_org_available(max_rounds=3, pause_between_rounds=12.0):
        return

    existing_archive_ids, seen_tmdb_ids, seen_title_years, all_movie_rows = fetch_existing_catalog_state("movie")
    c_arch_ids, seen_concert_tmdb_ids, seen_concert_title_years, _ = fetch_existing_catalog_state("concert")
    existing_archive_ids.update(c_arch_ids)

    tmdb_versions = {}
    existing_stream_urls = set()
    for r in all_movie_rows:
        if not r.get("is_valid", True):
            continue
        s_url = str(r.get("stream_url") or "")
        if s_url:
            existing_stream_urls.add(s_url)
        mid = int(r.get("tmdb_id") or 0)
        arch_id = str(r.get("archive_id") or "")
        if mid > 0 and arch_id:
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

    state = load_radar_checkpoint()
    probe_pages = state.get("probe_pages") or {}

    print(
        f"  Trenutno u bazi: {len(seen_tmdb_ids)} filmova ({sum(len(v) for v in tmdb_versions.values())} verzija), "
        f"{len(seen_concert_tmdb_ids)} koncerata.",
        flush=True,
    )
    print("1/2 Sondiranje svih 7 slijepih pjega s ravnomjernim kvotama...", flush=True)

    candidate_docs = []
    seen_batch_idents = set()
    discovered_collections_hits = {}

    for idx, probe in enumerate(RADAR_PROBES):
        if len(candidate_docs) >= TARGET_CANDIDATES_PER_RUN or time.monotonic() > deadline_ts - 600:
            break
        p_key = f"probe_{idx}"
        cur_pg = int(probe_pages.get(p_key) or 1)
        if cur_pg > 60:
            cur_pg = 1

        probe_quota = int(probe.get("quota") or 150)
        probe_added = 0
        total_found = 0
        api_ok = False

        for pg in range(cur_pg, cur_pg + probe["max_pages"]):
            if probe_added >= probe_quota or len(candidate_docs) >= TARGET_CANDIDATES_PER_RUN or time.monotonic() > deadline_ts - 600:
                break
            data = direct_json_get(
                "https://archive.org/advancedsearch.php",
                params={
                    "q": probe["q"],
                    "fl[]": ["identifier", "title", "year", "downloads", "subject", "uploader", "collection", "mediatype", "item_size"],
                    "sort[]": probe["sort"],
                    "rows": 100,
                    "page": pg,
                    "output": "json",
                },
                timeout=(5, 14),
            )
            if not data or "response" not in data:
                break
            api_ok = True
            resp = data.get("response") or {}
            total_found = int(resp.get("numFound") or total_found)
            docs = resp.get("docs") or []
            cur_pg = pg + 1

            if not docs:
                cur_pg = 1
                break

            for doc in docs:
                if probe_added >= probe_quota or len(candidate_docs) >= TARGET_CANDIDATES_PER_RUN:
                    break
                ident = str(doc.get("identifier") or "").strip()
                if not ident or ident in seen_batch_idents:
                    continue
                if ident.lower().startswith(("youtube-", "yt-")):
                    continue

                cols = doc.get("collection") or []
                if isinstance(cols, str):
                    cols = [cols]
                for c in cols:
                    c_low = str(c).strip().lower()
                    if c_low and not c_low.startswith("fav-") and c_low not in KNOWN_CORE_COLLECTIONS:
                        discovered_collections_hits[c_low] = discovered_collections_hits.get(c_low, 0) + 1

                raw_t = doc.get("title") or ident
                if isinstance(raw_t, list):
                    raw_t = raw_t[0]
                is_pkg = bool(MULTI_PACKAGE_HINT_RE.search(f"{ident} {raw_t}")) or float(doc.get("item_size") or 0) > 10_000_000_000

                if ident in existing_archive_ids and not is_pkg:
                    continue

                seen_batch_idents.add(ident)
                doc["_probe_name"] = probe["name"]
                candidate_docs.append(doc)
                probe_added += 1

        if api_ok:
            probe_pages[p_key] = cur_pg
        status_note = f"indeksirano {total_found} stavki" if api_ok else "API timeout (preskočeno za sljedeći ciklus)"
        print(
            f"  · {probe['name']}: {status_note} -> +{probe_added} kandidata (ukupno u redu: {len(candidate_docs)}).",
            flush=True,
        )

    state["probe_pages"] = probe_pages
    save_radar_checkpoint(state)

    if discovered_collections_hits:
        top_new_cols = sorted(discovered_collections_hits.items(), key=lambda x: x[1], reverse=True)[:15]
        cols_str = ", ".join(f"{c} ({n})" for c, n in top_new_cols)
        print(f"  [RADAR MAPA] Top otkrivene vanjske kolekcije u ovom prolazu: {cols_str}", flush=True)

    random.shuffle(candidate_docs)
    print(f"2/2 Dubinska inspekcija {len(candidate_docs)} kandidata iz svih 7 sondi...", flush=True)

    added_movies = [0]
    upgraded_movies = [0]
    added_adult = [0]
    added_concerts = [0]
    queued_series = [0]
    processed_count = [0]
    discovered_uploaders = set()

    rejected_buffer = []

    def flush_rejected(force=False):
        with mem_lock:
            if not rejected_buffer:
                return
            if not force and len(rejected_buffer) < 40:
                return
            batch = list(rejected_buffer)
            rejected_buffer.clear()
        supabase_upsert("catalog_items", batch, "archive_id")

    def mark_rejected(ident, title="", year=0):
        if is_archive_outage_active():
            return
        if not ident or ident in existing_archive_ids:
            return
        with mem_lock:
            if ident in existing_archive_ids:
                return
            existing_archive_ids.add(ident)
            rejected_buffer.append({
                "archive_id": ident,
                "tmdb_id": 0,
                "title": (str(title or ident)[:120]).strip(),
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
            })
        flush_rejected(force=False)

    def inspect_radar_item(doc):
        if time.monotonic() > deadline_ts:
            return
        ident = str(doc.get("identifier") or "").strip()
        if not ident:
            return

        raw_title = doc.get("title") or ident
        if isinstance(raw_title, list):
            raw_title = raw_title[0]
        clean_raw_title = SITE_PREFIX_RE.sub("", str(raw_title)).strip()

        upl = doc.get("uploader") or ""
        if isinstance(upl, list):
            upl = upl[0]
        upl_clean = str(upl).strip().lower()

        videos, arch_md = get_archive_item_details(ident, min_size_mb=MIN_SNIFFER_FILE_SIZE_MB, allow_mkv=True)
        with mem_lock:
            processed_count[0] += 1
            if processed_count[0] % 80 == 0:
                print(
                    f"  ... Obrađeno {processed_count[0]}/{len(candidate_docs)} kandidata "
                    f"(filmovi: +{added_movies[0]}/↻{upgraded_movies[0]}, 18+: +{added_adult[0]}, serije-seed: +{queued_series[0]})...",
                    flush=True,
                )

        if not videos:
            mark_rejected(ident, clean_raw_title, extract_year_from_text(f"{ident} {clean_raw_title}"))
            return

        probe_nm = str(doc.get("_probe_name") or "")
        ep_hits = sum(1 for v in videos if EPISODE_MARKER_RE.search(v.get("filename") or ""))
        feature_len_hits = sum(1 for v in videos if 68 <= int(v.get("duration_mins") or 0) <= 210)
        looks_like_movie_pack = (
            bool(re.search(r"(?i)\b(?:movies|films|filmovi|trilogy|tetralogy|quadrilogy|movie\s*pack|film\s*collection)\b", f"{ident} {clean_raw_title}"))
            and not SERIES_SEASON_HINT_RE.search(f"{ident} {clean_raw_title}")
            and feature_len_hits >= 3
        )
        if ("Sonda-2" in probe_nm or "Sonda-3" in probe_nm) and len(videos) > 10 and not looks_like_movie_pack:
            if ep_hits >= 3 and f"series_seed:{ident}" not in existing_archive_ids:
                with mem_lock:
                    existing_archive_ids.add(f"series_seed:{ident}")
                    queued_series[0] += 1
                    if upl_clean and "@" in upl_clean:
                        discovered_uploaders.add(upl_clean)
                queue_series_seed_item(ident, clean_raw_title, arch_md)
                print(f"  + [SERIJA-PAKET | {ep_hits} ep.] {clean_raw_title} [{ident}]", flush=True)
            mark_rejected(ident, clean_raw_title, 0)
            return

        if not looks_like_movie_pack and (ep_hits >= 3 or (ep_hits >= 2 and SERIES_SEASON_HINT_RE.search(f"{ident} {clean_raw_title}"))):
            if f"series_seed:{ident}" not in existing_archive_ids:
                with mem_lock:
                    existing_archive_ids.add(f"series_seed:{ident}")
                    queued_series[0] += 1
                    if upl_clean and "@" in upl_clean:
                        discovered_uploaders.add(upl_clean)
                queue_series_seed_item(ident, clean_raw_title, arch_md)
                print(f"  + [SERIJA-PAKET | {ep_hits} ep.] {clean_raw_title} [{ident}]", flush=True)
            mark_rejected(ident, clean_raw_title, 0)
            return

        videos = [v for v in videos if isinstance(v, dict)]
        if not videos:
            mark_rejected(ident, clean_raw_title, extract_year_from_text(f"{ident} {clean_raw_title}"))
            return

        stems = {os.path.splitext(os.path.basename(v.get("filename") or ""))[0].lower() for v in videos}
        is_multi_pkg = len(stems) > 1
        if is_multi_pkg:
            movie_groups = [
                [x for x in grp if isinstance(x, dict)]
                for _, grp in (group_multi_movie_files(videos) or [])[:100]
                if grp
            ]
            movie_groups = [g for g in movie_groups if g]
        else:
            best_single = choose_streamable_video_file(videos)
            movie_groups = [[best_single]] if isinstance(best_single, dict) else []

        if not movie_groups:
            mark_rejected(ident, clean_raw_title, 0)
            return

        item_had_valid_hit = False

        for grp_idx, grp_videos in enumerate(movie_groups):
            if time.monotonic() > deadline_ts:
                break
            best = choose_streamable_video_file(grp_videos)
            if not isinstance(best, dict):
                continue
            sz_mb = float(best.get("size_mb") or 0)
            if not (MIN_SNIFFER_FILE_SIZE_MB <= sz_mb <= MAX_SNIFFER_FILE_SIZE_MB):
                continue
            if JUNK_NOISE_RE.search(best.get("filename") or ""):
                continue
            if best["stream_url"] in existing_stream_urls:
                item_had_valid_hit = True
                continue

            clean_fn = SITE_PREFIX_RE.sub("", os.path.basename(best["filename"])).strip()
            arch_rt = int(best.get("duration_mins") or 0)
            blob_check = f"{ident} {clean_raw_title} {clean_fn} {doc.get('subject') or ''}"
            is_adult_probe = "Sonda-5" in str(doc.get("_probe_name") or "") or bool(ADULT_HARD_HINT_RE.search(blob_check))
            min_rt_allowed = 35 if is_adult_probe else 48
            if 0 < arch_rt < min_rt_allowed or arch_rt > 280:
                continue

            imdb_id, title_cands, parsed_y = extract_candidates_for_file(
                ident, doc, best, arch_md, allow_item_fallback=(len(movie_groups) == 1)
            )
            if not parsed_y:
                parsed_y = extract_year_from_text(f"{clean_fn} {clean_raw_title} {ident}")

            if is_adult_probe and not title_cands:
                for fb_src in (clean_raw_title, ident.replace("-", " ").replace("_", " ")):
                    cleaned_fb, fb_y = clean_filename_to_title(fb_src, fallback_to_stem=False)
                    if cleaned_fb and len(cleaned_fb) >= 4 and not JUNK_NOISE_RE.search(cleaned_fb):
                        if cleaned_fb.lower() not in {t.lower() for t in title_cands}:
                            title_cands.append(cleaned_fb)
                        if not parsed_y and fb_y:
                            parsed_y = fb_y

            # 1) 18+ ruta (Put A: TMDB Adult + Put B: Verificirani Archive.org 18+ bez TMDB-a)
            if is_adult_probe and not BLOCKED_LGBT_RE.search(blob_check):
                adult_det = lookup_tmdb_adult_by_imdb(imdb_id) if imdb_id else None
                if not adult_det and title_cands:
                    adult_det = search_tmdb_adult_movie(title_cands, parsed_y)
                if isinstance(adult_det, dict) and adult_det.get("poster_path") and not is_future_release(adult_det.get("release_date") or ""):
                    a_mid = int(adult_det["id"])
                    a_rel_year = extract_year_from_text(adult_det.get("release_date") or "") or parsed_y
                    if 1965 <= a_rel_year <= MAX_MOVIE_YEAR and verify_stream_url_playable(best["stream_url"]):
                        save_aid = ident if len(movie_groups) == 1 else f"{ident},tmdb-{a_mid}"
                        if save_aid not in existing_archive_ids and a_mid not in seen_tmdb_ids:
                            a_title = str(adult_det.get("hr_title") or adult_det.get("title") or adult_det.get("original_title") or clean_raw_title).strip()
                            a_genres = resolve_adult_genres(adult_det, ident, arch_md, a_title)
                            q_score = best.get("quality_score") or compute_true_quality_score(
                                best["filename"], sz_mb, arch_rt, best.get("width", 0), best.get("height", 0), best.get("is_derivative", False)
                            )
                            pop_score = compute_hollywood_popularity_score(adult_det, a_rel_year, q_score)
                            with mem_lock:
                                existing_archive_ids.add(save_aid)
                                seen_tmdb_ids.add(a_mid)
                                existing_stream_urls.add(best["stream_url"])
                                added_adult[0] += 1
                            supabase_upsert(
                                "catalog_items",
                                [{
                                    "archive_id": save_aid,
                                    "tmdb_id": a_mid,
                                    "title": a_title,
                                    "media_type": "movie",
                                    "genres": a_genres,
                                    "release_year": a_rel_year,
                                    "rating": round(float(adult_det.get("vote_average") or 6.0), 1),
                                    "popularity_score": pop_score,
                                    "description_hr": adult_det.get("overview_hr") or adult_det.get("overview") or "",
                                    "poster_url": f"{TMDB_IMG_POSTER}{adult_det['poster_path']}",
                                    "backdrop_url": f"{TMDB_IMG_BACKDROP}{adult_det['backdrop_path']}" if adult_det.get("backdrop_path") else "",
                                    "stream_url": best["stream_url"],
                                    "is_featured": False,
                                    "is_valid": True,
                                    "tmdb_runtime": int(adult_det.get("runtime") or 0),
                                    "archive_runtime": arch_rt,
                                }],
                                "archive_id",
                            )
                            item_had_valid_hit = True
                            if upl_clean and "@" in upl_clean:
                                discovered_uploaders.add(upl_clean)
                            print(
                                f"  + [18+ RADAR-TMDB | {int(sz_mb)}MB | {', '.join(a_genres)}] "
                                f"{a_title} ({a_rel_year}) [{clean_fn}]",
                                flush=True,
                            )
                            continue

                eff_rt = arch_rt if arch_rt >= 35 else (65 if (arch_rt == 0 and sz_mb >= 360) else arch_rt)
                ok_xxx, xxx_title = is_verified_non_tmdb_xxx(
                    ident, doc, arch_md, title_cands, max(eff_rt, 48) if eff_rt >= 35 else eff_rt, best
                )
                if not ok_xxx and eff_rt >= 35:
                    item_colls = arch_md.get("collection") or doc.get("collection") or []
                    if isinstance(item_colls, str):
                        item_colls = [item_colls]
                    coll_low = {str(c).strip().lower() for c in item_colls}
                    if "frank-moore-archives" in coll_low:
                        continue
                    trusted_18_colls = {
                        "adultvhs", "adultfilm", "pinku-eiga-society", "sexploitation", "erotica",
                    }
                    raw_cand = (title_cands[0] if title_cands else clean_raw_title).strip()
                    if (coll_low & trusted_18_colls) and len(raw_cand) >= 4 and not JUNK_NOISE_RE.search(raw_cand):
                        ok_xxx, xxx_title = True, raw_cand[:120]
                if ok_xxx and xxx_title:
                    save_aid = ident if len(movie_groups) == 1 else f"{ident},part-{grp_idx + 1}"
                    norm_x = normalize_for_exact_title_compare(xxx_title)
                    x_year = parsed_y if 1965 <= parsed_y <= MAX_MOVIE_YEAR else 0
                    if save_aid not in existing_archive_ids and (not norm_x or (norm_x, x_year) not in seen_title_years):
                        if verify_stream_url_playable(best["stream_url"]):
                            a_genres = resolve_adult_genres({}, ident, arch_md, xxx_title)
                            q_score = best.get("quality_score") or compute_true_quality_score(
                                best["filename"], sz_mb, arch_rt, best.get("width", 0), best.get("height", 0), best.get("is_derivative", False)
                            )
                            raw_desc = arch_md.get("description") or doc.get("description") or ""
                            if isinstance(raw_desc, list):
                                raw_desc = " ".join(str(x) for x in raw_desc)
                            clean_desc = re.sub(r"<[^>]+>", " ", str(raw_desc)).strip()[:600]
                            hr_desc = translate_to_croatian(clean_desc) if clean_desc else ""
                            with mem_lock:
                                existing_archive_ids.add(save_aid)
                                if norm_x:
                                    seen_title_years.add((norm_x, x_year))
                                existing_stream_urls.add(best["stream_url"])
                                added_adult[0] += 1
                            supabase_upsert(
                                "catalog_items",
                                [{
                                    "archive_id": save_aid,
                                    "tmdb_id": 0,
                                    "title": xxx_title,
                                    "media_type": "movie",
                                    "genres": a_genres,
                                    "release_year": x_year,
                                    "rating": 0.0,
                                    "popularity_score": float(q_score * 10.0),
                                    "description_hr": hr_desc,
                                    "poster_url": f"https://archive.org/services/img/{ident}",
                                    "backdrop_url": "",
                                    "stream_url": best["stream_url"],
                                    "is_featured": False,
                                    "is_valid": True,
                                    "tmdb_runtime": arch_rt,
                                    "archive_runtime": arch_rt,
                                }],
                                "archive_id",
                            )
                            item_had_valid_hit = True
                            if upl_clean and "@" in upl_clean:
                                discovered_uploaders.add(upl_clean)
                            print(
                                f"  + [18+ RADAR-VAULT | {int(sz_mb)}MB | {', '.join(a_genres)}] "
                                f"{xxx_title} ({x_year or 'N/A'}) [{clean_fn}]",
                                flush=True,
                            )
                            continue

            # 2) Standardni igrani film ili koncert preko TMDB-a
            if arch_rt < 52:
                continue

            search_hit = lookup_tmdb_by_imdb_id(imdb_id) if imdb_id else None
            match_src = "IMDb" if search_hit else "FILENAME/TMDB"
            if not search_hit and title_cands:
                search_hit = search_tmdb_by_filename_title(title_cands, parsed_y)
            if not search_hit:
                container_t, container_y = probe_video_container_title(best["stream_url"])
                if container_t:
                    if re.match(r"^tt\d{7,8}$", container_t, re.I):
                        search_hit = lookup_tmdb_by_imdb_id(container_t.lower())
                    else:
                        search_hit = search_tmdb_by_filename_title([container_t], container_y or parsed_y)
                    if search_hit:
                        match_src = "CONTAINER/TMDB"

            if not isinstance(search_hit, dict):
                continue

            mid = int(search_hit.get("id") or 0)
            if mid <= 0:
                continue
            details = get_tmdb_movie_details(mid)
            if not isinstance(details, dict) or not details.get("poster_path"):
                continue

            if is_future_release(details.get("release_date") or ""):
                continue

            rel_year = extract_year_from_text(details.get("release_date") or "") or parsed_y
            if rel_year < ABSOLUTE_MIN_CLASSIC_YEAR or rel_year > MAX_MOVIE_YEAR:
                continue
            if rel_year < MIN_MOVIE_YEAR and not is_pre_1970_cinema_classic_or_blockbuster(details):
                continue

            full_text_blob = f"{ident} {clean_raw_title} {clean_fn} {details.get('orig_title') or ''} {details.get('hr_title') or ''}"
            if PRO_WRESTLING_AND_PPV_RE.search(full_text_blob):
                continue
            if BLOCKED_LGBT_RE.search(full_text_blob) or DOCTOR_WHO_RE.search(full_text_blob):
                continue
            if contains_blocked_regional_or_arabic(full_text_blob):
                continue
            if contains_hentai_or_adult(full_text_blob):
                continue
            if NON_CONCERT_FAN_OR_KIDS_RE.search(full_text_blob):
                continue

            if re.search(r"(?i)\b(?:x-rated|adult\s+movies|mario\s+warfare|greatest\s+adult)\b", full_text_blob):
                continue
            concert_mtype, concert_genres = classify_concert_route(details, arch_md, ident, clean_fn, clean_raw_title)
            if concert_mtype == "concert" and concert_genres:
                save_cid = ident if len(movie_groups) == 1 else f"{ident},tmdb-{mid}"
                if save_cid in existing_archive_ids or mid in seen_concert_tmdb_ids:
                    item_had_valid_hit = True
                    continue
                if not verify_stream_url_playable(best["stream_url"]):
                    continue
                q_score = best.get("quality_score") or compute_true_quality_score(
                    best["filename"], sz_mb, arch_rt, best.get("width", 0), best.get("height", 0), best.get("is_derivative", False)
                )
                pop_score = compute_hollywood_popularity_score(details, rel_year, q_score)
                with mem_lock:
                    existing_archive_ids.add(save_cid)
                    seen_concert_tmdb_ids.add(mid)
                    existing_stream_urls.add(best["stream_url"])
                    added_concerts[0] += 1
                supabase_upsert(
                    "catalog_items",
                    [{
                        "archive_id": save_cid,
                        "tmdb_id": mid,
                        "title": details.get("hr_title") or clean_raw_title,
                        "media_type": "concert",
                        "genres": concert_genres,
                        "release_year": rel_year,
                        "rating": sanitize_tmdb_rating(details),
                        "popularity_score": pop_score,
                        "description_hr": details.get("overview_hr") or "",
                        "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
                        "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details.get("backdrop_path") else "",
                        "stream_url": best["stream_url"],
                        "is_featured": False,
                        "is_valid": True,
                        "tmdb_runtime": int(details.get("runtime") or 0),
                        "archive_runtime": arch_rt,
                    }],
                    "archive_id",
                )
                item_had_valid_hit = True
                if upl_clean and "@" in upl_clean:
                    discovered_uploaders.add(upl_clean)
                print(f"  + [RADAR-KONCERT | {int(sz_mb)}MB] {details.get('hr_title')} ({rel_year}) [{clean_fn}]", flush=True)
                continue

            if not is_allowed_mainstream_production(details):
                continue
            if not is_allowed_east_asian_movie(details, "movie"):
                continue

            expected_titles = list({
                details.get("orig_title") or "",
                details.get("hr_title") or "",
                details.get("en_title") or "",
            } - {""})

            if has_sequel_number_mismatch(expected_titles, clean_fn, ""):
                continue

            tmdb_rt = int(details.get("runtime") or 0)
            if tmdb_rt >= 60 and arch_rt > 0:
                if not (int(tmdb_rt * 0.76) <= arch_rt <= int(tmdb_rt * 1.45)):
                    continue

            ok, _ = validate_movie_match(
                ident,
                arch_md,
                arch_rt,
                details,
                expected_titles,
                rel_year,
                require_credits=False,
                chosen_filename=clean_fn,
                chosen_size_mb=sz_mb,
            )
            if not ok:
                continue

            if has_non_original_dub_audio(arch_md, ident, clean_fn, clean_raw_title, details.get("original_language", "")):
                continue

            g_ids = set((details or {}).get("genre_ids") or [])
            if not (g_ids & NARRATIVE_GENRE_IDS):
                continue

            q_score = best.get("quality_score") or compute_true_quality_score(
                best["filename"], sz_mb, arch_rt, best.get("width", 0), best.get("height", 0), best.get("is_derivative", False)
            )
            save_aid = ident if len(movie_groups) == 1 else f"{ident},tmdb-{mid}"
            if save_aid in existing_archive_ids:
                item_had_valid_hit = True
                continue

            existing_vers = tmdb_versions.get(mid, [])
            is_upgrade = False
            replace_aid = None

            if len(existing_vers) >= MAX_VERSIONS_PER_MOVIE:
                worst_v = existing_vers[-1]
                if q_score >= worst_v["quality_score"] + 15:
                    is_upgrade = True
                    replace_aid = worst_v["archive_id"]
                else:
                    continue

            if not verify_stream_url_playable(best["stream_url"]):
                continue

            genres = determine_primary_genres(
                details.get("genre_ids") or [],
                details.get("companies") or [],
                details.get("orig_title") or "",
                details.get("hr_title") or "",
                details.get("overview_hr") or "",
                None,
                orig_lang=details.get("original_language", ""),
                countries=details.get("countries"),
                rel_year=rel_year,
                vote_average=details.get("vote_average", 0.0),
                has_backdrop=bool(details.get("backdrop_path")),
            )[:3]
            pop_score = compute_hollywood_popularity_score(details, rel_year, q_score)
            is_mp4_only = best["filename"].lower().endswith((".mp4", ".m4v"))

            rows = [{
                "archive_id": save_aid,
                "tmdb_id": mid,
                "title": details.get("hr_title") or clean_raw_title,
                "media_type": "movie",
                "genres": genres,
                "release_year": rel_year,
                "rating": sanitize_tmdb_rating(details),
                "popularity_score": pop_score,
                "description_hr": details.get("overview_hr") or "",
                "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
                "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details.get("backdrop_path") else "",
                "stream_url": best["stream_url"],
                "is_featured": float(details.get("vote_average") or 0) >= 7.8,
                "is_valid": True,
                "tmdb_runtime": tmdb_rt,
                "archive_runtime": arch_rt,
            }]

            if not is_mp4_only:
                mp4_alt = pick_best_mp4_alternative(grp_videos, exclude_url=best["stream_url"])
                if mp4_alt and mp4_alt.get("stream_url") and f"{save_aid},mp4" not in existing_archive_ids:
                    alt_q = mp4_alt.get("quality_score") or max(10, q_score - 5)
                    alt_pop = compute_hollywood_popularity_score(details, rel_year, alt_q)
                    rows.append({
                        "archive_id": f"{save_aid},mp4",
                        "tmdb_id": mid,
                        "title": details.get("hr_title") or clean_raw_title,
                        "media_type": "movie",
                        "genres": genres,
                        "release_year": rel_year,
                        "rating": sanitize_tmdb_rating(details),
                        "popularity_score": alt_pop,
                        "description_hr": details.get("overview_hr") or "",
                        "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
                        "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details.get("backdrop_path") else "",
                        "stream_url": mp4_alt["stream_url"],
                        "is_featured": False,
                        "is_valid": True,
                        "tmdb_runtime": tmdb_rt,
                        "archive_runtime": mp4_alt.get("duration_mins") or arch_rt,
                    })

            if is_upgrade and replace_aid:
                supabase_deactivate_archive_id(replace_aid)

            supabase_upsert("catalog_items", rows, "archive_id")

            with mem_lock:
                existing_archive_ids.add(save_aid)
                if not is_mp4_only:
                    existing_archive_ids.add(f"{save_aid},mp4")
                seen_tmdb_ids.add(mid)
                existing_stream_urls.add(best["stream_url"])
                if is_upgrade and replace_aid:
                    tmdb_versions[mid] = [v for v in tmdb_versions.get(mid, []) if v["archive_id"] != replace_aid]
                    upgraded_movies[0] += 1
                else:
                    added_movies[0] += 1
                tmdb_versions.setdefault(mid, []).append({
                    "archive_id": save_aid,
                    "quality_score": q_score,
                    "pop_score": pop_score,
                })
                tmdb_versions[mid].sort(key=lambda x: (x["quality_score"], x["pop_score"]), reverse=True)

            item_had_valid_hit = True
            if upl_clean and "@" in upl_clean:
                discovered_uploaders.add(upl_clean)

            res_lbl = f"{best['height']}p" if best.get("height") else "SD/HD"
            tag = "RADAR-ZAMJENA" if is_upgrade else ("RADAR-PKG" if len(movie_groups) > 1 else "RADAR")
            print(
                f"  + [{tag} {int(sz_mb)}MB | {res_lbl} | Q:{q_score} | {match_src}] "
                f"{details.get('hr_title')} ({rel_year}) [{clean_fn}] -> {', '.join(genres)}",
                flush=True,
            )

        if not item_had_valid_hit and len(movie_groups) <= 1:
            mark_rejected(ident, clean_raw_title, extract_year_from_text(f"{ident} {clean_raw_title}"))

    err_logged = [0]
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(inspect_radar_item, doc) for doc in candidate_docs]
        for fut in as_completed(futures):
            try:
                fut.result()
            except Exception as ex:
                if err_logged[0] < 5:
                    err_logged[0] += 1
                    import traceback
                    tb_lines = [ln.strip() for ln in traceback.format_exc().strip().splitlines() if ln.strip()]
                    tb_tail = " | ".join(tb_lines[-3:])
                    print(f"  [WARN-RADAR] {type(ex).__name__}: {ex} ({tb_tail})", flush=True)

    flush_rejected(force=True)

    synced_upl = 0
    if discovered_uploaders:
        synced_upl = sync_discovered_uploaders_to_supabase(discovered_uploaders)
        print(f"  ✓ Spremljeno/sinkronizirano {synced_upl} novootkrivenih uploadera u Supabase tablicu 'trusted_uploaders'.", flush=True)

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [ARCHIVE RADAR SNIFFER v5.1] Završeno za {elapsed:.1f} min! "
        f"Filmovi: +{added_movies[0]} novih / ↻{upgraded_movies[0]} nadograđenih | "
        f"18+: +{added_adult[0]} | Koncerti: +{added_concerts[0]} | Serije-paketi u redu: +{queued_series[0]}. ===",
        flush=True,
    )


if __name__ == "__main__":
    run_archive_radar_sniffer()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
