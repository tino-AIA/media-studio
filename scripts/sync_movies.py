import inspect
import os
import random
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote, unquote

import requests
import requests.api

socket.setdefaulttimeout(5)

_ORIG_SESSION_REQUEST = requests.Session.request
_ORIG_API_REQUEST = requests.api.request


def _enforced_timeout_request(self, method, url, *args, **kwargs):
    t = kwargs.get("timeout")
    if t is None or (isinstance(t, (int, float)) and t > 5):
        kwargs["timeout"] = (2.5, 4)
    return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)


def _enforced_api_request(method, url, **kwargs):
    t = kwargs.get("timeout")
    if t is None or (isinstance(t, (int, float)) and t > 5):
        kwargs["timeout"] = (2.5, 4)
    return _ORIG_API_REQUEST(method, url, **kwargs)


requests.Session.request = _enforced_timeout_request
requests.api.request = _enforced_api_request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sync_common as sc
from sync_common import (
    EXTENDED_CUT_TAG_RE,
    NON_LATIN_TITLE_RE,
    TMDB_API_KEY,
    TMDB_BASE,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    clean_filename_to_title,
    compute_aspect_tier,
    compute_hollywood_popularity_score,
    compute_true_quality_score,
    contains_blocked_regional_or_arabic,
    contains_hentai_or_adult,
    determine_primary_genres,
    extract_sequel_numbers,
    extract_year_from_text,
    PRO_WRESTLING_AND_PPV_RE,
    fetch_existing_catalog_state,
    get_archive_item_details,
    get_tmdb_movie_details,
    has_multiple_tmdb_versions,
    has_sequel_number_mismatch,
    inspect_stream_audio_tracks,
    is_allowed_mainstream_production,
    is_foreign_dub_without_english,
    is_future_release,
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    pick_best_video_file,
    probe_video_container_title,
    sanitize_tmdb_rating,
    supabase_deactivate_archive_id,
    supabase_patch_row,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)

# Lokalni RLock iskljucivo za zbirke u memoriji (nikada preko mreznih poziva!)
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

MIN_MOVIE_YEAR = 1970
MAX_MOVIE_YEAR = 2026
ABSOLUTE_MIN_CLASSIC_YEAR = 1920


def is_pre_1970_cinema_classic_or_blockbuster(details):
    """Filmovi stariji od 1970. prolaze samo ako su po TMDB-u značajni za kinematografiju ili blockbusteri."""
    if not details:
        return False
    vote_avg = float(details.get("vote_average") or 0.0)
    vote_cnt = int(details.get("vote_count") or 0)
    popularity = float(details.get("popularity") or 0.0)
    # 1. Značajan klasik za kinematografiju (visoka ocjena + dovoljan broj glasova na TMDB-u)
    if vote_avg >= 7.3 and vote_cnt >= 250:
        return True
    # 2. Povijesni / kultni klasik s velikim brojem glasova i solidnom ocjenom
    if vote_avg >= 6.8 and vote_cnt >= 900:
        return True
    # 3. Veliki blockbuster / masovno gledan klasik po broju glasova ili popularnosti
    if vote_cnt >= 1800 or (popularity >= 22.0 and vote_cnt >= 200):
        return True
    return False

MAX_MOVIES_SYNC_SECONDS = 36 * 60
PHASE1_AUDIT_MAX_SECONDS = 4 * 60
PHASE2_DIRECT_MOVIES_MAX_SECONDS = 22 * 60
PHASE3_CURATED_AND_EXYU_MAX_SECONDS = 8 * 60

BATCH_SIZE_CANDIDATES = 12
MIN_REMAINING_SECONDS_FOR_NEXT_BATCH = 40

MAX_VERSIONS_PER_MOVIE = 3
MAX_AUDIT_SAMPLE_PER_RUN = 350
MAX_VHS_UPGRADE_CHECKS_PER_RUN = 15
MAX_DYNAMIC_BUNDLES_PER_RUN = 45
MAX_VIDEOS_PER_BUNDLE = 75
TMDB_SEED_SAMPLE_PER_RUN = 180

DEBUG_CANDIDATES = True

_REJECTED_BATCH_BUFFER = []
_REJECTED_BUFFER_SIZE = 100

NARRATIVE_GENRE_IDS = {28, 12, 16, 35, 80, 18, 10751, 14, 36, 27, 9648, 10749, 878, 10770, 53, 10752, 37}

CLASSICAL_JAZZ_RE = re.compile(
    r"(?i)\b(?:symphon\w*|philharmon\w*|orchestra\w*|jazz|blues|opera|ballet|classical|concerto|sonata|"
    r"quartet|quintet|chamber\s+music|mozart|beethoven|bach|chopin|tchaikovsky|vivaldi|verdi|puccini|"
    r"mahler|brahms|debussy|stravinsky|miles\s+davis|john\s+coltrane|duke\s+ellington|louis\s+armstrong|"
    r"ella\s+fitzgerald|bb\s+king|b\.b\.\s+king|eric\s+clapton.*blues|montreux\s+jazz)\b"
)
ROCK_METAL_RE = re.compile(
    r"(?i)\b(?:rock|metal|heavy\s+metal|thrash|death\s+metal|black\s+metal|punk|hardcore|grunge|alternative|"
    r"indie\s+rock|prog\s+rock|psychedelic|gwar|metallica|iron\s+maiden|megadeth|slayer|anthrax|pantera|"
    r"slipknot|korn|system\s+of\s+a\s+down|tool|rammstein|ac/?dc|led\s+zeppelin|pink\s+floyd|queen|"
    r"rolling\s+stones|the\s+who|black\s+sabbath|deep\s+purple|judas\s+priest|motorhead|motörhead|"
    r"nirvana|pearl\s+jam|soundgarden|foo\s+fighters|red\s+hot\s+chili|green\s+day|blink[\s._-]*182|"
    r"linkin\s+park|muse|radiohead|oasis|blur|u2|coldplay|depeche\s+mode|the\s+cure|jimi\s+hendrix|"
    r"doors|bon\s+jovi|guns\s+n['\s]?roses|aerosmith|van\s+halen|kiss|rush|genesis|yes|king\s+crimson|"
    r"dream\s+theater|nightwish|sepultura|gojira|mastodon|opeth|in\s+flames|wacken|download\s+festival|"
    r"monsters\s+of\s+rock|woodstock|glastonbury|rock\s+in\s+rio)\b"
)


def classify_concert_route(details, arch_md, ident, filename, raw_title):
    """Prepoznaje koncerte i vraća ('concert', ['Rock i Metal' | 'Pop glazba' | 'Klasika i Jazz'])."""
    g_ids = set(details.get("genre_ids") or [])
    blob = " ".join(
        str(x) for x in [
            ident,
            filename,
            raw_title,
            details.get("orig_title") or "",
            details.get("hr_title") or "",
            details.get("overview_hr") or "",
            (arch_md or {}).get("subject") or "",
            (arch_md or {}).get("description") or "",
        ] if x
    )

    is_concert = False
    if 10402 in g_ids and not (g_ids & NARRATIVE_GENRE_IDS):
        is_concert = True
    elif 10402 in g_ids and re.search(
        r"(?i)\b(?:live\s+at|live\s+in|live\s+from|concert|unplugged|mtv|world\s+tour|symphony|philharmonic|festival|ao\s+vivo)\b",
        blob,
    ):
        is_concert = True

    if not is_concert:
        return None, None

    if CLASSICAL_JAZZ_RE.search(blob):
        return "concert", ["Klasika i Jazz"]
    if ROCK_METAL_RE.search(blob):
        return "concert", ["Rock i Metal"]
    return "concert", ["Pop glazba"]


def direct_json_get(url, params=None, headers=None, timeout=(2.5, 4)):
    """Direktan, neblokirajući HTTP GET bez čekanja na globalne rate-limit lockove."""
    try:
        hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        if headers:
            hdrs.update(headers)
        r = _HTTP_SESSION.get(url, params=params, headers=hdrs, timeout=timeout)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


def resolve_tmdb_hit_multi_source(title_candidates, parsed_y):
    expanded_queries = []
    for cand in title_candidates:
        c1 = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", str(cand)).strip()
        c1 = re.sub(r"\s+", " ", c1)
        for q in (c1, str(cand).strip()):
            if len(q) >= 2 and q.lower() not in {x.lower() for x in expanded_queries}:
                expanded_queries.append(q)

    cand_norms = {normalize_for_exact_title_compare(c) for c in expanded_queries}
    cand_norms.discard("")

    def pick_best_from_tmdb_results(results):
        if not results:
            return None
        scored_hits = []
        for hit in results[:8]:
            if is_future_release(hit.get("release_date") or ""):
                continue
            hit_orig = hit.get("original_title") or ""
            hit_hr = hit.get("title") or ""
            if has_sequel_number_mismatch([hit_orig, hit_hr], *expanded_queries):
                continue
            hit_orig_norm = normalize_for_exact_title_compare(hit_orig)
            hit_hr_norm = normalize_for_exact_title_compare(hit_hr)
            hit_year = extract_year_from_text(hit.get("release_date") or "")
            if parsed_y > 0 and hit_year > 0 and abs(hit_year - parsed_y) > 2:
                continue
            exact_title = 1 if (cand_norms and (hit_orig_norm in cand_norms or hit_hr_norm in cand_norms)) else 0
            year_diff = abs(hit_year - parsed_y) if (parsed_y > 0 and hit_year > 0) else 1
            votes = int(hit.get("vote_count") or 0)
            pop = float(hit.get("popularity") or 0.0)
            scored_hits.append((exact_title, 1 if votes >= 15 else 0, -year_diff, votes, pop, hit))

        if not scored_hits:
            return None
        scored_hits.sort(key=lambda x: (-x[0], -x[1], -x[2], -x[3], -x[4]))
        best_tuple = scored_hits[0]
        if best_tuple[0] == 1 or best_tuple[3] >= 10:
            return best_tuple[5]
        return None

    for q_text in expanded_queries[:2]:
        for lang_code in ("en-US", "hr-HR"):
            params = {
                "api_key": TMDB_API_KEY,
                "query": q_text,
                "language": lang_code,
                "include_adult": "false",
            }
            if parsed_y > 0:
                params["year"] = parsed_y
            res = direct_json_get(f"{TMDB_BASE}/search/movie", params=params)
            chosen = pick_best_from_tmdb_results((res or {}).get("results", []))
            if chosen:
                return chosen, "TMDB"

            if parsed_y > 0:
                params.pop("year", None)
                res_noyear = direct_json_get(f"{TMDB_BASE}/search/movie", params=params)
                chosen = pick_best_from_tmdb_results((res_noyear or {}).get("results", []))
                if chosen:
                    return chosen, "TMDB"

    for q_text in expanded_queries[:2]:
        slug = re.sub(r"[^a-z0-9]+", "_", q_text.lower()).strip("_")
        if not slug:
            continue
        first_ch = slug[0] if "a" <= slug[0] <= "z" else "x"
        imdb_data = direct_json_get(f"https://v3.sg.media-imdb.com/suggestion/{first_ch}/{quote(slug)}.json")
        for item in (imdb_data or {}).get("d", [])[:6]:
            imdb_id = str(item.get("id") or "")
            if not imdb_id.startswith("tt"):
                continue
            qid = str(item.get("qid") or "").lower()
            if qid not in ("movie", "feature", "tvmovie", "video"):
                continue
            iy = int(item.get("y") or 0)
            if parsed_y > 0 and iy > 0 and abs(iy - parsed_y) > 2:
                continue
            if has_sequel_number_mismatch([item.get("l") or ""], *expanded_queries):
                continue
            item_norm = normalize_for_exact_title_compare(item.get("l") or "")
            if cand_norms and item_norm and item_norm not in cand_norms:
                continue
            find_res = direct_json_get(
                f"{TMDB_BASE}/find/{imdb_id}",
                params={"api_key": TMDB_API_KEY, "external_source": "imdb_id", "language": "hr-HR"},
            )
            movie_hits = (find_res or {}).get("movie_results", [])
            if movie_hits:
                return movie_hits[0], f"IMDb:{imdb_id}"

    for q_text in expanded_queries[:1]:
        cine_data = direct_json_get(f"https://v3-cinemeta.strem.io/catalog/movie/top/search={quote(q_text)}.json")
        for meta in (cine_data or {}).get("metas", [])[:5]:
            imdb_id = str(meta.get("imdb_id") or meta.get("id") or "")
            if not imdb_id.startswith("tt"):
                continue
            rel_y = extract_year_from_text(str(meta.get("releaseInfo") or ""))
            if parsed_y > 0 and rel_y > 0 and abs(rel_y - parsed_y) > 2:
                continue
            if has_sequel_number_mismatch([meta.get("name") or ""], *expanded_queries):
                continue
            meta_norm = normalize_for_exact_title_compare(meta.get("name") or "")
            if cand_norms and meta_norm and meta_norm not in cand_norms:
                continue
            find_res = direct_json_get(
                f"{TMDB_BASE}/find/{imdb_id}",
                params={"api_key": TMDB_API_KEY, "external_source": "imdb_id", "language": "hr-HR"},
            )
            movie_hits = (find_res or {}).get("movie_results", [])
            if movie_hits:
                return movie_hits[0], f"Cinemeta:{imdb_id}"

    return None, ""


def fast_verify_stream_playable(url):
    if not url or not str(url).startswith("http"):
        return False
    low = str(url).lower()
    if "archive.org/download/" in low and (low.endswith(".mp4") or low.endswith(".m4v")):
        return True
    try:
        resp = _HTTP_SESSION.head(url, allow_redirects=True, timeout=(2.5, 4))
        if resp.status_code in (200, 206):
            ct = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ct:
                return False
            return True
        if resp.status_code in (403, 404, 410):
            return False
    except Exception:
        pass
    return verify_stream_url_playable(url)


def flush_rejected_buffer(force=False):
    to_send = []
    with mem_lock:
        if len(_REJECTED_BATCH_BUFFER) >= _REJECTED_BUFFER_SIZE or (force and _REJECTED_BATCH_BUFFER):
            to_send = list(_REJECTED_BATCH_BUFFER)
            _REJECTED_BATCH_BUFFER.clear()
    if to_send:
        try:
            supabase_upsert("catalog_items", to_send, "archive_id")
        except Exception:
            pass


def record_rejected_archive_id(ident, title, rel_year, existing_archive_ids):
    if not ident or ident.startswith("http"):
        return
    if isinstance(rel_year, list):
        rel_year = rel_year[0] if rel_year else 0
    try:
        clean_year = int(str(rel_year)[:4]) if rel_year else 0
    except (ValueError, TypeError):
        clean_year = 0

    with mem_lock:
        if ident in existing_archive_ids:
            return
        existing_archive_ids.add(ident)
        _REJECTED_BATCH_BUFFER.append({
            "archive_id": ident,
            "tmdb_id": 0,
            "title": str(title or ident)[:180],
            "media_type": "movie",
            "genres": [],
            "release_year": clean_year,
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
    flush_rejected_buffer(force=False)


def queue_series_candidate_for_tv_sync(ident, raw_title):
    base_ident = str(ident or "").split(",tmdb-")[0].strip()
    if not base_ident or base_ident.startswith("http") or base_ident.startswith("tv_queue:"):
        return
    clean_t, parsed_y = clean_filename_to_title(str(raw_title or base_ident), fallback_to_stem=True)
    row = {
        "archive_id": f"tv_queue:{base_ident}",
        "tmdb_id": 0,
        "title": str(clean_t or raw_title or base_ident)[:180],
        "media_type": "series",
        "genres": [],
        "release_year": int(parsed_y or 0),
        "rating": 0.0,
        "popularity_score": 5000.0,
        "description_hr": base_ident,
        "poster_url": "",
        "backdrop_url": "",
        "stream_url": "",
        "is_featured": False,
        "is_valid": False,
        "tmdb_runtime": 0,
        "archive_runtime": 0,
    }
    try:
        supabase_upsert("catalog_items", [row], "archive_id")
    except Exception:
        pass


APPROVED_HIERARCHY_NODES = [
    ("moviesandfilms", 4),
    ("feature_films", 5),
    ("feature_films_unsorted", 5),
    ("SciFi_Horror", 3),
    ("Comedy_Films", 3),
    ("TheVideoCellarCollection", 3),
    ("feature_films_picfixer", 3),
    ("colorized-movies", 3),
    ("german_cinema", 2),
    ("film_scifi", 3),
    ("collectie_filmcollectief", 3),
    ("laserdiscs", 3),
    ("KINOfilm", 2),
    ("thecosmonaut", 2),
    ("subtitled_movies", 2),
    ("globiansfilmfestival", 2),
    ("misfits-of-film-3am-films", 2),
    ("dvdtray", 4),
    ("dvdtray_inbox", 4),
    ("vhsmovies", 4),
    ("vhsanddvdcollector", 3),
    ("the-vista-group-video", 3),
    ("video-home-system", 3),
    ("vhsmisc", 3),
    ("vhsvault_inbox", 2),
    ("animationandcartoons", 3),
    ("classic_cartoons", 2),
    ("animation_unsorted", 3),
    ("russiananimationcartoons", 2),
    ("saturdaymorningcartoons", 2),
    ("anime", 3),
    ("anime_miscellaneous", 3),
    ("televisionmovies", 3),
    ("popcornproject", 2),
    ("popcornmaker", 3),
    ("foreignlanguagevideos", 2),
    ("SciFi_Films", 3),
    ("westerns", 3),
    ("war_films", 3),
    ("horror_films", 3),
    ("romance_films", 3),
    ("thriller_films", 3),
    ("action_adventure_films", 3),
    ("drama_films", 3),
    ("mystery_films", 3),
]

APPROVED_NODE_IDS = [b for b, _ in APPROVED_HIERARCHY_NODES]

LARGE_FLAT_BUCKETS = [
    "opensource_movies",
    "additional_collections_video",
    "vhsvault",
    "moviesandfilms",
    "feature_films",
    "dvdtray",
]

EXCLUDED_SUBLAYER_RE = re.compile(
    r"(?i)(?:news|cnn|fox[\s._-]*news|msnbc|cspan|election|parliament|senate|"
    r"twitch|tiktok|vlog|podcast|sermon|church|prayer|university|lecture|course|"
    r"olympic|championship|tournament|sports|commercial|trailer|gameplay|speedrun|"
    r"foia|radars|military[\s._-]*data|visual[\s._-]*novel|stock[\s._-]*footage|home[\s._-]*movies|"
    r"karaoke|soundtrack|audio|openings|instructional|elvisvideoclips|silent[\s._-]*film)"
)

PINNED_MULTI_FILE_BUNDLES = [
    "dvdisocollection_202605",
    "james-bond-collection",
    "ISOanimationMoviesDVD",
]

BAD_BUNDLE_PREFIXES = (
    "disc-8_20230612,tmdb-",
    "little-people_202111,tmdb-",
    "dadsarmythecompletecollection,tmdb-",
    "asian-beauties,tmdb-",
    "FFTGTG_Web_DVD,tmdb-",
    "oldhackerinfosecvideos,tmdb-",
    "Grundeinkommen,tmdb-",
    "Opti-Archive,tmdb-",
)

BAD_TITLE_MARKER_RE = re.compile(
    r"(?i)(?:dts\s*blu-ray|music\s*demo\s*disc|demo\s*disc\s*\d+|screen\s*snapshots|"
    r"observational\s*series|persian\s*series|barney'?s?\s+|my\s*little\s*pony\s*live|"
    r"bear\s*in\s*the\s*big\s*blue\s*house\s*live|asian\s*beauties|krotoplaxx|^untitled\b|"
    r"mickey\s*mouse\s*club|hardy\s*boys|broncos\s*vs|seahawks?|soultrain|manlyphall|"
    r"friday\s*night\s*videos|video\s*jukebox|evening\s*magazine|\blive\s+show\b|"
    r"media\s*history|logo\s*history|in\s*different\s*countries|saturday\s*morning\s*cartoons|"
    r"saturday\s*morning\s*simulator|holiday\s*special|photocall|martin\s*ennals\s*award)"
)

NOISY_CANDIDATE_ID_RE = re.compile(
    r"(?i)(?:^(?:ace_\d|taboca_\d|waia_|dora[-_a-z]|bitbbh[-_]|the-wiggles|elmo|"
    r"love-the-earth|fundamentals_|do-the-alphabet|iicadom_|vipernationtv)|"
    r"^(?:img|vid|mov|dsc|dcim)[-_]?\d+)"
)

TV_NEWS_OR_SPORTS_ID_RE = re.compile(
    r"(?i)(?:^(?:tv-|cspan\d*_|foxnews|msnbc|cnn_|bbcnews|aljazeera|wjz-)|"
    r"\b(?:broncos|seahawks|nfl|nba|mlb|nhl|ufc|wwe)\b)"
)

STRICT_EPISODE_RE = re.compile(
    r"(?i)(?:\b\d{1,2}x(?!264\b|265\b|480\b|540\b|576\b|720\b|1080\b)\d{2,3}\b|\bs\d{1,2}e\d{1,3}\b)"
)

EXPLICIT_BUNDLE_FILE_TMDB_MAP = {
    ("james-bond-collection", "james bond 1-33.mp4"): 646,
    ("james-bond-collection", "james bond 1-3.mp4"): 657,
    ("james-bond-collection", "james bond 1-31.mp4"): 658,
    ("james-bond-collection", "james bond 4-61.mp4"): 660,
    ("james-bond-collection", "james bond 4-62.mp4"): 667,
    ("james-bond-collection", "james bond 4-6.mp4"): 668,
    ("james-bond-collection", "james bond 7-91.mp4"): 681,
    ("james-bond-collection", "james bond 7-92.mp4"): 253,
    ("james-bond-collection", "james bond 7-9.mp4"): 682,
    ("james-bond-collection", "james bond 10-121.mp4"): 691,
    ("james-bond-collection", "james bond 10-122.mp4"): 698,
    ("james-bond-collection", "james bond 10-12.mp4"): 699,
    ("james-bond-collection", "james bond 16-18.mp4"): 709,
    ("james-bond-collection", "james bond 16-182.mp4"): 710,
    ("james-bond-collection", "james bond 16-183.mp4"): 714,
    ("james-bond-collection", "james bond 19-211.mp4"): 36643,
    ("james-bond-collection", "james bond 19-212.mp4"): 36669,
    ("james-bond-collection", "james bond 19-21.mp4"): 36557,
    ("dvdisocollection_202605", "austinpowers/austinpowers.mp4"): 816,
    ("dvdisocollection_202605", "austinpowers2/austinpowers2.mp4"): 817,
    ("dvdisocollection_202605", "goldmember/goldmember28.mp4"): 818,
    ("dvdisocollection_202605", "blazing_saddles_special_editio/blazing_saddles_special_editio.mp4"): 11072,
    ("dvdisocollection_202605", "jaws/jaws1.mp4"): 578,
    ("dvdisocollection_202605", "madmax/madmax.mp4"): 9659,
    ("dvdisocollection_202605", "madmax/madmax2.mp4"): 8810,
    ("dvdisocollection_202605", "madmax/madmax3.mp4"): 9355,
    ("dvdisocollection_202605", "mousehunt/mousehunt.mp4"): 11584,
    ("dvdisocollection_202605", "priscilla_qotd_p4/priscilla_qotd_p4.mp4"): 2759,
    ("dvdisocollection_202605", "star_wars_episode_v/star_wars_episode_v.mp4"): 1891,
    ("dvdisocollection_202605", "the_exorcist_2000/the_exorcist_2000.mp4"): 9552,
    ("isoanimationmoviesdvd", "aladindisco1.mp4"): 812,
    ("isoanimationmoviesdvd", "et.mp4"): 601,
    ("isoanimationmoviesdvd", "las locuras del emperador.mp4"): 11688,
    ("isoanimationmoviesdvd", "monstruossa.mp4"): 585,
}

BUNDLE_NOISE_RE = re.compile(
    r"(?i)(?:olympic|berkeley|lecture|course|seminar|webcast|podcast|news|cnn|fox[\s._-]*news|"
    r"twitch|tiktok|vlog|sermon|church|prayer|symphony|orchestra|sonata|championship|tournament|"
    r"football|basketball|swimming|gymnastics|athletics|gameplay|speedrun|walkthrough|"
    r"apollo\d*|onboard[\s._-]*film|natureexplorers|youtube[\s._-]*channel|fox[\s._-]*kids|"
    r"tgif|woc\b|vh1|mtv|pbs|bbc|cbs|nbc|abc[\s._-]*beakman|visual[\s._-]*novel|"
    r"\b\d+\s*of\s*\d+\b|series\b|season\b|episode\b|election[\s._-]*coverage|"
    r"templeos|foia|norad|infosec|hacker|fansub|blackadder|dadsarmy|pbj-otter|"
    r"asian[\s._-]*beauties|demo[\s._-]*disc|little[\s._-]*people|barney|debates\d*|"
    r"openlibrary|opti-archive)"
)

EXPLICIT_JUNK_RE = re.compile(
    r"(?i)(?:\b(?:trailer|sample|teaser|camrip|telesync|telecine|"
    r"screener|dvdscr|workprint|featurette|parody|rifftrax|mockbuster|"
    r"commentary|walkthrough|longplay|gameplay|playthrough|speedrun|"
    r"ps2|ps3|ps4|gamecube|xbox|nintendo|wii|pcsx2|dolphin|emulator|"
    r"wrestling|stardom|tjpw|seadlinnng|oz\s+academy|marvelous\s+10th|"
    r"handjob|blowjob|femdom|joi|cei|giantess|smeg[\s._-]*outs|smeg[\s._-]*ups|outtakes|gag[\s._-]*reel)\b|"
    r"watch[\s._-]*along|audio[\s._-]*commentary|director'?s?[\s._-]*commentary|"
    r"holiday[\s._-]+special|making[\s._-]+of|"
    r"behind[\s._-]+the[\s._-]+scenes|fan[\s._-]*(?:film|edit)|"
    r"pencil[\s._-]*test|shot[\s._-]*demo|test[\s._]*footage|no[\s._-]+memory[\s._-]+card)"
)

GENERIC_CAMERA_OR_RIP_FILENAME_RE = re.compile(
    r"(?i)^(?:img|vid|mov|dsc|dcim|title|dvd[\s._-]*video|video|screen[\s._-]*recording|"
    r"snapsave|rumble|original|m4v\d+|nveexport|[a-z]\d+[\s._-]*t\d+|\d+[\s._-]*\d+|"
    r"[0-9a-f]{12,}|[a-z0-9]{10,})$"
)

SPECIAL_EDITION_RE = re.compile(
    r"(?i)\b(?:remastered|restored|colorized|extended|unrated|uncut|redux|"
    r"director'?s?\s*cut|special\s*edition|alternative\s*edition|criterion)\b"
)

DUNE_1984_MARKER_RE = re.compile(
    r"(?i)\b(?:1984|lynch|redux|fanedit|complete[\s._-]*saga|alternative[\s._-]*edition)\b"
)

EX_YU_LANGS = getattr(sc, "EX_YU_ORIGINAL_LANGS", {"hr", "sr", "sh", "bs", "sl", "mk"})
_GENRES_ACCEPTS_ORIG_LANG = "orig_lang" in inspect.signature(determine_primary_genres).parameters

EX_YU_DETECTION_KEYWORDS = (
    "zagreb film", "jadran film", "avala film", "centar film", "sutjeska film",
    "bosna film", "vardar film", "triglav film", "vesna film", "dunav film",
    "zvezda film", "adriatic film", "croatia film", "rtv zagreb", "rtv beograd",
    "tv titograd", "rtv sarajevo", "rtv ljubljana", "yugoslavia", "jugoslavija",
    "jugoslovenski", "jugoslavenski", "hrvatski film", "srpski film",
    "domaci film", "domaći film", "ex-yu", "ex yu", "baltazar", "balthazar",
    "šegrt hlapić", "segrt hlapic", "čudesna šuma", "cudesna suma",
    "čarobnjakov šešir", "carobnjakov sesir", "surogat"
)

_STOP_WORDS = {"the", "a", "an", "of", "and", "in", "on", "to", "for", "part", "ii", "iii", "iv", "i", "s", "full", "movie", "512kb", "1080p", "720p", "480p", "mp4", "mkv", "ia", "xvid", "divx", "1cd", "2cd", "unknown", "bluray", "bdrip", "webrip", "dvdrip"}
_SHORT_NUM_TOKENS = {"8", "9", "12"}


def _tokenize_words(text):
    if not text:
        return set()
    decoded = unquote(str(text)).replace("½", " 1 2 ").replace("¼", " 1 4 ").replace("¾", " 3 4 ")
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", decoded)
    spaced = re.sub(r"([a-zA-Z])(\d)", r"\1 \2", spaced)
    cleaned = re.sub(r"[\W_]+", " ", spaced.lower()).strip()
    tokens = [w for w in cleaned.split() if w not in _STOP_WORDS]
    long_tokens = {w for w in tokens if len(w) >= 3 or w in _SHORT_NUM_TOKENS}
    if long_tokens:
        return long_tokens
    return {w for w in tokens if len(w) >= 2}


def _word_prefixes(words):
    return {w[:4] for w in words if len(w) >= 4} | {w for w in words if len(w) < 4}


def extract_clean_film_year_from_filename(text):
    if not text:
        return 0
    s = unquote(str(text))
    s = re.sub(r"\b20\d{2}[-_]\d{2}(?:[-_]\d{2})?\b", " ", s)
    s = re.sub(r"\b20\d{6}\b", " ", s)
    s = re.sub(r"_20\d{4,6}\b", " ", s)
    s = re.sub(r"(?i)\b(?:1080p|720p|480p|2160p|x264|x265|h264|h265)\b", " ", s)
    m = re.search(r"(?:^|[\s._(\[-])(19\d{2}|20\d{2})(?:$|[\s._)\]-])", s)
    return int(m.group(1)) if m else 0


def is_explicit_junk_item(ident, raw_title, extra_text=""):
    blob = f"{ident} {raw_title} {extra_text}"
    if EX_YU_DETECTION_KEYWORDS and any(kw in blob.lower() for kw in EX_YU_DETECTION_KEYWORDS):
        return False
    if STRICT_EPISODE_RE.search(blob) or TV_NEWS_OR_SPORTS_ID_RE.search(str(ident or "")) or TV_NEWS_OR_SPORTS_ID_RE.search(str(raw_title or "")):
        return True
    if NOISY_CANDIDATE_ID_RE.search(str(ident or "")):
        return True
    return bool(EXPLICIT_JUNK_RE.search(blob))


def is_runtime_mismatch(tmdb_mins, arch_mins, is_short_allowed=False, size_mb=0, rel_year=0):
    t_mins = int(tmdb_mins or 0)
    a_mins = int(arch_mins or 0)
    s_mb = float(size_mb or 0)
    yr = int(rel_year or 0)

    if a_mins <= 0:
        if not is_short_allowed and t_mins >= 75 and 0 < s_mb < 350:
            return True
        return False

    if t_mins >= 65:
        min_ok = int(t_mins * 0.72)
        # Dopušta integralna / Director's Cut / TV izdanja (npr. Bilo jednom u Americi 217 min vs 139 min, Pasja oporuka 157 min vs 102 min),
        # ali i dalje odbija kompletne trilogije u jednom fajlu (> 245 min ili > 1.65x)
        max_ok = max(int(t_mins * 1.35), min(245, int(t_mins * 1.65)))
        return not (min_ok <= a_mins <= max_ok)

    # Nijemi klasici prije 1930. (npr. His First Flame 1927. od 46 min) imaju niži prag trajanja
    min_silent_or_feature = 40 if (0 < yr < 1930) else 48
    if not is_short_allowed and a_mins < min_silent_or_feature:
        return True
    return False


def _title_acronym(text):
    words = [w for w in re.sub(r"[\W_]+", " ", unquote(str(text or "")).lower()).split() if w]
    if len(words) < 2:
        return ""
    return "".join(w[0] for w in words)


def verify_multilayer_title_and_file(chosen_filename, ident, arch_md, expected_titles, rel_year=0, details=None):
    arch_title = str((arch_md or {}).get("title") or "")
    arch_creator = str((arch_md or {}).get("creator") or "")
    arch_desc = str((arch_md or {}).get("description") or "")

    if has_sequel_number_mismatch(expected_titles, ident, arch_title, chosen_filename or ""):
        return False

    if rel_year > 0:
        file_y = extract_clean_film_year_from_filename(chosen_filename or "")
        title_y = extract_clean_film_year_from_filename(arch_title)
        explicit_y = file_y or title_y
        if explicit_y > 0 and abs(explicit_y - rel_year) > 1:
            return False

    if STRICT_EPISODE_RE.search(f"{arch_title} {chosen_filename or ''}"):
        return False

    expected_words = set()
    expected_acronyms = set()
    for t in expected_titles:
        expected_words |= _tokenize_words(t)
        acr = _title_acronym(t)
        if len(acr) >= 3:
            expected_acronyms.add(acr)
    expected_prefixes = _word_prefixes(expected_words)

    arch_meta_words = _tokenize_words(f"{arch_title} {ident}")
    arch_meta_prefixes = _word_prefixes(arch_meta_words)
    item_meta_matches = bool(expected_prefixes and arch_meta_prefixes and (expected_prefixes & arch_meta_prefixes))

    if expected_prefixes and arch_meta_prefixes and not item_meta_matches:
        desc_words = _tokenize_words(f"{arch_desc} {arch_creator}")
        desc_prefixes = _word_prefixes(desc_words)
        year_ok = (rel_year > 0 and str(rel_year) in f"{arch_title} {chosen_filename or ''}")
        if not (year_ok and (expected_prefixes & desc_prefixes)):
            return False

    if not chosen_filename:
        return True

    stem = unquote(os.path.splitext(os.path.basename(chosen_filename))[0]).strip()
    stem_tokens = _tokenize_words(stem)

    if not stem_tokens or GENERIC_CAMERA_OR_RIP_FILENAME_RE.match(stem):
        return item_meta_matches

    if item_meta_matches and expected_acronyms and (stem_tokens & expected_acronyms):
        return True

    shortest_expected = min((_tokenize_words(t) for t in expected_titles if _tokenize_words(t)), key=len, default=set())
    if len(shortest_expected) == 1 and len(stem_tokens) >= 4:
        credit_blob = f"{arch_desc} {arch_creator}".lower()
        credits_ok = False
        if details:
            for person in (details.get("directors") or []) + (details.get("cast") or [])[:4]:
                surname = str(person).strip().split()[-1].lower() if str(person).strip() else ""
                if len(surname) >= 4 and surname in credit_blob:
                    credits_ok = True
                    break
        if not credits_ok:
            return False

    ref_words = expected_words | _tokenize_words(f"{ident} {arch_title}")
    ref_prefixes = _word_prefixes(ref_words)
    if not ref_prefixes:
        return True

    stem_prefixes = _word_prefixes(stem_tokens)
    if stem_prefixes & ref_prefixes:
        return True

    if item_meta_matches and rel_year > 0 and str(rel_year) in f"{arch_title} {ident}":
        return True

    return False


def is_mismatched_modern_dune(tmdb_id, *texts):
    if int(tmdb_id or 0) not in (438631, 693134):
        return False
    blob = " ".join(str(t) for t in texts if t)
    return bool(DUNE_1984_MARKER_RE.search(blob))


def estimate_source_quality_tier(ident, stream_url="", title=""):
    blob = f"{ident} {stream_url} {title}"
    return compute_aspect_tier(blob)


def is_special_or_remastered_edition(ident, stream_url="", title=""):
    blob = f"{ident} {stream_url} {title}"
    return bool(EXTENDED_CUT_TAG_RE.search(blob) or SPECIAL_EDITION_RE.search(blob))


def build_movie_version_maps(all_movie_rows):
    version_counts = {}
    best_tiers = {}
    has_mp4_map = {}
    tmdb_versions = {}
    for row in all_movie_rows:
        if not row.get("is_valid", True):
            continue
        mid = int(row.get("tmdb_id") or 0)
        if mid <= 0:
            continue
        version_counts[mid] = version_counts.get(mid, 0) + 1
        s_url = str(row.get("stream_url") or "")
        arch_id = str(row.get("archive_id") or "")
        fn_guess = unquote(s_url.split("/")[-1]) if "/" in s_url else arch_id
        q_est = compute_true_quality_score(fn_guess)
        pop_val = float(row.get("popularity_score") or 0.0)
        tmdb_versions.setdefault(mid, []).append({
            "archive_id": arch_id,
            "quality_score": q_est,
            "pop_score": pop_val,
        })
        if s_url.lower().split("?")[0].endswith((".mp4", ".m4v")):
            has_mp4_map[mid] = True
        tier = estimate_source_quality_tier(arch_id, s_url, row.get("title") or "")
        if tier > best_tiers.get(mid, -1):
            best_tiers[mid] = tier

    for mid in tmdb_versions:
        tmdb_versions[mid].sort(key=lambda x: (x["quality_score"], x["pop_score"]), reverse=True)
    return version_counts, best_tiers, has_mp4_map, tmdb_versions


def can_accept_movie_candidate(
    mid,
    tmdb_version_counts,
    tmdb_best_tier,
    candidate_tier=None,
    is_special=False,
    tmdb_has_mp4=None,
    is_mp4_fallback=False,
    tmdb_versions=None,
    cand_q_score=None,
):
    if mid <= 0:
        return True
    count = tmdb_version_counts.get(mid, 0)
    if count == 0:
        return True
    if is_mp4_fallback and tmdb_has_mp4 is not None and not tmdb_has_mp4.get(mid, False):
        return count < (MAX_VERSIONS_PER_MOVIE + 1)

    if tmdb_versions is not None and count >= MAX_VERSIONS_PER_MOVIE:
        existing_vers = tmdb_versions.get(mid) or []
        if existing_vers and cand_q_score is not None:
            return cand_q_score > existing_vers[-1]["quality_score"]
        return False

    current_best = tmdb_best_tier.get(mid, 1)
    if current_best == 0:
        if candidate_tier is None:
            return True
        return candidate_tier > 0 or is_special
    if count >= MAX_VERSIONS_PER_MOVIE:
        return False
    if candidate_tier is None:
        return True
    return (candidate_tier >= current_best) or is_special


def retire_vhs_rows_for_tmdb(mid, new_arch_id, rel_year, all_movie_rows, tmdb_version_counts, tmdb_versions=None):
    if mid <= 0 or (rel_year > 0 and rel_year < MIN_MOVIE_YEAR):
        return 0
    rows_to_retire = []
    with mem_lock:
        for row in all_movie_rows:
            if not row.get("is_valid", True):
                continue
            if int(row.get("tmdb_id") or 0) != mid:
                continue
            r_ident = row.get("archive_id") or ""
            if not r_ident or r_ident == new_arch_id:
                continue
            base_ident = r_ident.split(",tmdb-")[0].strip()
            if base_ident in CURATED_ARCHIVE_IDS:
                continue
            r_tier = estimate_source_quality_tier(r_ident, row.get("stream_url") or "", row.get("title") or "")
            if r_tier == 0:
                row["is_valid"] = False
                if tmdb_version_counts.get(mid, 0) > 0:
                    tmdb_version_counts[mid] -= 1
                if tmdb_versions is not None and mid in tmdb_versions:
                    tmdb_versions[mid] = [v for v in tmdb_versions[mid] if v["archive_id"] != r_ident]
                rows_to_retire.append((row["id"], row.get("title") or "", r_ident))

    for row_id, r_title, r_ident in rows_to_retire:
        try:
            supabase_patch_row("catalog_items", row_id, {"is_valid": False})
            print(f"  🗑 Uklonjen stari VHS/4:3 rip nakon pronalaska bolje verzije: {r_title} ({r_ident})", flush=True)
        except Exception:
            pass

    return len(rows_to_retire)


def check_ex_yu(*texts, orig_lang=""):
    if orig_lang and orig_lang.lower() in EX_YU_LANGS:
        return True
    blob = " ".join(str(t) for t in texts if t).lower()
    return any(kw in blob for kw in EX_YU_DETECTION_KEYWORDS)


def resolve_movie_genres(details, final_title, hint_genre=None):
    rel_year = extract_year_from_text(details.get("release_date") or "")
    genres = determine_primary_genres(
        details["genre_ids"],
        details["companies"],
        details["orig_title"],
        final_title,
        details["overview_hr"],
        hint_genre,
        orig_lang=details.get("original_language", ""),
        countries=details.get("countries"),
        rel_year=rel_year,
        vote_average=details.get("vote_average", 0.0),
        has_backdrop=bool(details.get("backdrop_path")),
    )
    orig_lang = details.get("original_language", "")
    is_ex_yu = (
        hint_genre in ("Ex-Yu filmovi", "Ex-Yu klasici", "Ex-Yu crtići")
        or check_ex_yu(details["orig_title"], final_title, " ".join(details["companies"]), orig_lang=orig_lang)
    )
    if is_ex_yu:
        is_anim = 16 in (details.get("genre_ids") or [])
        tag = "Ex-Yu crtići" if is_anim else "Ex-Yu filmovi"
        if tag not in genres:
            genres = [tag] + genres if not is_anim else genres + [tag]
    return genres[:3]


def fetch_child_collections(parent_col_id, rows=75):
    data = direct_json_get(
        "https://archive.org/advancedsearch.php",
        params={
            "q": f"collection:{parent_col_id} AND mediatype:collection",
            "fl[]": ["identifier", "title", "downloads"],
            "sort[]": "downloads desc",
            "rows": rows,
            "page": 1,
            "output": "json",
        },
        timeout=(2.5, 4),
    )
    children = []
    for doc in (data or {}).get("response", {}).get("docs", []):
        ident = (doc.get("identifier") or "").strip()
        if not ident or ident.lower() == parent_col_id.lower():
            continue
        raw_t = doc.get("title") or ident
        if isinstance(raw_t, list):
            raw_t = raw_t[0]
        children.append((ident, str(raw_t)))
    return children


def map_approved_movie_subtrees(deadline_ts):
    if time.monotonic() > deadline_ts:
        return []

    seen = {b.lower() for b in APPROVED_NODE_IDS}
    sub_layer = []

    core_parents = [
        "moviesandfilms", "feature_films", "animationandcartoons",
        "vhsmovies", "dvdtray", "anime"
    ]
    other_nodes = [n for n in APPROVED_NODE_IDS if n not in core_parents]
    parents_to_query = core_parents + random.sample(other_nodes, k=min(10, len(other_nodes)))

    with ThreadPoolExecutor(max_workers=6) as pool:
        for children in pool.map(lambda cid: fetch_child_collections(cid, rows=75), parents_to_query):
            for ident, title in children:
                low = ident.lower()
                if low in seen:
                    continue
                if EXCLUDED_SUBLAYER_RE.search(f"{ident} {title}"):
                    continue
                seen.add(low)
                sub_layer.append((ident, title))

    return sub_layer


EX_YU_ARCHIVE_QUERIES = [
    'mediatype:(movies OR web) AND language:(Croatian OR Serbian OR "Serbo-Croatian" OR Bosnian OR Slovenian OR Macedonian OR hrv OR srp OR scr OR bos OR slv OR mac) AND -subject:news AND -subject:trailer',
    'mediatype:(movies OR web) AND (subject:(Yugoslavia OR Yugoslav OR "Yugoslav cinema" OR "Zagreb Film" OR "Jadran Film" OR "Avala Film" OR "Centar Film" OR "Sutjeska Film" OR "Bosna Film" OR "Vardar Film" OR "Triglav Film" OR "Croatia Film" OR "ex-yu" OR "domaci film" OR "domaći film") OR creator:("Zagreb Film" OR "Jadran Film" OR "Avala Film" OR "Centar Film" OR "Sutjeska Film" OR "Bosna Film" OR "Vardar Film" OR "Triglav Film" OR "Croatia Film")) AND -subject:news AND -subject:trailer',
]

EX_YU_MOVIE_SEEDS = [
    "Ko to tamo peva", "Maratonci trče počasni krug", "Balkanski špijun",
    "Dom za vešanje", "Otac na službenom putu", "Underground",
    "Crna mačka, beli mačor", "Sjećaš li se Dolly Bell?", "Valter brani Sarajevo",
    "Bitka na Neretvi", "Kozara", "Sutjeska", "Most", "Otpisani", "Povratak otpisanih",
    "Tko pjeva zlo ne misli", "Vlak u snijegu", "Družba Pere Kvržice",
    "Vuk samotnjak", "Kapetan Mikula Mali", "Ne okreći se, sine", "H-8", "Breza", "Lisice",
    "Glembajevi", "Kiklop", "Sokol ga nije volio",
    "Samo jednom se ljubi", "U raljama života", "Štefica Cvek u raljama života",
    "Kako je počeo rat na mom otoku", "Maršal", "Karaula", "Metastaze",
    "Ljudožder vegetarijanac", "Fine mrtve djevojke", "Šuma summarum", "Svećenikova djeca",
    "Osmi povjerenik", "Dnevnik Diane Budisavljević", "Ničija zemlja", "Gori vatra", "Grbavica", "Quo Vadis, Aida?",
    "Lepota poroka", "Čudo neviđeno", "U ime naroda", "Davitelj protiv davitelja",
    "Nacionalna klasa", "Specijalno vaspitanje", "Varljivo leto '68",
    "Sabirni centar", "Mi nismo anđeli", "Lepa sela lepo gore", "Rane",
    "Munje!", "Kad porastem biću Kengur", "Mrtav 'ladan", "Zona Zamfirova", "Ivkova slava",
    "Montevideo, Bog te video!", "Vidimo se u Montevideu!", "Južni vetar", "Parada",
    "Tesna koža", "Žikina dinastija", "Lude godine", "Hajde da se volimo",
    "Majstori, majstori", "Skupljači perja", "Kad budem mrtav i beo",
    "Banović Strahinja", "Okupacija u 26 slika", "Pad Italije", "Večernja zvona",
    "Kuduz", "Gluvi barut", "Čudesna šuma", "Čarobnjakov šešir",
    "Čudnovate zgode šegrta Hlapića", "Cvrčak i mravica", "Gosti iz galaksije", "Izbavitelj",
    "Ritam zločina", "Profesionalac"
]

TMDB_DISCOVER_GENRE_SEEDS = [
    ("37", "Vestern", 25),
    ("27", "Horor", 35),
    ("10752", "Ratni", 25),
    ("878", "Sci-Fi klasici", 35),
    ("80", "Krimi", 40),
    ("53", "Triler i misterija", 40),
    ("9648", "Triler i misterija", 35),
    ("35", "Komedija", 45),
    ("10749", "Romantični", 30),
    ("28", "Akcija i avantura", 40),
    ("12", "Akcija i avantura", 40),
    ("18", "Drama", 50),
]

CULT_AND_ANIMATION_SEEDS = [
    "Dune: Part One", "Dune: Part Two", "Star Wars: Episode IV - A New Hope",
    "The Empire Strikes Back", "Return of the Jedi",
    "2010: The Year We Make Contact", "Hair", "Footloose",
    "Dirty Dancing", "Grease", "Saturday Night Fever", "Flashdance", "Fame",
    "The Blues Brothers", "The Rocky Horror Picture Show", "Cabaret", "All That Jazz",
    "Blade Runner", "Alien", "Aliens", "The Terminator", "Terminator 2: Judgment Day",
    "Back to the Future", "Back to the Future Part II", "Back to the Future Part III",
    "Raiders of the Lost Ark", "Indiana Jones and the Temple of Doom",
    "Indiana Jones and the Last Crusade", "The Matrix", "Jurassic Park",
    "E.T. the Extra-Terrestrial", "Close Encounters of the Third Kind",
    "A Clockwork Orange", "The Shining", "Full Metal Jacket",
    "Barry Lyndon", "Eyes Wide Shut", "Apocalypse Now", "The Godfather",
    "The Godfather Part II", "Goodfellas", "Taxi Driver", "Raging Bull", "Casino",
    "Pulp Fiction", "Reservoir Dogs", "Jackie Brown", "Scarface", "Carlito's Way",
    "Heat", "The Shawshank Redemption", "Forrest Gump", "Schindler's List",
    "Fight Club", "Se7en", "The Silence of the Lambs", "Gladiator", "Braveheart",
    "Ghostbusters", "The Fifth Element", "Total Recall", "RoboCop", "Starship Troopers",
    "Mad Max", "Mad Max 2", "Stalker", "Solaris", "Brazil",
    "Twelve Monkeys", "The Thing", "Escape from New York", "They Live",
    "Big Trouble in Little China", "The Abyss", "Predator", "Die Hard",
    "Lethal Weapon", "First Blood", "Rocky", "Rocky II", "Platoon", "The Deer Hunter",
    "One Flew Over the Cuckoo's Nest", "Amadeus", "Chinatown", "The French Connection",
    "Unforgiven", "True Grit",
    "Spider-Man: Into the Spider-Verse", "Spider-Man: Across the Spider-Verse",
    "The Aristocats", "Robin Hood", "The Rescuers",
    "The Fox and the Hound", "The Great Mouse Detective", "Oliver & Company",
    "The Little Mermaid", "Beauty and the Beast", "Aladdin", "The Lion King",
    "Pocahontas", "The Hunchback of Notre Dame", "Hercules", "Mulan", "Tarzan",
    "The Emperor's New Groove", "Atlantis: The Lost Empire", "Lilo & Stitch",
    "Treasure Planet", "Brother Bear", "Tangled", "Wreck-It Ralph", "Frozen",
    "Big Hero 6", "Zootopia", "Moana", "Encanto", "The Nightmare Before Christmas",
    "Who Framed Roger Rabbit", "Toy Story", "A Bug's Life",
    "Toy Story 2", "Monsters, Inc.", "Finding Nemo", "The Incredibles", "Cars",
    "Ratatouille", "WALL-E", "Up", "Toy Story 3", "Brave", "Inside Out",
    "Finding Dory", "Coco", "Incredibles 2", "Toy Story 4", "Soul", "Luca",
    "Spirited Away", "My Neighbor Totoro", "Princess Mononoke", "Howl's Moving Castle",
    "Kiki's Delivery Service", "Castle in the Sky", "Ponyo", "Grave of the Fireflies",
    "Shrek", "Shrek 2", "Madagascar", "Kung Fu Panda", "How to Train Your Dragon",
    "Ice Age", "Despicable Me", "The Iron Giant", "Coraline", "Corpse Bride",
    "Anastasia", "The Prince of Egypt", "The Land Before Time", "An American Tail",
    "All Dogs Go to Heaven", "The Secret of NIMH", "Akira", "Ghost in the Shell",
    "Watership Down", "Heavy Metal"
]

CURATED_MOVIE_EXCEPTIONS = [
    {
        "archive_ids": ["dune-david-lynch-1984"],
        "archive_query": 'title:"Dune" AND year:1984 AND mediatype:movies AND -title:redux AND -title:saga',
        "tmdb_id": 841,
        "custom_title": "Dina (1984)",
        "min_mins": 115,
        "pop_bonus": 4200.0,
    },
    {
        "archive_ids": [
            "dune-1984-alternative-edition-redux-fanedit-mkv-flac-subs",
            "dune-1984-alternative-edition-redux-fanedit",
        ],
        "archive_query": 'title:"Dune" AND title:"Alternative Edition Redux" AND mediatype:movies',
        "tmdb_id": 841,
        "custom_title": "Dina - Alternative Edition Redux (1984)",
        "min_mins": 150,
        "pop_bonus": 4100.0,
    },
    {
        "archive_ids": ["DuneTheCompleteSagaVimeo"],
        "archive_query": 'title:"Dune" AND title:"Complete Saga" AND mediatype:movies',
        "tmdb_id": 841,
        "custom_title": "Dina - The Complete Saga (1984)",
        "min_mins": 150,
        "pop_bonus": 4000.0,
    },
]

CURATED_ARCHIVE_IDS = {
    "dune-david-lynch-1984",
    "dune-1984-alternative-edition-redux-fanedit-mkv-flac-subs",
    "dune-1984-alternative-edition-redux-fanedit",
    "DuneTheCompleteSagaVimeo",
}


def run_batched_with_deadline(items, worker_fn, deadline_ts, max_workers=6, batch_size=12, batch_timeout=25):
    item_list = list(items)
    pool = ThreadPoolExecutor(max_workers=max_workers)
    try:
        for start_idx in range(0, len(item_list), batch_size):
            if time.monotonic() > deadline_ts:
                return True
            chunk = item_list[start_idx:start_idx + batch_size]
            futures = [pool.submit(worker_fn, x) for x in chunk]
            timed_out = 0
            try:
                for fut in as_completed(futures, timeout=min(batch_timeout, max(1.5, deadline_ts - time.monotonic()))):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                timed_out = sum(1 for f in futures if not f.done())
                for f in futures:
                    f.cancel()
            if timed_out >= max(4, batch_size // 2):
                pool.shutdown(wait=False, cancel_futures=True)
                global _HTTP_SESSION
                _HTTP_SESSION = _create_fresh_http_session()
                pool = ThreadPoolExecutor(max_workers=max_workers)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return time.monotonic() > deadline_ts


def extract_archive_title_candidates(raw_title, ident):
    raw_str = str(raw_title or "").strip()
    year_in_title = extract_clean_film_year_from_filename(raw_str) or extract_clean_film_year_from_filename(ident)

    trimmed_sep = re.split(r"\s+(?:-|–|—|\||/)\s+", raw_str, maxsplit=1)[0].strip()
    trimmed_credit = re.split(
        r"(?i)\s+(?:directed\s+by|dir\.?|starring|feat\.?|with|avec)\b",
        trimmed_sep,
        maxsplit=1
    )[0].strip()

    clean_ident_str = re.sub(r"(?i)^popcornarchive[-_]+", "", ident)
    clean_ident_str = re.sub(r"([a-z])([A-Z])", r"\1 \2", clean_ident_str).replace("-", " ").replace("_", " ")

    candidates = []
    for variant in (trimmed_credit, trimmed_sep, raw_str, clean_ident_str):
        cleaned, y = clean_filename_to_title(variant)
        if cleaned and len(cleaned) >= 2 and cleaned not in candidates:
            candidates.append(cleaned)
        if not year_in_title and y:
            year_in_title = y

    if len(candidates) >= 2:
        c0_low = candidates[0].lower()
        c_ident_low = candidates[-1].lower()
        if c0_low in c_ident_low and not c_ident_low.startswith(c0_low) and len(candidates[-1]) > len(candidates[0]):
            ident_front = re.split(rf"(?i)\b{re.escape(candidates[0])}\b", candidates[-1], maxsplit=1)[0].strip(" -–—.")
            if len(ident_front) >= 3 and ident_front not in candidates:
                candidates.insert(0, ident_front)

    return candidates, year_in_title


def sync_curated_movie_exceptions(
    all_movie_rows,
    existing_archive_ids,
    seen_tmdb_ids,
    seen_title_years,
    tmdb_version_counts,
    tmdb_best_tier,
    tmdb_has_mp4,
    tmdb_versions
):
    for row in all_movie_rows:
        if not row.get("is_valid", True):
            continue
        mid = int(row.get("tmdb_id") or 0)
        if mid in (438631, 693134) and is_mismatched_modern_dune(
            mid, row.get("archive_id") or "", row.get("stream_url") or "", row.get("title") or ""
        ):
            supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
            row["is_valid"] = False
            if tmdb_version_counts.get(mid, 0) > 0:
                tmdb_version_counts[mid] -= 1
            print(
                f"  ✕ Uklonjen pogrešan upar Dine (1984. pod 2021./2024.): {row.get('title')} ({row.get('archive_id')})",
                flush=True
            )

    rows_by_arch_id = {
        str(r.get("archive_id") or "").strip(): r
        for r in all_movie_rows
        if r.get("archive_id")
    }

    details = get_tmdb_movie_details(841)
    if not details:
        return

    curated_tmdb_to_mark = set()

    for item in CURATED_MOVIE_EXCEPTIONS:
        mid = item["tmdb_id"]
        final_title = item["custom_title"].strip() or details["hr_title"]
        rel_year = extract_year_from_text(details["release_date"]) or 1984
        genres = resolve_movie_genres(details, final_title, "Sci-Fi klasici")
        if "Sci-Fi klasici" not in genres:
            genres = ["Sci-Fi klasici"] + genres[:2]

        existing_row = None
        for cand_id in item["archive_ids"]:
            if cand_id in rows_by_arch_id:
                existing_row = rows_by_arch_id[cand_id]
                break

        if existing_row and (existing_row.get("stream_url") or "").startswith("http"):
            if (
                not existing_row.get("is_valid", True)
                or existing_row.get("title") != final_title
                or "Sci-Fi klasici" not in (existing_row.get("genres") or [])
            ):
                supabase_patch_row(
                    "catalog_items",
                    existing_row["id"],
                    {
                        "tmdb_id": mid,
                        "title": final_title,
                        "genres": genres,
                        "release_year": rel_year,
                        "popularity_score": float(details["popularity"]) * 100.0 + item["pop_bonus"],
                        "is_valid": True,
                    }
                )
                existing_row["is_valid"] = True
                print(f"  + Vraćeno odobreno izdanje Dine 1984: {final_title}", flush=True)
            curated_tmdb_to_mark.add(mid)
            continue

        resolved_ident = ""
        for cand_id in item["archive_ids"]:
            videos_test, _ = get_archive_item_details(cand_id, min_size_mb=250, allow_mkv=True)
            if videos_test:
                resolved_ident = cand_id
                break

        if not resolved_ident:
            data = direct_json_get(
                "https://archive.org/advancedsearch.php",
                params={
                    "q": item["archive_query"],
                    "fl[]": ["identifier", "title", "downloads"],
                    "sort[]": "downloads desc",
                    "rows": 3,
                    "output": "json"
                }
            )
            docs = (data or {}).get("response", {}).get("docs", [])
            if docs:
                resolved_ident = docs[0].get("identifier") or ""

        if not resolved_ident:
            continue

        videos, _ = get_archive_item_details(resolved_ident, min_size_mb=250, allow_mkv=True)
        min_mins = item.get("min_mins", 115)
        long_videos = [
            v for v in videos
            if v.get("duration_mins", 0) >= min_mins
            or (v.get("duration_mins", 0) == 0 and v.get("size_mb", 0) >= 900)
        ]
        if not long_videos:
            continue

        best = pick_best_video_file(long_videos)
        if not fast_verify_stream_playable(best["stream_url"]):
            continue

        pop_val = compute_hollywood_popularity_score(details, rel_year, best.get("quality_score") or 50) + float(item.get("pop_bonus") or 0.0)
        row = {
            "archive_id": resolved_ident,
            "tmdb_id": mid,
            "title": final_title,
            "media_type": "movie",
            "genres": genres,
            "release_year": rel_year,
            "rating": sanitize_tmdb_rating(details),
            "popularity_score": pop_val,
            "description_hr": details["overview_hr"],
            "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}" if details["poster_path"] else "",
            "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
            "stream_url": best["stream_url"],
            "is_featured": False,
            "is_valid": True,
            "tmdb_runtime": details["runtime"],
            "archive_runtime": best["duration_mins"]
        }
        supabase_upsert("catalog_items", [row], "archive_id")
        existing_archive_ids.add(resolved_ident)
        curated_tmdb_to_mark.add(mid)
        tmdb_version_counts[mid] = tmdb_version_counts.get(mid, 0) + 1
        tmdb_versions.setdefault(mid, []).append({
            "archive_id": resolved_ident,
            "quality_score": 120,
            "pop_score": pop_val,
        })
        if str(best["stream_url"]).lower().split("?")[0].endswith((".mp4", ".m4v")):
            tmdb_has_mp4[mid] = True
        tier = estimate_source_quality_tier(resolved_ident, best["stream_url"], final_title)
        if tier > tmdb_best_tier.get(mid, -1):
            tmdb_best_tier[mid] = tier
        norm_t = normalize_for_exact_title_compare(final_title)
        if norm_t:
            seen_title_years.add((norm_t, rel_year))
        print(f"  + Odobreno izdanje Dine 1984: {row['title']} ({best['duration_mins']} min) -> {', '.join(genres)}", flush=True)

    seen_tmdb_ids.update(curated_tmdb_to_mark)


def is_episodic_or_multi_movie_container(videos):
    if not videos:
        return False
    ep_hits = 0
    distinct_stems = set()
    for v in videos:
        fn = v.get("filename") or ""
        if STRICT_EPISODE_RE.search(fn):
            ep_hits += 1
        stem = re.sub(r"(?i)\.ia$", "", os.path.splitext(os.path.basename(fn))[0]).lower()
        if stem:
            distinct_stems.add(stem)
    return ep_hits >= 2 or len(distinct_stems) > 4


def find_best_archive_movie_match(details, year, exclude_ids, deadline_ts=None, min_aspect_tier=0):
    if deadline_ts is not None and time.monotonic() > deadline_ts:
        return None
    if 0 < year < MIN_MOVIE_YEAR:
        return None

    orig_title = details["orig_title"]
    hr_title = details["hr_title"]
    en_title = details.get("en_title") or orig_title
    orig_lang = details.get("original_language", "")
    is_ex_yu = orig_lang in EX_YU_LANGS
    is_doc = 99 in (details.get("genre_ids") or [])
    mid = int(details.get("tmdb_id") or 0)

    search_terms = []
    for t in (orig_title, hr_title, en_title):
        clean_q = re.sub(r"[^\w\s]", " ", str(t)).strip()
        if len(clean_q) >= 2 and clean_q not in search_terms:
            search_terms.append(clean_q)
    if not search_terms:
        return None

    is_anim = 16 in (details.get("genre_ids") or [])
    min_mb = 80 if is_anim else (130 if is_ex_yu else 180)
    require_credits = has_multiple_tmdb_versions(orig_title)

    docs_by_id = {}
    for term in search_terms[:2]:
        if deadline_ts is not None and time.monotonic() > deadline_ts:
            return None
        query = (
            f'title:"{term}" AND mediatype:(movies OR web) '
            f'AND -subject:trailer AND -subject:news '
            f'AND -subject:"video games" AND -subject:gameplay '
            f'AND -title:"holiday special" AND -title:"making of" '
            f'AND -title:commentary AND -title:walkthrough AND -title:longplay AND -title:gameplay'
        )
        data = direct_json_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": query,
                "fl[]": ["identifier", "title", "downloads"],
                "sort[]": "downloads desc",
                "rows": 5,
                "output": "json"
            }
        )
        for doc in (data or {}).get("response", {}).get("docs", []):
            ident = doc.get("identifier")
            if ident and ident not in docs_by_id:
                docs_by_id[ident] = doc

    valid_candidates = []
    expected_title_list = list({orig_title, hr_title, en_title})
    for ident, doc in docs_by_id.items():
        if deadline_ts is not None and time.monotonic() > deadline_ts:
            break
        if not ident or ident in exclude_ids or ident.lower().startswith(("youtube-", "yt-")):
            continue
        raw_doc_title = doc.get("title") or ident
        if isinstance(raw_doc_title, list):
            raw_doc_title = raw_doc_title[0]
        if is_mismatched_modern_dune(mid, ident, raw_doc_title):
            continue
        if not is_doc and is_explicit_junk_item(ident, raw_doc_title):
            continue
        if has_sequel_number_mismatch(expected_title_list, ident, raw_doc_title):
            continue

        videos, arch_md = get_archive_item_details(ident, min_size_mb=min_mb, allow_mkv=True)
        if not videos or is_episodic_or_multi_movie_container(videos):
            continue
        best = pick_best_video_file(videos)
        mp4_alt = pick_best_mp4_alternative(videos, exclude_url=best["stream_url"]) if best["filename"].lower().endswith(".mkv") else None
        arch_mins = best["duration_mins"]
        if is_mismatched_modern_dune(mid, ident, raw_doc_title, best["filename"], arch_md.get("title")):
            continue
        aspect_tier = max(
            best.get("aspect_tier", 1),
            estimate_source_quality_tier(ident, best["stream_url"], str(raw_doc_title))
        )
        if aspect_tier < min_aspect_tier:
            continue

        if not is_doc and is_explicit_junk_item(ident, arch_md.get("title") or raw_doc_title, best["filename"]):
            continue

        if is_runtime_mismatch(details.get("runtime", 0), arch_mins, is_short_allowed=is_doc, size_mb=best["size_mb"], rel_year=year):
            continue

        if not verify_multilayer_title_and_file(best["filename"], ident, arch_md, expected_title_list, year, details=details):
            continue

        ok, _ = validate_movie_match(
            ident,
            arch_md,
            arch_mins,
            details,
            expected_title_list,
            year,
            require_credits=require_credits,
            chosen_filename=best["filename"],
            chosen_size_mb=best["size_mb"]
        )
        if ok and fast_verify_stream_playable(best["stream_url"]):
            downloads = float(doc.get("downloads") or 0)
            q_sc = best.get("quality_score") or compute_true_quality_score(
                best["filename"], best["size_mb"], arch_mins, best.get("width", 0), best.get("height", 0), best.get("is_derivative", False)
            )
            valid_candidates.append((q_sc, aspect_tier, best["size_mb"], downloads, ident, best, arch_mins, mp4_alt))
            if aspect_tier == 2 and q_sc >= 85:
                break

    if not valid_candidates:
        return None

    valid_candidates.sort(key=lambda x: (-x[0], -x[1], -x[2], -x[3]))
    _, _, _, _, best_ident, best_file, best_mins, best_mp4_alt = valid_candidates[0]
    return best_ident, best_file, best_mins, best_mp4_alt


def try_rematch_row_by_filename_and_year(row, expected_year):
    ident = row.get("archive_id") or ""
    stream_url = row.get("stream_url") or ""
    raw_stem = unquote(os.path.splitext(os.path.basename(stream_url))[0]) if stream_url else ident
    clean_q, parsed_y = clean_filename_to_title(raw_stem)
    if (not clean_q or len(clean_q) < 2) and stream_url:
        c_title, c_year = probe_video_container_title(stream_url)
        if c_title:
            clean_q = c_title
            if not parsed_y and c_year:
                parsed_y = c_year
    if not clean_q or len(clean_q) < 2:
        clean_q, _ = clean_filename_to_title(ident.split(",tmdb-")[0])
    target_y = expected_year or parsed_y
    if not clean_q or target_y <= 0:
        return None

    for lang_code in ("hr-HR", "en-US"):
        res = direct_json_get(
            f"{TMDB_BASE}/search/movie",
            params={
                "api_key": TMDB_API_KEY,
                "query": clean_q,
                "year": target_y,
                "language": lang_code,
                "include_adult": "false",
            },
        )
        hits = (res or {}).get("results", [])
        for h in hits[:4]:
            hy = extract_year_from_text(h.get("release_date") or "")
            if hy > 0 and abs(hy - target_y) <= 1:
                details = get_tmdb_movie_details(int(h["id"]))
                if details and details.get("poster_path"):
                    return details
    return None



def restore_falsely_disabled_audit_movies(all_movie_rows, existing_archive_ids, seen_tmdb_ids, seen_title_years, tmdb_version_counts, tmdb_versions):
    """Vraća filmove koji su lažno isključeni zbog HR naslova bez broja (npr. Prebrzi i prežestoki, Gru 2/3, O za osvetu), 18+ Soft/Hard ili nijemih kratkih klasika."""
    restored = 0
    for row in all_movie_rows:
        if row.get("is_valid", True):
            continue
        ident = str(row.get("archive_id") or "")
        title = str(row.get("title") or "")
        stream_url = str(row.get("stream_url") or "")
        if not stream_url.startswith("http") or ident.startswith(("youtube-", "yt-", "bundle_checked:", "tv_queue")):
            continue
        tmdb_id = int(row.get("tmdb_id") or 0)
        rel_year = int(row.get("release_year") or 0)
        tmdb_rt = int(row.get("tmdb_runtime") or 0)
        arch_rt = int(row.get("archive_runtime") or 0)
        genres = list(row.get("genres") or [])
        g_low = {str(g).lower() for g in genres}
        base_ident = ident.split(",tmdb-")[0].strip()

        # Nikad ne vraćaj neusklađena trajanja (poput Odiseje 72m vs 172m, Titanika 87m vs 194m, Mrak filma 6) ili gamecube/ps3 cutscenes
        if is_explicit_junk_item(base_ident, "", stream_url):
            continue
        is_silent_short = (0 < rel_year < 1930 and 10 <= (tmdb_rt or arch_rt) <= 45)
        is_doc_or_cartoon = is_silent_short or bool(g_low & {"animirani klasici", "klasični crtići", "disney kratki crtići", "dokumentarni"})
        if is_runtime_mismatch(tmdb_rt, arch_rt, is_short_allowed=is_doc_or_cartoon, rel_year=rel_year):
            continue

        # Provjeri je li riječ o filmu kojem je HR naslov bez broja (npr. Prebrzi i prežestoki = 2 Fast 2 Furious, O za osvetu = V For Vendetta, Gru 2/3, Return to Never Land, Blue Velvet)
        should_restore = False
        if tmdb_id > 0 and not has_sequel_number_mismatch([title], base_ident, stream_url):
            # Ako više nema nesklada kad se provjeri s TMDB izvornim naslovom, vrati ga!
            should_restore = True
        elif tmdb_id > 0:
            details = get_tmdb_movie_details(tmdb_id)
            if details:
                exp_titles = [title, details.get("orig_title") or "", details.get("hr_title") or "", details.get("en_title") or ""]
                if not has_sequel_number_mismatch(exp_titles, base_ident, stream_url):
                    should_restore = True
        elif tmdb_id <= 0 and (g_low & {"18+ soft", "18+ hard"} or is_silent_short):
            should_restore = True

        if should_restore:
            try:
                supabase_patch_row("catalog_items", row["id"], {"is_valid": True})
                row["is_valid"] = True
                if tmdb_id > 0:
                    seen_tmdb_ids.add(tmdb_id)
                    tmdb_version_counts[tmdb_id] = tmdb_version_counts.get(tmdb_id, 0) + 1
                    tmdb_versions.setdefault(tmdb_id, []).append({
                        "archive_id": ident,
                        "quality_score": 70,
                        "pop_score": float(row.get("popularity_score") or 500.0),
                    })
                restored += 1
                print(f"  ♻ Vraćen pogrešno uklonjeni film: {title} ({ident})", flush=True)
            except Exception:
                pass

    if restored > 0:
        print(f"  Ukupno vraćeno {restored} pogrešno uklonjenih filmova iz baze.", flush=True)


def audit_and_repair_existing_movies(
    all_movie_rows,
    existing_archive_ids,
    seen_tmdb_ids,
    seen_title_years,
    tmdb_version_counts,
    tmdb_best_tier,
    tmdb_has_mp4,
    tmdb_versions,
    phase_deadline_ts
):
    valid_rows = [r for r in all_movie_rows if r.get("is_valid", True)]

    priority_ids = set()
    priority_rows = []
    regular_rows = []
    for r in valid_rows:
        mid = int(r.get("tmdb_id") or 0)
        title_str = str(r.get("title") or "")
        is_multi_ver = mid > 0 and tmdb_version_counts.get(mid, 0) > 1
        has_seq_num = bool(extract_sequel_numbers(title_str))
        if is_multi_ver or has_seq_num:
            priority_rows.append(r)
            priority_ids.add(r["id"])
        else:
            regular_rows.append(r)

    recent_slice = [r for r in regular_rows[-100:] if r["id"] not in priority_ids]
    older_pool = [r for r in regular_rows[:-100] if r["id"] not in priority_ids]
    extra_slots = max(0, MAX_AUDIT_SAMPLE_PER_RUN - len(priority_rows) - len(recent_slice))
    sample_rows = priority_rows + recent_slice + random.sample(older_pool, k=min(extra_slots, len(older_pool)))

    print(
        f"1/4 Brza inkrementalna provjera {len(sample_rows)}/{len(valid_rows)} filmova u bazi "
        f"(svih {len(priority_rows)} više-verzijskih i nastavaka)...",
        flush=True
    )
    replaced_count = [0]
    rematched_count = [0]
    removed_count = [0]
    translated_count = [0]
    ex_yu_tagged_count = [0]
    hd_upgraded_count = [0]

    def mark_row_invalid(row, tmdb_id, reason_msg):
        try:
            supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
        except Exception:
            pass
        row["is_valid"] = False
        r_ident = row.get("archive_id") or ""
        with mem_lock:
            if tmdb_id > 0:
                if tmdb_version_counts.get(tmdb_id, 0) > 0:
                    tmdb_version_counts[tmdb_id] -= 1
                if tmdb_id in tmdb_versions:
                    tmdb_versions[tmdb_id] = [v for v in tmdb_versions[tmdb_id] if v["archive_id"] != r_ident]
                if tmdb_version_counts.get(tmdb_id, 0) == 0:
                    seen_tmdb_ids.discard(tmdb_id)
            removed_count[0] += 1
        print(reason_msg, flush=True)

    def inspect_movie_row(row):
        if time.monotonic() > phase_deadline_ts:
            return
        row_id = row["id"]
        ident = row.get("archive_id") or ""
        title = row.get("title") or ""
        stream_url = row.get("stream_url") or ""
        tmdb_id = int(row.get("tmdb_id") or 0)
        rel_year = int(row.get("release_year") or 0)
        tmdb_rt = int(row.get("tmdb_runtime") or 0)
        arch_rt = int(row.get("archive_runtime") or 0)
        existing_genres = list(row.get("genres") or [])
        is_author_promoted = ",tmdb-" in ident
        base_ident = ident.split(",tmdb-")[0].strip()

        if any(ident.startswith(p) for p in BAD_BUNDLE_PREFIXES) or BAD_TITLE_MARKER_RE.search(title) or BAD_TITLE_MARKER_RE.search(stream_url):
            mark_row_invalid(row, tmdb_id, f"  ✕ Uklonjen ne-filmski zapis: {title} ({ident})")
            return

        if tmdb_id > 0 and has_sequel_number_mismatch([title], base_ident, stream_url):
            det_seq = get_tmdb_movie_details(tmdb_id)
            exp_seq_titles = [title]
            if det_seq:
                exp_seq_titles.extend([det_seq.get("orig_title") or "", det_seq.get("hr_title") or "", det_seq.get("en_title") or ""])
            if has_sequel_number_mismatch(exp_seq_titles, base_ident, stream_url):
                mark_row_invalid(row, tmdb_id, f"  ✕ Uklonjen pogrešan nastavak/specijal pod filmom: {title} <- {os.path.basename(stream_url)} ({ident})")
                return

        is_series_marker = bool(
            STRICT_EPISODE_RE.search(stream_url)
            or re.search(r"(?i)\b(?:complete[\s._-]*series|season[\s._-]*\d+|s\d{1,2}e\d{1,3})\b", f"{base_ident} {title}")
        )
        if TV_NEWS_OR_SPORTS_ID_RE.search(base_ident) or is_series_marker:
            if is_series_marker and not TV_NEWS_OR_SPORTS_ID_RE.search(base_ident):
                queue_series_candidate_for_tv_sync(base_ident, title)
                mark_row_invalid(row, tmdb_id, f"  ✕ Uklonjena serija iz filmova (proslijeđeno u serije): {title} ({ident})")
            else:
                mark_row_invalid(row, tmdb_id, f"  ✕ Uklonjena TV emisija/sport iz filmova: {title} ({ident})")
            return

        if rel_year > 0 and stream_url:
            clean_file_y = extract_clean_film_year_from_filename(os.path.basename(stream_url)) or extract_clean_film_year_from_filename(base_ident)
            if clean_file_y > 0 and abs(clean_file_y - rel_year) > 1:
                new_details = try_rematch_row_by_filename_and_year(row, clean_file_y)
                if new_details:
                    new_mid = int(new_details["tmdb_id"])
                    new_year = extract_year_from_text(new_details["release_date"]) or clean_file_y
                    new_genres = resolve_movie_genres(new_details, new_details["hr_title"])
                    supabase_patch_row(
                        "catalog_items",
                        row_id,
                        {
                            "tmdb_id": new_mid,
                            "title": new_details["hr_title"],
                            "release_year": new_year,
                            "genres": new_genres,
                            "rating": sanitize_tmdb_rating(new_details),
                            "description_hr": new_details["overview_hr"],
                            "poster_url": f"{TMDB_IMG_POSTER}{new_details['poster_path']}",
                            "backdrop_url": f"{TMDB_IMG_BACKDROP}{new_details['backdrop_path']}" if new_details["backdrop_path"] else "",
                            "tmdb_runtime": new_details["runtime"],
                        },
                    )
                    with mem_lock:
                        seen_tmdb_ids.add(new_mid)
                        rematched_count[0] += 1
                    print(
                        f"  🔧 Ispravljen film na pravi naslov i godinu: {title} ({rel_year}) -> {new_details['hr_title']} ({new_year})",
                        flush=True,
                    )
                    return

        is_cartoon_row = any(
            any(k in g.lower() for k in ("animiran", "crtić", "crtic", "cartoon", "disney", "looney"))
            for g in existing_genres
        )
        if tmdb_id <= 0 and is_cartoon_row:
            return

        is_ex_yu_row = check_ex_yu(title, ident, row.get("description_hr")) or any(
            g in ("Ex-Yu filmovi", "Ex-Yu klasici", "Ex-Yu crtići") for g in existing_genres
        )
        if is_ex_yu_row and not any(
            g in ("Ex-Yu filmovi", "Ex-Yu klasici", "Ex-Yu crtići") for g in existing_genres
        ):
            tag_to_add = "Ex-Yu crtići" if is_cartoon_row else "Ex-Yu filmovi"
            supabase_patch_row("catalog_items", row_id, {"genres": existing_genres + [tag_to_add]})
            with mem_lock:
                ex_yu_tagged_count[0] += 1

        is_curated = base_ident in CURATED_ARCHIVE_IDS or "alternative-edition-redux" in base_ident.lower()
        is_doc_row = any("dokumentar" in g.lower() for g in existing_genres)
        is_adult_categorized = any(g.lower() in ("18+ soft", "18+ hard") for g in existing_genres)
        is_silent_short_classic = (0 < rel_year < 1930 and 10 <= (tmdb_rt or arch_rt) <= 45)

        if tmdb_id <= 0 and not is_ex_yu_row and not is_curated and not is_adult_categorized and not is_silent_short_classic:
            mark_row_invalid(row, tmdb_id, f"  ✕ Uklonjen nepoznat zapis bez TMDB-a: {title} ({base_ident})")
            return

        if not is_curated:
            if is_explicit_junk_item(base_ident, "", stream_url):
                mark_row_invalid(row, tmdb_id, f"  ✕ Uklonjen gameplay/commentary/junk zapis iz baze: {title} ({base_ident})")
                return
            if is_runtime_mismatch(tmdb_rt, arch_rt, is_short_allowed=(is_doc_row or is_cartoon_row or is_silent_short_classic), rel_year=rel_year):
                mark_row_invalid(
                    row,
                    tmdb_id,
                    f"  ✕ Uklonjen zapis zbog nesklada trajanja ({arch_rt} min vs TMDB {tmdb_rt} min): {title} ({base_ident})"
                )
                return

        if is_mismatched_modern_dune(tmdb_id, base_ident, stream_url, title):
            mark_row_invalid(row, tmdb_id, f"  ✕ Uklonjen pogrešan upar Dine (1984. pod 2021./2024.): {title} ({base_ident})")
            return

        has_non_latin_title = bool(NON_LATIN_TITLE_RE.search(title))
        looks_blocked_text = contains_blocked_regional_or_arabic(title, ident, stream_url)
        suspect_dub = is_foreign_dub_without_english({}, base_ident, stream_url, orig_lang="en")

        if not has_non_latin_title and not looks_blocked_text and not suspect_dub:
            return

        arch_md = {}
        if not is_author_promoted and base_ident:
            md_res = direct_json_get(f"https://archive.org/metadata/{base_ident}/metadata", timeout=(2.5, 4))
            arch_md = (md_res or {}).get("result") or {}

        details = get_tmdb_movie_details(tmdb_id) if tmdb_id > 0 else None
        if not details:
            if looks_blocked_text or is_foreign_dub_without_english(arch_md, base_ident, stream_url, orig_lang=""):
                mark_row_invalid(row, tmdb_id, f"  ✕ Uklonjena strana sinkronizacija: {title}")
            return

        orig_lang = details.get("original_language", "")
        if contains_blocked_regional_or_arabic(
            details["orig_title"], details["hr_title"], title, orig_lang=orig_lang
        ):
            mark_row_invalid(row, tmdb_id, f"  ✕ Uklonjen blokirani jezik ({orig_lang}): {title}")
            return

        actual_dub = is_foreign_dub_without_english(arch_md, base_ident, stream_url, orig_lang=orig_lang)
        if actual_dub:
            final_year = rel_year or extract_year_from_text(details["release_date"])
            with mem_lock:
                exclude_snapshot = set(existing_archive_ids)
            replacement = find_best_archive_movie_match(details, final_year, exclude_snapshot, phase_deadline_ts)
            if replacement:
                new_ident, new_file, new_mins, _ = replacement
                can_use_new_id = False
                with mem_lock:
                    if new_ident not in existing_archive_ids:
                        existing_archive_ids.add(new_ident)
                        can_use_new_id = True
                if can_use_new_id:
                    supabase_patch_row(
                        "catalog_items",
                        row_id,
                        {
                            "archive_id": new_ident,
                            "title": details["hr_title"],
                            "stream_url": new_file["stream_url"],
                            "archive_runtime": new_mins
                        }
                    )
                    new_tier = estimate_source_quality_tier(new_ident, new_file["stream_url"], details["hr_title"])
                    with mem_lock:
                        if new_tier > tmdb_best_tier.get(tmdb_id, -1):
                            tmdb_best_tier[tmdb_id] = new_tier
                        if str(new_file["stream_url"]).lower().split("?")[0].endswith((".mp4", ".m4v")):
                            tmdb_has_mp4[tmdb_id] = True
                        replaced_count[0] += 1
                    print(f"  🔊 Zamijenjen strani audio originalnim: {details['hr_title']} ({final_year}) -> {new_ident}", flush=True)
                    return

            mark_row_invalid(row, tmdb_id, f"  ✕ Uklonjena strana sinkronizacija bez originala: {details['hr_title']} ({final_year})")
            return

        if has_non_latin_title and details["hr_title"] and not NON_LATIN_TITLE_RE.search(details["hr_title"]):
            supabase_patch_row(
                "catalog_items",
                row_id,
                {
                    "title": details["hr_title"],
                    "description_hr": details["overview_hr"]
                }
            )
            norm_t = normalize_for_exact_title_compare(details["hr_title"])
            if norm_t:
                with mem_lock:
                    seen_title_years.add((norm_t, rel_year))
                    translated_count[0] += 1
            print(f"  🌐 Preveden naslov filma: {title} -> {details['hr_title']}", flush=True)

    run_batched_with_deadline(sample_rows, inspect_movie_row, phase_deadline_ts, max_workers=6, batch_size=20, batch_timeout=25)

    for row in sample_rows:
        if not row.get("is_valid", True):
            continue
        mid = int(row.get("tmdb_id") or 0)
        rel_year = int(row.get("release_year") or 0)
        if mid > 0 and rel_year >= MIN_MOVIE_YEAR and tmdb_best_tier.get(mid, 0) > 0:
            r_tier = estimate_source_quality_tier(row.get("archive_id") or "", row.get("stream_url") or "", row.get("title") or "")
            if r_tier == 0:
                retire_vhs_rows_for_tmdb(mid, "", rel_year, all_movie_rows, tmdb_version_counts, tmdb_versions=tmdb_versions)

    vhs_candidates = [
        r for r in sample_rows
        if r.get("is_valid", True)
        and int(r.get("tmdb_id") or 0) > 0
        and int(r.get("release_year") or 0) >= MIN_MOVIE_YEAR
        and tmdb_best_tier.get(int(r["tmdb_id"]), 1) == 0
    ][:MAX_VHS_UPGRADE_CHECKS_PER_RUN]

    if vhs_candidates and time.monotonic() < phase_deadline_ts:
        print(f"  Traženje bolje verzije (umjesto VHS/4:3 ripa) za {len(vhs_candidates)} filmova...", flush=True)

        def try_upgrade_vhs_row(row):
            if time.monotonic() > phase_deadline_ts:
                return
            mid = int(row.get("tmdb_id") or 0)
            rel_year = int(row.get("release_year") or 0)
            with mem_lock:
                if not can_accept_movie_candidate(
                    mid, tmdb_version_counts, tmdb_best_tier, candidate_tier=1, tmdb_versions=tmdb_versions
                ):
                    return
                exclude_snapshot = set(existing_archive_ids)

            details = get_tmdb_movie_details(mid)
            if not details or not details["poster_path"]:
                return

            match = find_best_archive_movie_match(
                details,
                rel_year or extract_year_from_text(details["release_date"]),
                exclude_snapshot,
                phase_deadline_ts,
                min_aspect_tier=1
            )
            if not match:
                return

            new_ident, new_file, new_mins, mp4_alt = match
            pop_score = compute_hollywood_popularity_score(details, rel_year, 75)
            if save_verified_movie_row(
                new_ident,
                details,
                rel_year,
                new_file["stream_url"],
                new_mins,
                pop_score,
                seen_tmdb_ids,
                seen_title_years,
                existing_archive_ids,
                tmdb_version_counts,
                tmdb_best_tier,
                tmdb_has_mp4=tmdb_has_mp4,
                tmdb_versions=tmdb_versions,
                all_movie_rows=all_movie_rows,
                size_mb=new_file.get("size_mb", 0),
                width=new_file.get("width", 0),
                height=new_file.get("height", 0),
                is_derivative=new_file.get("is_derivative", False),
                mp4_alt_file=mp4_alt
            ):
                with mem_lock:
                    hd_upgraded_count[0] += 1

        run_batched_with_deadline(vhs_candidates, try_upgrade_vhs_row, phase_deadline_ts, max_workers=6, batch_size=10, batch_timeout=25)

    print(
        f"  Provjera završena: {rematched_count[0]} ispravljeno na pravi film, "
        f"{replaced_count[0]} zamijenjeno originalom, "
        f"{hd_upgraded_count[0]} zamijenjeno boljom kopijom umjesto VHS-a, "
        f"{removed_count[0]} uklonjeno, {translated_count[0]} prevedeno, "
        f"{ex_yu_tagged_count[0]} označeno kao Ex-Yu.",
        flush=True
    )


def save_verified_movie_row(
    arch_id,
    details,
    rel_year,
    stream_url,
    arch_mins,
    pop_score,
    seen_tmdb_ids,
    seen_title_years,
    existing_archive_ids,
    tmdb_version_counts,
    tmdb_best_tier,
    tmdb_has_mp4=None,
    tmdb_versions=None,
    hint_genre=None,
    all_movie_rows=None,
    size_mb=0,
    width=0,
    height=0,
    is_derivative=False,
    mp4_alt_file=None,
    is_mp4_fallback=False,
    arch_md=None,
    seen_concert_tmdb_ids=None,
):
    mid = int(details["tmdb_id"])
    if PRO_WRESTLING_AND_PPV_RE.search(
        f"{arch_id} {details.get('orig_title') or ''} {details.get('hr_title') or ''} {details.get('overview_hr') or ''}"
    ):
        return False
    if not is_allowed_mainstream_production(details) and arch_id not in CURATED_ARCHIVE_IDS:
        return False
    if 0 < rel_year < MIN_MOVIE_YEAR and arch_id not in CURATED_ARCHIVE_IDS:
        if rel_year < ABSOLUTE_MIN_CLASSIC_YEAR or not is_pre_1970_cinema_classic_or_blockbuster(details):
            return False
    if is_mismatched_modern_dune(mid, arch_id, stream_url, details["hr_title"]):
        return False
    if is_explicit_junk_item(arch_id, details["hr_title"], stream_url):
        return False
    if has_sequel_number_mismatch([details["orig_title"], details["hr_title"], details.get("en_title", "")], arch_id, stream_url):
        return False
    is_doc = 99 in (details.get("genre_ids") or [])
    if is_runtime_mismatch(details.get("runtime", 0), arch_mins, is_short_allowed=is_doc, size_mb=size_mb, rel_year=rel_year):
        return False

    fn_from_url = unquote(str(stream_url).split("/")[-1]) if "/" in str(stream_url) else arch_id
    concert_mtype, concert_genres = classify_concert_route(details, arch_md, arch_id, fn_from_url, details["hr_title"])
    target_media_type = concert_mtype or "movie"

    track_cnt, _ = inspect_stream_audio_tracks(stream_url)
    is_multi_audio = track_cnt >= 2
    q_score = compute_true_quality_score(
        fn_from_url,
        size_mb=size_mb,
        duration_mins=arch_mins,
        width=width,
        height=height,
        is_derivative=is_derivative,
        is_multi_audio=is_multi_audio,
    )

    norm_t = normalize_for_exact_title_compare(details["hr_title"])
    ty_key = (norm_t, rel_year)
    cand_tier = estimate_source_quality_tier(arch_id, stream_url, details["hr_title"])
    special_flag = is_special_or_remastered_edition(arch_id, stream_url, details["hr_title"])
    is_mp4_stream = str(stream_url).lower().split("?")[0].endswith((".mp4", ".m4v"))
    adjusted_pop = compute_hollywood_popularity_score(details, rel_year, q_score) - (150.0 if is_mp4_fallback else 0.0)

    replaced_arch_id = None
    with mem_lock:
        if arch_id in existing_archive_ids:
            return False
        if target_media_type == "concert":
            if seen_concert_tmdb_ids is not None and mid in seen_concert_tmdb_ids:
                return False
            existing_archive_ids.add(arch_id)
            if seen_concert_tmdb_ids is not None:
                seen_concert_tmdb_ids.add(mid)
            had_only_vhs = False
            current_count = 0
        else:
            if not can_accept_movie_candidate(
                mid, tmdb_version_counts, tmdb_best_tier, cand_tier, special_flag,
                tmdb_has_mp4=tmdb_has_mp4, is_mp4_fallback=is_mp4_fallback,
                tmdb_versions=tmdb_versions, cand_q_score=q_score
            ):
                return False
            had_only_vhs = (tmdb_best_tier.get(mid, -1) == 0 and cand_tier > 0)
            current_count = tmdb_version_counts.get(mid, 0)
            if current_count == 0 and norm_t and ty_key in seen_title_years:
                return False

            if tmdb_versions is not None and current_count >= MAX_VERSIONS_PER_MOVIE:
                existing_vers = tmdb_versions.get(mid) or []
                if not existing_vers or q_score <= existing_vers[-1]["quality_score"]:
                    return False
                weakest = existing_vers.pop()
                replaced_arch_id = weakest["archive_id"]
                current_count = max(0, current_count - 1)

            seen_tmdb_ids.add(mid)
            existing_archive_ids.add(arch_id)
            tmdb_version_counts[mid] = current_count + 1
            if tmdb_versions is not None:
                tmdb_versions.setdefault(mid, []).append({
                    "archive_id": arch_id,
                    "quality_score": q_score,
                    "pop_score": adjusted_pop,
                })
                tmdb_versions[mid].sort(key=lambda x: (x["quality_score"], x["pop_score"]), reverse=True)
            if is_mp4_stream and tmdb_has_mp4 is not None:
                tmdb_has_mp4[mid] = True
            if cand_tier > tmdb_best_tier.get(mid, -1):
                tmdb_best_tier[mid] = cand_tier
            if norm_t:
                seen_title_years.add(ty_key)

    if replaced_arch_id:
        supabase_deactivate_archive_id(replaced_arch_id)

    genres = concert_genres if target_media_type == "concert" else resolve_movie_genres(details, details["hr_title"], hint_genre)
    row = {
        "archive_id": arch_id,
        "tmdb_id": mid,
        "title": details["hr_title"],
        "media_type": target_media_type,
        "genres": genres,
        "release_year": rel_year,
        "rating": sanitize_tmdb_rating(details),
        "popularity_score": adjusted_pop,
        "description_hr": details["overview_hr"],
        "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
        "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
        "stream_url": stream_url,
        "is_featured": target_media_type == "movie" and details["vote_average"] >= 7.8 and 16 not in details["genre_ids"],
        "is_valid": True,
        "tmdb_runtime": details["runtime"],
        "archive_runtime": arch_mins
    }
    supabase_upsert("catalog_items", [row], "archive_id")

    retired_vhs = 0
    if had_only_vhs and all_movie_rows is not None and target_media_type == "movie":
        retired_vhs = retire_vhs_rows_for_tmdb(
            mid, arch_id, rel_year, all_movie_rows, tmdb_version_counts, tmdb_versions=tmdb_versions
        )

    if target_media_type == "concert":
        print(f"  + Koncert [Q:{q_score}]: {row['title']} ({rel_year}) -> {', '.join(genres)}", flush=True)
    else:
        ver_tag = (
            " [MP4 verzija]" if is_mp4_fallback
            else (" [zamjena slabije verzije]" if replaced_arch_id
                  else (" [zamjena za VHS]" if retired_vhs > 0
                        else (f" [{current_count + 1}. verzija]" if current_count >= 1 else "")))
        )
        print(f"  + Film{ver_tag} [Q:{q_score}]: {row['title']} ({rel_year}) -> {', '.join(genres)}", flush=True)

    if not is_mp4_stream and mp4_alt_file and mp4_alt_file.get("stream_url"):
        mp4_arch_id = f"{arch_id},mp4"
        save_verified_movie_row(
            mp4_arch_id,
            details,
            rel_year,
            mp4_alt_file["stream_url"],
            mp4_alt_file.get("duration_mins") or arch_mins,
            pop_score,
            seen_tmdb_ids,
            seen_title_years,
            existing_archive_ids,
            tmdb_version_counts,
            tmdb_best_tier,
            tmdb_has_mp4=tmdb_has_mp4,
            tmdb_versions=tmdb_versions,
            hint_genre=hint_genre,
            all_movie_rows=None,
            size_mb=mp4_alt_file.get("size_mb", 0),
            width=mp4_alt_file.get("width", 0),
            height=mp4_alt_file.get("height", 0),
            is_derivative=mp4_alt_file.get("is_derivative", False),
            mp4_alt_file=None,
            is_mp4_fallback=True,
            arch_md=arch_md,
            seen_concert_tmdb_ids=seen_concert_tmdb_ids,
        )

    return True


def mine_direct_movies_from_branches(
    sub_layers,
    existing_archive_ids,
    seen_tmdb_ids,
    seen_title_years,
    tmdb_version_counts,
    tmdb_best_tier,
    tmdb_has_mp4,
    tmdb_versions,
    deadline_ts,
    all_movie_rows=None,
    seen_concert_tmdb_ids=None,
):
    print(f"2/4 Prioritetno rudarenje pojedinačnih filmova ({MIN_MOVIE_YEAR}.–{MAX_MOVIE_YEAR}.) iz hijerarhije stabla (paketi po 12)...", flush=True)
    if time.monotonic() > deadline_ts:
        print("  ⏱ Preskočeno zbog dostignutog vremenskog limita.", flush=True)
        return

    known_cols = set(APPROVED_NODE_IDS)
    extra_sub_cols = []
    for ident, _ in sub_layers:
        if ident not in known_cols:
            known_cols.add(ident)
            extra_sub_cols.append((ident, 2))

    all_nodes = list(APPROVED_HIERARCHY_NODES) + extra_sub_cols
    noisy_vhs_tv_nodes = {
        "vhsmovies", "vhsmisc", "vhsvault_inbox", "televisionmovies",
        "the-vista-group-video", "video-home-system", "popcornproject",
        "saturdaymorningcartoons"
    }
    clean_movie_nodes = [n for n in all_nodes if n[0] not in noisy_vhs_tv_nodes]
    vhs_tv_nodes = [n for n in all_nodes if n[0] in noisy_vhs_tv_nodes]

    collections_to_scan = (
        random.sample(clean_movie_nodes, k=min(60, len(clean_movie_nodes)))
        + random.sample(vhs_tv_nodes, k=min(5, len(vhs_tv_nodes)))
    )
    archive_docs = {}

    def fetch_query_docs(task_item):
        if time.monotonic() > deadline_ts:
            return []
        query, sort_order, page, rows_cnt = task_item
        data = direct_json_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": query,
                "fl[]": ["identifier", "title", "year", "downloads"],
                "sort[]": sort_order,
                "rows": rows_cnt,
                "page": page,
                "output": "json"
            },
            timeout=(2.5, 4),
        )
        return (data or {}).get("response", {}).get("docs", [])

    tasks = []
    for col, max_p in collections_to_scan:
        if col == "popcornmaker":
            base_q = (
                'mediatype:(movies OR web) AND collection:popcornmaker '
                'AND -subject:trailer AND -subject:news AND -subject:"video games"'
            )
        else:
            base_q = (
                f'mediatype:movies AND collection:{col} '
                f'AND -subject:trailer AND -subject:news AND -subject:"video games" AND -subject:television'
            )
        p1 = random.randint(1, max(4, max_p + 6))
        p2 = random.randint(max_p + 7, max_p + 35)
        p3 = random.randint(max_p + 36, max_p + 75)
        tasks.append((base_q, "downloads desc", p1, 100))
        tasks.append((base_q, "downloads desc", p2, 100))
        tasks.append((base_q, "downloads desc", p3, 100))
        tasks.append((base_q, "addeddate desc", random.randint(1, 10), 100))

    decade_title_clauses = [
        "title:(1970 OR 1971 OR 1972 OR 1973 OR 1974 OR 1975 OR 1976 OR 1977 OR 1978 OR 1979)",
        "title:(1980 OR 1981 OR 1982 OR 1983 OR 1984 OR 1985 OR 1986 OR 1987 OR 1988 OR 1989)",
        "title:(1990 OR 1991 OR 1992 OR 1993 OR 1994 OR 1995 OR 1996 OR 1997 OR 1998 OR 1999)",
        "title:(2000 OR 2001 OR 2002 OR 2003 OR 2004 OR 2005 OR 2006 OR 2007 OR 2008 OR 2009)",
        "title:(2010 OR 2011 OR 2012 OR 2013 OR 2014 OR 2015 OR 2016 OR 2017 OR 2018 OR 2019)",
        "title:(2020 OR 2021 OR 2022 OR 2023 OR 2024 OR 2025 OR 2026)",
    ]
    for flat_col in LARGE_FLAT_BUCKETS:
        for title_year_q in decade_title_clauses:
            dec_q = (
                f'mediatype:movies AND collection:{flat_col} AND {title_year_q} '
                f'AND -subject:trailer AND -subject:news AND -subject:"video games" AND -subject:television'
            )
            tasks.append((dec_q, "downloads desc", random.randint(1, 35), 100))

    random.shuffle(tasks)

    with ThreadPoolExecutor(max_workers=6) as pool:
        for docs in pool.map(fetch_query_docs, tasks):
            for doc in docs:
                ident = doc.get("identifier")
                if ident and ident not in existing_archive_ids and ident not in archive_docs:
                    archive_docs[ident] = doc

    remaining_pool = []
    skipped_pre = 0
    for doc in archive_docs.values():
        ident = doc.get("identifier") or ""
        if not ident or ident in existing_archive_ids or ident.lower().startswith(("youtube-", "yt-")):
            skipped_pre += 1
            continue
        raw_title = doc.get("title") or ident
        if isinstance(raw_title, list):
            raw_title = raw_title[0]
        if is_explicit_junk_item(ident, raw_title) or BUNDLE_NOISE_RE.search(f"{ident} {raw_title}") or BAD_TITLE_MARKER_RE.search(str(raw_title)):
            record_rejected_archive_id(ident, raw_title, doc.get("year"), existing_archive_ids)
            skipped_pre += 1
            continue
        if contains_hentai_or_adult(ident, raw_title) or contains_blocked_regional_or_arabic(ident, raw_title):
            record_rejected_archive_id(ident, raw_title, doc.get("year"), existing_archive_ids)
            skipped_pre += 1
            continue
        title_candidates, parsed_y = extract_archive_title_candidates(str(raw_title), ident)
        if not title_candidates:
            record_rejected_archive_id(ident, raw_title, doc.get("year"), existing_archive_ids)
            skipped_pre += 1
            continue

        doc_year = extract_year_from_text(str(doc.get("year") or ""))
        effective_doc_year = parsed_y or doc_year
        if 0 < effective_doc_year < ABSOLUTE_MIN_CLASSIC_YEAR:
            record_rejected_archive_id(ident, raw_title, effective_doc_year, existing_archive_ids)
            skipped_pre += 1
            continue
        if effective_doc_year == 0 and re.search(r"(?i)\b(?:tape|raw|footage|promo|jukebox|special|awards|magazine)\b", f"{ident} {raw_title}"):
            record_rejected_archive_id(ident, raw_title, 0, existing_archive_ids)
            skipped_pre += 1
            continue

        primary_norm = normalize_for_exact_title_compare(title_candidates[0])
        cand_tier = estimate_source_quality_tier(ident, "", str(raw_title))
        special_flag = is_special_or_remastered_edition(ident, "", str(raw_title))
        if primary_norm and effective_doc_year > 0 and (primary_norm, effective_doc_year) in seen_title_years:
            if cand_tier < 1 and not special_flag:
                skipped_pre += 1
                continue
        remaining_pool.append((doc, title_candidates, effective_doc_year))

    flush_rejected_buffer(force=True)

    remaining_pool.sort(
        key=lambda e: (0 if e[2] > 0 else 1, -float(e[0].get("downloads") or 0))
    )
    remaining_pool = remaining_pool[:1800]

    print(
        f"  Ukupno {len(remaining_pool)} novih pojedinačnih kandidata u redu iz {len(collections_to_scan)} grana/podgrana "
        f"(preskočeno {skipped_pre} postojećih/odbačenih)...",
        flush=True
    )

    total_added = [0]
    batch_num = 0
    cursor = 0
    stats = {
        "no_tmdb_match": 0,
        "already_in_db": 0,
        "no_video_file": 0,
        "validation_rejected": 0,
        "junk_recorded": 0,
    }

    def inc_stat(key):
        with mem_lock:
            stats[key] += 1

    def log_skip(ident, title, reason):
        if DEBUG_CANDIDATES:
            short_t = str(title or "")[:55]
            print(f"    · [{reason}] {short_t} ({ident})", flush=True)

    def process_archive_doc(entry):
        if time.monotonic() > deadline_ts:
            return
        doc, title_candidates, parsed_y = entry
        ident = doc.get("identifier") or ""
        raw_title = doc.get("title") or ident
        if isinstance(raw_title, list):
            raw_title = raw_title[0]

        if is_explicit_junk_item(ident, raw_title):
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            inc_stat("junk_recorded")
            log_skip(ident, raw_title, "junk/epizoda")
            return

        cand_tier = estimate_source_quality_tier(ident, "", str(raw_title))
        special_flag = is_special_or_remastered_edition(ident, "", str(raw_title))

        chosen_hit, match_source = resolve_tmdb_hit_multi_source(title_candidates, parsed_y)
        if chosen_hit is None:
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            inc_stat("no_tmdb_match")
            log_skip(ident, f"{title_candidates[0]} ({parsed_y})", "nema na TMDB/IMDb")
            return

        hit_rel_year = extract_year_from_text(chosen_hit.get("release_date") or "")
        if 0 < hit_rel_year < ABSOLUTE_MIN_CLASSIC_YEAR:
            record_rejected_archive_id(ident, raw_title, hit_rel_year, existing_archive_ids)
            inc_stat("validation_rejected")
            log_skip(ident, f"{chosen_hit.get('title')} ({hit_rel_year})", f"stariji od {ABSOLUTE_MIN_CLASSIC_YEAR}.")
            return

        mid = int(chosen_hit["id"])
        if is_mismatched_modern_dune(mid, ident, raw_title):
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            inc_stat("validation_rejected")
            log_skip(ident, raw_title, "pogrešna Dina")
            return
        with mem_lock:
            if not can_accept_movie_candidate(
                mid, tmdb_version_counts, tmdb_best_tier, cand_tier, special_flag,
                tmdb_has_mp4=tmdb_has_mp4, is_mp4_fallback=True, tmdb_versions=tmdb_versions
            ):
                inc_stat("already_in_db")
                log_skip(ident, f"{chosen_hit.get('title')} [{match_source}]", "već u bazi")
                return

        details = get_tmdb_movie_details(mid)
        if not details or not details["poster_path"]:
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            inc_stat("no_tmdb_match")
            log_skip(ident, raw_title, "TMDB bez postera")
            return

        if PRO_WRESTLING_AND_PPV_RE.search(
            f"{ident} {details.get('orig_title') or ''} {details.get('hr_title') or ''} {details.get('overview_hr') or ''}"
        ):
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            inc_stat("validation_rejected")
            log_skip(ident, details.get("hr_title") or raw_title, "kečeri/PPV")
            return
        if not is_allowed_mainstream_production(details):
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            inc_stat("validation_rejected")
            log_skip(ident, details.get("hr_title") or raw_title, "izvan mainstream/Ex-Yu produkcije")
            return

        rel_year = extract_year_from_text(details["release_date"]) or parsed_y
        if 0 < rel_year < MIN_MOVIE_YEAR:
            if rel_year < ABSOLUTE_MIN_CLASSIC_YEAR or not is_pre_1970_cinema_classic_or_blockbuster(details):
                record_rejected_archive_id(ident, raw_title, rel_year, existing_archive_ids)
                inc_stat("validation_rejected")
                log_skip(
                    ident,
                    f"{details['hr_title']} ({rel_year})",
                    f"stariji od {MIN_MOVIE_YEAR}. bez TMDB klasik/blockbuster statusa",
                )
                return

        is_doc = 99 in (details.get("genre_ids") or [])
        is_anim = 16 in (details.get("genre_ids") or [])
        videos, arch_md = get_archive_item_details(ident, min_size_mb=(80 if is_anim else 160), allow_mkv=True)
        if not videos or is_episodic_or_multi_movie_container(videos):
            if videos and STRICT_EPISODE_RE.search(" ".join(v.get("filename") or "" for v in videos)):
                queue_series_candidate_for_tv_sync(ident, raw_title)
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            inc_stat("no_video_file")
            log_skip(ident, raw_title, f"nema videa >= {80 if is_anim else 160}MB ili multi-paket")
            return
        best = pick_best_video_file(videos)
        mp4_alt = pick_best_mp4_alternative(videos, exclude_url=best["stream_url"]) if best["filename"].lower().endswith(".mkv") else None
        arch_mins = best["duration_mins"]

        if is_mismatched_modern_dune(mid, ident, raw_title, best["filename"], arch_md.get("title")):
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            inc_stat("validation_rejected")
            log_skip(ident, best["filename"], "pogrešna Dina u datoteci")
            return

        if not is_doc and is_explicit_junk_item(ident, arch_md.get("title") or raw_title, best["filename"]):
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            inc_stat("junk_recorded")
            log_skip(ident, best["filename"], "junk datoteka")
            return

        if is_runtime_mismatch(details.get("runtime", 0), arch_mins, is_short_allowed=is_doc, size_mb=best["size_mb"], rel_year=rel_year):
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            inc_stat("validation_rejected")
            log_skip(ident, f"{best['filename']} ({arch_mins}m vs {details.get('runtime', 0)}m)", "nesklad trajanja")
            return

        expected_titles = [details["orig_title"], details["hr_title"], details.get("en_title", "")] + title_candidates
        if not verify_multilayer_title_and_file(best["filename"], ident, arch_md, expected_titles, rel_year, details=details):
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            inc_stat("validation_rejected")
            log_skip(ident, best["filename"], "nesklad naslova datoteke / nastavka")
            return

        q_cand = best.get("quality_score") or compute_true_quality_score(
            best["filename"], best["size_mb"], arch_mins, best.get("width", 0), best.get("height", 0), best.get("is_derivative", False)
        )
        final_tier = max(cand_tier, best.get("aspect_tier", 1), estimate_source_quality_tier(ident, best["stream_url"], str(raw_title)))
        final_special = special_flag or is_special_or_remastered_edition(ident, best["stream_url"], str(raw_title))
        is_mp4_only_fill = best["filename"].lower().endswith((".mp4", ".m4v"))
        with mem_lock:
            if not can_accept_movie_candidate(
                mid, tmdb_version_counts, tmdb_best_tier, final_tier, final_special,
                tmdb_has_mp4=tmdb_has_mp4, is_mp4_fallback=is_mp4_only_fill,
                tmdb_versions=tmdb_versions, cand_q_score=q_cand
            ):
                inc_stat("already_in_db")
                log_skip(ident, f"{details['hr_title']} [Q:{q_cand}]", "već u bazi (kvaliteta)")
                return

        require_credits = has_multiple_tmdb_versions(details["orig_title"])
        ok, reject_reason = validate_movie_match(
            ident,
            arch_md,
            arch_mins,
            details,
            expected_titles,
            rel_year,
            require_credits=require_credits,
            chosen_filename=best["filename"],
            chosen_size_mb=best["size_mb"]
        )
        if not ok or not fast_verify_stream_playable(best["stream_url"]):
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            inc_stat("validation_rejected")
            log_skip(ident, best["filename"], f"validacija/stream: {reject_reason or 'nedostupan'}")
            return

        pop_score = compute_hollywood_popularity_score(details, rel_year, q_cand)
        if save_verified_movie_row(
            ident, details, rel_year, best["stream_url"], arch_mins, pop_score,
            seen_tmdb_ids, seen_title_years, existing_archive_ids,
            tmdb_version_counts, tmdb_best_tier, tmdb_has_mp4=tmdb_has_mp4,
            tmdb_versions=tmdb_versions, all_movie_rows=all_movie_rows,
            size_mb=best["size_mb"], width=best.get("width", 0), height=best.get("height", 0),
            is_derivative=best.get("is_derivative", False), mp4_alt_file=mp4_alt,
            arch_md=arch_md, seen_concert_tmdb_ids=seen_concert_tmdb_ids
        ):
            with mem_lock:
                total_added[0] += 1

    shared_pool = ThreadPoolExecutor(max_workers=6)
    try:
        while cursor < len(remaining_pool) and time.monotonic() < deadline_ts:
            batch_num += 1
            batch_slice = remaining_pool[cursor:cursor + BATCH_SIZE_CANDIDATES]
            cursor += len(batch_slice)
            print(
                f"  ▶ Paket #{batch_num}: obrada {len(batch_slice)} kandidata (preostalo u redu: {len(remaining_pool) - cursor})...",
                flush=True
            )

            before_cnt = total_added[0]
            before_stats = dict(stats)
            futures = [shared_pool.submit(process_archive_doc, entry) for entry in batch_slice]
            timed_out_cnt = 0
            try:
                for fut in as_completed(futures, timeout=min(30, max(2.0, deadline_ts - time.monotonic()))):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                timed_out_cnt = sum(1 for f in futures if not f.done())
                for f in futures:
                    f.cancel()

            flush_rejected_buffer(force=True)
            added_in_batch = total_added[0] - before_cnt
            d_db = stats["already_in_db"] - before_stats["already_in_db"]
            d_tmdb = stats["no_tmdb_match"] - before_stats["no_tmdb_match"]
            d_vid = stats["no_video_file"] - before_stats["no_video_file"]
            d_val = (stats["validation_rejected"] + stats["junk_recorded"]) - (before_stats["validation_rejected"] + before_stats["junk_recorded"])
            print(
                f"  ✓ Paket #{batch_num} ({len(batch_slice)}) završen: dodano {added_in_batch} "
                f"| u bazi: {d_db}, bez TMDB/IMDb: {d_tmdb}, bez videa: {d_vid}, odbijeno: {d_val}, timeout: {timed_out_cnt} "
                f"(ukupno dodano: {total_added[0]}).",
                flush=True
            )

            if timed_out_cnt >= 6:
                shared_pool.shutdown(wait=False, cancel_futures=True)
                global _HTTP_SESSION
                _HTTP_SESSION = _create_fresh_http_session()
                shared_pool = ThreadPoolExecutor(max_workers=6)

            remaining_secs = deadline_ts - time.monotonic()
            if cursor >= len(remaining_pool):
                break
            if remaining_secs < MIN_REMAINING_SECONDS_FOR_NEXT_BATCH:
                print(
                    f"  ⏱ Dostignut vremenski budžet za korak 2/4 nakon {batch_num} paketa "
                    f"(dodano {total_added[0]} pojedinačnih filmova) — prijelaz na korak 3/4...",
                    flush=True
                )
                break
    finally:
        shared_pool.shutdown(wait=False, cancel_futures=True)

    print(
        f"  Ukupno dodano iz pojedinačnih zapisa: {total_added[0]} filmova "
        f"(odbačeno i zapamćeno: {stats['junk_recorded'] + stats['no_tmdb_match'] + stats['no_video_file'] + stats['validation_rejected']}, "
        f"već u bazi: {stats['already_in_db']}).",
        flush=True
    )


def sync_ex_yu_and_cult_movies(
    existing_archive_ids,
    seen_tmdb_ids,
    seen_title_years,
    tmdb_version_counts,
    tmdb_best_tier,
    tmdb_has_mp4,
    tmdb_versions,
    phase_deadline_ts,
    all_movie_rows=None,
    seen_concert_tmdb_ids=None,
):
    print("3/4 Sinkronizacija Ex-Yu filmova, kultnih klasika i TMDB žanrova...", flush=True)
    if time.monotonic() > phase_deadline_ts:
        print("  ⏱ Preskočeno zbog dostignutog vremenskog limita.", flush=True)
        return

    ex_yu_docs = {}
    for base_q in EX_YU_ARCHIVE_QUERIES:
        if time.monotonic() > phase_deadline_ts:
            break
        data = direct_json_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": base_q,
                "fl[]": ["identifier", "title", "year", "downloads"],
                "sort[]": "downloads desc",
                "rows": 100,
                "page": random.randint(1, 5),
                "output": "json"
            },
            timeout=(2.5, 4),
        )
        for doc in (data or {}).get("response", {}).get("docs", []):
            ident = doc.get("identifier")
            if ident and ident not in existing_archive_ids and ident not in ex_yu_docs:
                ex_yu_docs[ident] = doc

    added_ex_yu = [0]

    def process_ex_yu_doc(doc):
        if time.monotonic() > phase_deadline_ts:
            return
        ident = doc.get("identifier") or ""
        if not ident or ident.lower().startswith(("youtube-", "yt-")):
            return
        raw_title = doc.get("title") or ident
        if isinstance(raw_title, list):
            raw_title = raw_title[0]
        if is_explicit_junk_item(ident, raw_title) or contains_hentai_or_adult(ident, raw_title) or contains_blocked_regional_or_arabic(ident, raw_title):
            record_rejected_archive_id(ident, raw_title, doc.get("year"), existing_archive_ids)
            return

        title_candidates, parsed_y = extract_archive_title_candidates(str(raw_title), ident)
        if not title_candidates:
            record_rejected_archive_id(ident, raw_title, doc.get("year"), existing_archive_ids)
            return

        chosen_hit, _ = resolve_tmdb_hit_multi_source(title_candidates, parsed_y)
        if chosen_hit is None:
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            return

        mid = int(chosen_hit["id"])
        cand_tier = estimate_source_quality_tier(ident, "", str(raw_title))
        special_flag = is_special_or_remastered_edition(ident, "", str(raw_title))
        with mem_lock:
            if not can_accept_movie_candidate(
                mid, tmdb_version_counts, tmdb_best_tier, cand_tier, special_flag,
                tmdb_has_mp4=tmdb_has_mp4, is_mp4_fallback=True, tmdb_versions=tmdb_versions
            ):
                record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
                return

        details = get_tmdb_movie_details(mid)
        if not details or not details["poster_path"]:
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            return

        rel_year = extract_year_from_text(details["release_date"]) or parsed_y
        if 0 < rel_year < MIN_MOVIE_YEAR:
            if rel_year < ABSOLUTE_MIN_CLASSIC_YEAR or not is_pre_1970_cinema_classic_or_blockbuster(details):
                record_rejected_archive_id(ident, raw_title, rel_year, existing_archive_ids)
                return

        orig_lang = details.get("original_language", "")
        is_confirmed_ex_yu = (
            orig_lang in EX_YU_LANGS
            or check_ex_yu(ident, raw_title, details["orig_title"], details["hr_title"], " ".join(details["companies"]))
        )
        if not is_confirmed_ex_yu:
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            return

        is_anim = 16 in (details.get("genre_ids") or [])
        videos, arch_md = get_archive_item_details(ident, min_size_mb=(70 if is_anim else 130), allow_mkv=True)
        if not videos or is_episodic_or_multi_movie_container(videos):
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            return
        best = pick_best_video_file(videos)
        mp4_alt = pick_best_mp4_alternative(videos, exclude_url=best["stream_url"]) if best["filename"].lower().endswith(".mkv") else None
        arch_mins = best["duration_mins"]

        if is_runtime_mismatch(details.get("runtime", 0), arch_mins, is_short_allowed=is_anim, size_mb=best["size_mb"], rel_year=rel_year):
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            return

        expected_titles = [details["orig_title"], details["hr_title"], details.get("en_title", "")] + title_candidates
        ok, _ = validate_movie_match(
            ident,
            arch_md,
            arch_mins,
            details,
            expected_titles,
            rel_year,
            require_credits=False,
            chosen_filename=best["filename"],
            chosen_size_mb=best["size_mb"]
        )
        if not ok or not fast_verify_stream_playable(best["stream_url"]):
            record_rejected_archive_id(ident, raw_title, parsed_y, existing_archive_ids)
            return

        pop_score = compute_hollywood_popularity_score(details, rel_year, 70) + 1500.0
        hint = "Ex-Yu crtići" if is_anim else "Ex-Yu filmovi"
        if save_verified_movie_row(
            ident, details, rel_year, best["stream_url"], arch_mins, pop_score,
            seen_tmdb_ids, seen_title_years, existing_archive_ids,
            tmdb_version_counts, tmdb_best_tier, tmdb_has_mp4=tmdb_has_mp4,
            tmdb_versions=tmdb_versions, hint_genre=hint, all_movie_rows=all_movie_rows,
            size_mb=best["size_mb"], width=best.get("width", 0), height=best.get("height", 0),
            is_derivative=best.get("is_derivative", False), mp4_alt_file=mp4_alt,
            arch_md=arch_md, seen_concert_tmdb_ids=seen_concert_tmdb_ids
        ):
            with mem_lock:
                added_ex_yu[0] += 1

    if ex_yu_docs and time.monotonic() < phase_deadline_ts:
        ex_yu_list = list(ex_yu_docs.values())[:90]
        print(f"  Provjera {len(ex_yu_list)} Ex-Yu Archive kandidata...", flush=True)
        run_batched_with_deadline(
            ex_yu_list, process_ex_yu_doc, phase_deadline_ts, max_workers=6, batch_size=12, batch_timeout=25
        )
        flush_rejected_buffer(force=True)

    # Namjenska provjera Ex-Yu filmskih klasika i dugometražnih Ex-Yu crtića (prioritet prije općih seedova)
    if time.monotonic() < phase_deadline_ts:
        exyu_seed_candidates = {}
        sampled_exyu_seeds = random.sample(EX_YU_MOVIE_SEEDS, k=min(45, len(EX_YU_MOVIE_SEEDS)))

        def fetch_exyu_seed(seed_title):
            if time.monotonic() > phase_deadline_ts:
                return []
            res = direct_json_get(
                f"{TMDB_BASE}/search/movie",
                {"api_key": TMDB_API_KEY, "query": seed_title, "language": "hr-HR", "include_adult": "false"},
            )
            hits = []
            for r in (res or {}).get("results", [])[:3]:
                ol = str(r.get("original_language") or "").lower()
                if ol in EX_YU_LANGS or check_ex_yu(r.get("original_title"), r.get("title")):
                    hits.append(r)
            return hits[:1]

        with ThreadPoolExecutor(max_workers=6) as pool:
            for res_list in pool.map(fetch_exyu_seed, sampled_exyu_seeds):
                for m in res_list:
                    mid = int(m["id"])
                    if can_accept_movie_candidate(mid, tmdb_version_counts, tmdb_best_tier, tmdb_versions=tmdb_versions) and mid not in exyu_seed_candidates:
                        exyu_seed_candidates[mid] = m

        def process_exyu_seed_movie(m):
            if time.monotonic() > phase_deadline_ts:
                return
            mid = int(m["id"])
            details = get_tmdb_movie_details(mid)
            if not details or not details.get("poster_path"):
                return
            rel_d = details.get("release_date") or ""
            year = int(rel_d[:4]) if len(rel_d) >= 4 and rel_d[:4].isdigit() else 0
            if year <= 0:
                return
            is_anim = 16 in (details.get("genre_ids") or [])
            with mem_lock:
                exclude_snapshot = set(existing_archive_ids)
            match = find_best_archive_movie_match(details, year, exclude_snapshot, phase_deadline_ts, min_aspect_tier=0)
            if match:
                best_ident, best_file, best_mins, mp4_alt = match
                pop_score = compute_hollywood_popularity_score(details, year, 75) + 1800.0
                hint = "Ex-Yu crtići" if is_anim else "Ex-Yu filmovi"
                if save_verified_movie_row(
                    best_ident, details, year, best_file["stream_url"], best_mins, pop_score,
                    seen_tmdb_ids, seen_title_years, existing_archive_ids,
                    tmdb_version_counts, tmdb_best_tier, tmdb_has_mp4=tmdb_has_mp4,
                    tmdb_versions=tmdb_versions, hint_genre=hint, all_movie_rows=all_movie_rows,
                    size_mb=best_file.get("size_mb", 0), width=best_file.get("width", 0),
                    height=best_file.get("height", 0), is_derivative=best_file.get("is_derivative", False),
                    mp4_alt_file=mp4_alt, seen_concert_tmdb_ids=seen_concert_tmdb_ids
                ):
                    with mem_lock:
                        added_ex_yu[0] += 1

        if exyu_seed_candidates:
            print(f"  Ciljana provjera {len(exyu_seed_candidates)} Ex-Yu filmskih klasika na Archive.org...", flush=True)
            run_batched_with_deadline(
                list(exyu_seed_candidates.values()), process_exyu_seed_movie, phase_deadline_ts, max_workers=6, batch_size=10, batch_timeout=25
            )

    if time.monotonic() > phase_deadline_ts:
        print(f"  Dodano {added_ex_yu[0]} Ex-Yu filmova (vremenski budžet koraka 3/4 iskorišten).", flush=True)
        return

    all_seeds = CULT_AND_ANIMATION_SEEDS
    sampled_seeds = random.sample(all_seeds, k=min(TMDB_SEED_SAMPLE_PER_RUN, len(all_seeds)))
    candidates = {}

    def fetch_seed(seed_title):
        if time.monotonic() > phase_deadline_ts:
            return []
        res = direct_json_get(f"{TMDB_BASE}/search/movie", {"api_key": TMDB_API_KEY, "query": seed_title, "language": "hr-HR", "include_adult": "false"})
        return (res or {}).get("results", [])[:2]

    with ThreadPoolExecutor(max_workers=6) as pool:
        for res_list in pool.map(fetch_seed, sampled_seeds):
            for m in res_list:
                mid = int(m["id"])
                rel_y = extract_year_from_text(m.get("release_date") or "")
                if 0 < rel_y < ABSOLUTE_MIN_CLASSIC_YEAR:
                    continue
                if can_accept_movie_candidate(mid, tmdb_version_counts, tmdb_best_tier, tmdb_versions=tmdb_versions) and mid not in candidates and not is_future_release(m.get("release_date") or ""):
                    candidates[mid] = (m, None)

    for tmdb_genre_id, hr_genre_label, min_votes in random.sample(TMDB_DISCOVER_GENRE_SEEDS, k=8):
        if time.monotonic() > phase_deadline_ts:
            break
        discover_page = random.randint(1, 15)
        data = direct_json_get(
            f"{TMDB_BASE}/discover/movie",
            {
                "api_key": TMDB_API_KEY,
                "language": "hr-HR",
                "with_genres": tmdb_genre_id,
                "without_genres": "16,99",
                "primary_release_date.gte": f"{MIN_MOVIE_YEAR}-01-01",
                "include_adult": "false",
                "vote_count.gte": min_votes,
                "sort_by": "vote_count.desc",
                "page": discover_page
            }
        )
        for m in (data or {}).get("results", []):
            mid = int(m["id"])
            if can_accept_movie_candidate(mid, tmdb_version_counts, tmdb_best_tier, tmdb_versions=tmdb_versions) and mid not in candidates and not is_future_release(m.get("release_date") or ""):
                if not contains_blocked_regional_or_arabic(m.get("original_title"), m.get("title"), orig_lang=m.get("original_language", "")):
                    candidates[mid] = (m, hr_genre_label)

    cand_items = list(candidates.values())[:220]
    print(f"  Brza provjera uzorka od {len(cand_items)} TMDB kandidata na Archive.org...", flush=True)
    added_tmdb = [0]

    def process_tmdb_cand(item):
        if time.monotonic() > phase_deadline_ts:
            return
        m, hint_genre = item
        mid = int(m["id"])
        with mem_lock:
            if not can_accept_movie_candidate(mid, tmdb_version_counts, tmdb_best_tier, tmdb_versions=tmdb_versions):
                return
            min_req_tier = 1 if tmdb_best_tier.get(mid, -1) == 0 else (2 if tmdb_version_counts.get(mid, 0) > 0 else 0)

        rel_date = m.get("release_date") or ""
        year = int(rel_date[:4]) if len(rel_date) >= 4 and rel_date[:4].isdigit() else 0
        if 0 < year < ABSOLUTE_MIN_CLASSIC_YEAR:
            return
        details = get_tmdb_movie_details(mid)
        if not details or not details["poster_path"]:
            return
        if not is_allowed_mainstream_production(details):
            return
        if 0 < year < MIN_MOVIE_YEAR and not is_pre_1970_cinema_classic_or_blockbuster(details):
            return
        if details["runtime"] > 0 and details["runtime"] < 55:
            return

        with mem_lock:
            exclude_snapshot = set(existing_archive_ids)
        match = find_best_archive_movie_match(details, year, exclude_snapshot, phase_deadline_ts, min_aspect_tier=min_req_tier)
        if match:
            best_ident, best_file, best_mins, mp4_alt = match
            pop_score = compute_hollywood_popularity_score(details, year, 75)
            if save_verified_movie_row(
                best_ident, details, year, best_file["stream_url"], best_mins, pop_score,
                seen_tmdb_ids, seen_title_years, existing_archive_ids,
                tmdb_version_counts, tmdb_best_tier, tmdb_has_mp4=tmdb_has_mp4,
                tmdb_versions=tmdb_versions, hint_genre=hint_genre, all_movie_rows=all_movie_rows,
                size_mb=best_file.get("size_mb", 0), width=best_file.get("width", 0),
                height=best_file.get("height", 0), is_derivative=best_file.get("is_derivative", False),
                mp4_alt_file=mp4_alt, seen_concert_tmdb_ids=seen_concert_tmdb_ids
            ):
                with mem_lock:
                    added_tmdb[0] += 1

    run_batched_with_deadline(
        cand_items, process_tmdb_cand, phase_deadline_ts, max_workers=6, batch_size=12, batch_timeout=25
    )

    print(f"  Dodano {added_ex_yu[0]} Ex-Yu i {added_tmdb[0]} kultnih/žanrovskih filmova.", flush=True)


def discover_layered_multi_file_bundles(sub_layers, existing_archive_ids, deadline_ts):
    pool_cols = APPROVED_NODE_IDS + [ident for ident, _ in sub_layers] + LARGE_FLAT_BUCKETS
    ordered_collections = random.sample(pool_cols, k=min(35, len(pool_cols)))

    discovered = []
    seen_ids = set(PINNED_MULTI_FILE_BUNDLES)

    bundle_kw_clause = '(format:"ISO Image" OR title:(iso OR dvd OR pack OR collection OR trilogy OR quadrilogy OR anthology OR boxset OR "box set" OR movies OR films OR cartoons OR marathon OR classics))'

    for col_id in ordered_collections:
        if time.monotonic() > deadline_ts or len(discovered) >= MAX_DYNAMIC_BUNDLES_PER_RUN:
            break
        q = (
            f'mediatype:movies AND collection:{col_id} AND {bundle_kw_clause} '
            f'AND -subject:"tv series" AND -subject:television AND -subject:news AND -subject:sports AND -subject:music'
        )
        data = direct_json_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": q,
                "fl[]": ["identifier", "title", "downloads"],
                "sort[]": random.choice(["downloads desc", "addeddate desc"]),
                "rows": 35,
                "page": random.randint(1, 8),
                "output": "json",
            },
            timeout=(2.5, 4),
        )
        for doc in (data or {}).get("response", {}).get("docs", []):
            ident = (doc.get("identifier") or "").strip()
            if not ident or ident in seen_ids or ident in existing_archive_ids or f"bundle_checked:{ident}" in existing_archive_ids:
                continue
            raw_t = doc.get("title") or ident
            if isinstance(raw_t, list):
                raw_t = raw_t[0]
            if BUNDLE_NOISE_RE.search(f"{ident} {raw_t}") or is_explicit_junk_item(ident, raw_t) or contains_hentai_or_adult(ident, raw_t) or contains_blocked_regional_or_arabic(ident, raw_t):
                record_rejected_archive_id(f"bundle_checked:{ident}", raw_t, 0, existing_archive_ids)
                continue
            seen_ids.add(ident)
            discovered.append(ident)
            if len(discovered) >= MAX_DYNAMIC_BUNDLES_PER_RUN:
                break

    flush_rejected_buffer(force=True)
    return discovered


def sync_multi_file_movie_bundles(
    sub_layers,
    existing_archive_ids,
    seen_tmdb_ids,
    seen_title_years,
    tmdb_version_counts,
    tmdb_best_tier,
    tmdb_has_mp4,
    tmdb_versions,
    deadline_ts,
    all_movie_rows=None,
    seen_concert_tmdb_ids=None,
):
    print("4/4 Završno izvlačenje preostalih filmova iz ugniježđenih multi-file paketa...", flush=True)
    if time.monotonic() > deadline_ts:
        print("  ⏱ Preskočeno zbog dostignutog vremenskog limita.", flush=True)
        return

    dynamic_bundles = discover_layered_multi_file_bundles(sub_layers, existing_archive_ids, deadline_ts)
    all_bundles = list(PINNED_MULTI_FILE_BUNDLES) + dynamic_bundles
    print(f"  Pronađeno {len(dynamic_bundles)} novih multi-file kandidata u hijerarhijskim granama.", flush=True)

    added_total = [0]

    for bundle_ident in all_bundles:
        if time.monotonic() > deadline_ts:
            break

        is_pinned = bundle_ident in PINNED_MULTI_FILE_BUNDLES
        videos, arch_md = get_archive_item_details(bundle_ident, min_size_mb=120, allow_mkv=True)
        if not videos:
            if not is_pinned:
                record_rejected_archive_id(f"bundle_checked:{bundle_ident}", bundle_ident, 0, existing_archive_ids)
            continue

        if not is_pinned and len(videos) > MAX_VIDEOS_PER_BUNDLE * 2:
            record_rejected_archive_id(f"bundle_checked:{bundle_ident}", bundle_ident, 0, existing_archive_ids)
            continue

        raw_bundle_title = arch_md.get("title") or bundle_ident
        if isinstance(raw_bundle_title, list):
            raw_bundle_title = raw_bundle_title[0]
        if not is_pinned and (BUNDLE_NOISE_RE.search(f"{bundle_ident} {raw_bundle_title}") or BAD_TITLE_MARKER_RE.search(str(raw_bundle_title))):
            record_rejected_archive_id(f"bundle_checked:{bundle_ident}", raw_bundle_title, 0, existing_archive_ids)
            continue

        bundle_year = extract_clean_film_year_from_filename(str(arch_md.get("year") or arch_md.get("date") or raw_bundle_title or bundle_ident))

        deduped_files = {}
        for v in videos:
            fname = v.get("filename") or ""
            mins = int(v.get("duration_mins") or 0)
            if mins > 0 and mins < 55:
                continue
            if is_explicit_junk_item(bundle_ident, "", fname) or BAD_TITLE_MARKER_RE.search(fname):
                continue
            clean_t, year = clean_filename_to_title(fname, fallback_to_stem=False)
            if not clean_t or len(clean_t) < 2 or BAD_TITLE_MARKER_RE.search(clean_t):
                c_title, c_year = probe_video_container_title(v.get("stream_url") or "")
                if c_title:
                    clean_t, year = c_title, (year or c_year)
                else:
                    clean_t, year = clean_filename_to_title(fname, fallback_to_stem=True)
            if not clean_t or len(clean_t) < 2 or BAD_TITLE_MARKER_RE.search(clean_t):
                continue
            stem_key = re.sub(r"(?i)\.ia$", "", fname.rsplit("/", 1)[-1].rsplit(".", 1)[0]).lower()
            is_mp4 = fname.lower().endswith(".mp4")
            tier = int(v.get("aspect_tier", 1))
            score = (tier, 0 if (not v.get("is_derivative") and is_mp4) else 1, v.get("size_mb", 0))
            if stem_key not in deduped_files or score > deduped_files[stem_key][0]:
                deduped_files[stem_key] = (score, v, clean_t, year)

        if not is_pinned and not (3 <= len(deduped_files) <= MAX_VIDEOS_PER_BUNDLE):
            record_rejected_archive_id(f"bundle_checked:{bundle_ident}", bundle_ident, 0, existing_archive_ids)
            continue

        sorted_entries = sorted(deduped_files.values(), key=lambda e: (e[1].get("filename") or "").lower())
        print(f"  • {bundle_ident}: pronađeno {len(sorted_entries)} dugometražnih video zapisa za provjeru...", flush=True)
        bundle_added = [0]

        def process_bundle_entry(entry):
            if time.monotonic() > deadline_ts:
                return
            _, v, clean_t, parsed_y = entry
            fname = v["filename"]
            stream_url = v["stream_url"]
            arch_mins = int(v.get("duration_mins") or 0)

            explicit_mid = EXPLICIT_BUNDLE_FILE_TMDB_MAP.get(
                (bundle_ident.lower(), unquote(fname).strip().lower()), 0
            )

            if explicit_mid <= 0:
                if contains_hentai_or_adult(fname, clean_t) or contains_blocked_regional_or_arabic(fname, clean_t):
                    return

                search_y = parsed_y if parsed_y > 0 else (bundle_year if ABSOLUTE_MIN_CLASSIC_YEAR <= bundle_year <= MAX_MOVIE_YEAR else 0)
                if 0 < search_y < ABSOLUTE_MIN_CLASSIC_YEAR:
                    return
                chosen_hit, _ = resolve_tmdb_hit_multi_source([clean_t], search_y)
                if chosen_hit is None:
                    return
                mid = int(chosen_hit["id"])
            else:
                mid = explicit_mid

            catalog_arch_id = f"{bundle_ident},tmdb-{mid}"
            cand_tier = max(int(v.get("aspect_tier", 1)), estimate_source_quality_tier(fname, stream_url, clean_t))
            special_flag = is_special_or_remastered_edition(fname, stream_url, clean_t)
            q_bundle = v.get("quality_score") or compute_true_quality_score(
                fname, v.get("size_mb", 0), arch_mins, v.get("width", 0), v.get("height", 0), v.get("is_derivative", False)
            )

            with mem_lock:
                if catalog_arch_id in existing_archive_ids:
                    return
                if not can_accept_movie_candidate(
                    mid, tmdb_version_counts, tmdb_best_tier, cand_tier, special_flag,
                    tmdb_has_mp4=tmdb_has_mp4, is_mp4_fallback=True,
                    tmdb_versions=tmdb_versions, cand_q_score=q_bundle
                ):
                    return

            details = get_tmdb_movie_details(mid)
            if not details or not details["poster_path"]:
                return
            if details.get("adult") or (details.get("status") and details["status"] != "Released"):
                return
            if is_future_release(details.get("release_date") or ""):
                return
            if BAD_TITLE_MARKER_RE.search(details["hr_title"]) or BAD_TITLE_MARKER_RE.search(details["orig_title"]):
                return

            if not is_allowed_mainstream_production(details) and explicit_mid <= 0:
                return
            rel_year = extract_year_from_text(details["release_date"]) or parsed_y
            if 0 < rel_year < MIN_MOVIE_YEAR and explicit_mid <= 0:
                if rel_year < ABSOLUTE_MIN_CLASSIC_YEAR or not is_pre_1970_cinema_classic_or_blockbuster(details):
                    return

            orig_lang = details.get("original_language", "")
            if explicit_mid <= 0:
                if has_sequel_number_mismatch([details["orig_title"], details["hr_title"], details.get("en_title", "")], fname, clean_t):
                    return
                if contains_blocked_regional_or_arabic(details["orig_title"], details["hr_title"], orig_lang=orig_lang):
                    return
                if is_foreign_dub_without_english(arch_md, bundle_ident, fname, orig_lang):
                    return

            is_doc = 99 in (details.get("genre_ids") or [])
            if is_doc and explicit_mid <= 0:
                return
            if is_runtime_mismatch(details.get("runtime", 0), arch_mins, is_short_allowed=False, size_mb=v.get("size_mb", 0), rel_year=rel_year):
                return

            if not fast_verify_stream_playable(stream_url):
                return

            pop_score = compute_hollywood_popularity_score(details, rel_year, q_bundle)
            if save_verified_movie_row(
                catalog_arch_id,
                details,
                rel_year,
                stream_url,
                arch_mins,
                pop_score,
                seen_tmdb_ids,
                seen_title_years,
                existing_archive_ids,
                tmdb_version_counts,
                tmdb_best_tier,
                tmdb_has_mp4=tmdb_has_mp4,
                tmdb_versions=tmdb_versions,
                hint_genre=None,
                all_movie_rows=all_movie_rows,
                size_mb=v.get("size_mb", 0),
                width=v.get("width", 0),
                height=v.get("height", 0),
                is_derivative=v.get("is_derivative", False),
                arch_md=arch_md,
                seen_concert_tmdb_ids=seen_concert_tmdb_ids,
            ):
                with mem_lock:
                    bundle_added[0] += 1
                    added_total[0] += 1

        timed_out = run_batched_with_deadline(
            sorted_entries, process_bundle_entry, deadline_ts, max_workers=6, batch_size=12, batch_timeout=25
        )
        print(f"    ✓ {bundle_ident}: dodano {bundle_added[0]} filmova.", flush=True)
        if not is_pinned and not timed_out:
            record_rejected_archive_id(f"bundle_checked:{bundle_ident}", bundle_ident, 0, existing_archive_ids)

    flush_rejected_buffer(force=True)
    print(f"  Ukupno dodano iz multi-file paketa: {added_total[0]} filmova.", flush=True)


def run_movies_sync():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_MOVIES_SYNC_SECONDS
    print(f"=== [FILMOVI] Pokretanje brze hijerarhijske sinkronizacije igranih, animiranih i Ex-Yu filmova ({MIN_MOVIE_YEAR}.–{MAX_MOVIE_YEAR}.) ===", flush=True)
    existing_archive_ids, seen_tmdb_ids, seen_title_years, all_movie_rows = fetch_existing_catalog_state("movie")
    c_arch_ids, c_tmdb_ids, _, _ = fetch_existing_catalog_state("concert")
    existing_archive_ids.update(c_arch_ids)
    seen_concert_tmdb_ids = set(c_tmdb_ids)

    tmdb_version_counts, tmdb_best_tier, tmdb_has_mp4, tmdb_versions = build_movie_version_maps(all_movie_rows)
    print(f"  U bazi već postoji {len(seen_tmdb_ids)} potvrđenih filmova ({sum(tmdb_version_counts.values())} verzija).", flush=True)

    restore_falsely_disabled_audit_movies(
        all_movie_rows, existing_archive_ids, seen_tmdb_ids, seen_title_years,
        tmdb_version_counts, tmdb_versions
    )
    phase1_deadline = min(deadline_ts, time.monotonic() + PHASE1_AUDIT_MAX_SECONDS)
    audit_and_repair_existing_movies(
        all_movie_rows, existing_archive_ids, seen_tmdb_ids, seen_title_years,
        tmdb_version_counts, tmdb_best_tier, tmdb_has_mp4, tmdb_versions, phase1_deadline
    )
    sync_curated_movie_exceptions(
        all_movie_rows, existing_archive_ids, seen_tmdb_ids, seen_title_years,
        tmdb_version_counts, tmdb_best_tier, tmdb_has_mp4, tmdb_versions
    )

    sub_layers = map_approved_movie_subtrees(deadline_ts)
    print(
        f"  Mapirano {len(APPROVED_NODE_IDS)} odobrenih čvorova + {len(sub_layers)} dubljih podgrana.",
        flush=True
    )

    phase2_deadline = min(deadline_ts, time.monotonic() + PHASE2_DIRECT_MOVIES_MAX_SECONDS)
    mine_direct_movies_from_branches(
        sub_layers, existing_archive_ids, seen_tmdb_ids, seen_title_years,
        tmdb_version_counts, tmdb_best_tier, tmdb_has_mp4, tmdb_versions, phase2_deadline,
        all_movie_rows=all_movie_rows, seen_concert_tmdb_ids=seen_concert_tmdb_ids
    )

    phase3_deadline = min(deadline_ts, time.monotonic() + PHASE3_CURATED_AND_EXYU_MAX_SECONDS)
    sync_ex_yu_and_cult_movies(
        existing_archive_ids, seen_tmdb_ids, seen_title_years,
        tmdb_version_counts, tmdb_best_tier, tmdb_has_mp4, tmdb_versions, phase3_deadline,
        all_movie_rows=all_movie_rows, seen_concert_tmdb_ids=seen_concert_tmdb_ids
    )

    sync_multi_file_movie_bundles(
        sub_layers, existing_archive_ids, seen_tmdb_ids, seen_title_years,
        tmdb_version_counts, tmdb_best_tier, tmdb_has_mp4, tmdb_versions, deadline_ts,
        all_movie_rows=all_movie_rows, seen_concert_tmdb_ids=seen_concert_tmdb_ids
    )

    flush_rejected_buffer(force=True)
    elapsed_mins = (time.monotonic() - start_ts) / 60.0
    print(f"=== [FILMOVI] Završeno za {elapsed_mins:.1f} min! Ukupno filmova u katalogu: {len(seen_tmdb_ids)} ({sum(tmdb_version_counts.values())} verzija) ===", flush=True)


if __name__ == "__main__":
    run_movies_sync()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
