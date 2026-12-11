import calendar
import json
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

import sync_common as sc
from sync_common import (
    is_archive_outage_active,
    verify_archive_org_available,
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
    PRO_WRESTLING_AND_PPV_RE,
    fetch_existing_catalog_state,
    get_archive_item_details,
    get_tmdb_movie_details,
    has_multiple_tmdb_versions,
    has_sequel_number_mismatch,
    is_allowed_mainstream_production,
    is_foreign_dub_without_english,
    is_future_release,
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    pick_best_video_file,
    probe_video_container_title,
    sanitize_tmdb_rating,
    supabase_deactivate_archive_id,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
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

MAX_MINE_DURATION_SECONDS = 42 * 60
TARGET_CANDIDATES_PER_RUN = 800
MAX_PAGES_PER_MONTH_SLICE = 6
UPLOADER_RESERVE_SECONDS = 10 * 60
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
    if vote_avg >= 7.3 and vote_cnt >= 250:
        return True
    if vote_avg >= 6.8 and vote_cnt >= 900:
        return True
    if vote_cnt >= 1800 or (popularity >= 22.0 and vote_cnt >= 200):
        return True
    return False
MIN_HD_FILE_SIZE_MB = 350
MAX_HD_FILE_SIZE_MB = 14000
MAX_FILES_PER_MULTI_ITEM = 25
MIN_ITEM_SIZE_BYTES = 400_000_000
MAX_VERSIONS_PER_MOVIE = 3
CHECKPOINT_ARCHIVE_ID = "checkpoint:hd_miner_smart_v3"

RESTRICTED_REGIONAL_LANGS = {"ja", "ko", "zh", "cn", "th", "vi", "el", "tr", "he", "iw"}
MIN_RESTRICTED_LANG_TMDB_RATING = 7.6
MIN_RESTRICTED_LANG_TMDB_POPULARITY = 12.0

MULTI_PACKAGE_HINT_RE = re.compile(
    r"(?i)\b(?:filmography|complete|collection|anthology|trilogy|quadrilogy|"
    r"pack|boxset|box[\s._-]*set|volumes|vol\.?\s*\d|movies|films|cartoons)\b"
)

DOCTOR_WHO_RE = re.compile(r"(?i)\b(?:doctor|doktor)[\s._-]*who\b")

BLOCKED_LGBT_RE = re.compile(
    r"(?i)(?:\b(?:gay|gays|gej|gejevi|gejeva|homoseksual\w*|homosexual\w*|queer|lgbt\w*|"
    r"all[\s._-]*male|male[\s._-]*gay|men[\s._-]*on[\s._-]*men|man[\s._-]*on[\s._-]*man|"
    r"boy[\s._-]*love|yaoi|bara|twinks?|bareback\w*|pat[\s._-]*rocco|mondo[\s._-]*rocco|"
    r"bruce[\s._-]*labruce|tom[\s._-]*of[\s._-]*finland|bel[\s._-]*ami|corbin[\s._-]*fisher|"
    r"sean[\s._-]*cody|cockyboys|lucas[\s._-]*entertainment|falcon[\s._-]*studios|"
    r"titan[\s._-]*men|raging[\s._-]*stallion|kristen[\s._-]*bjorn|cazzo[\s._-]*film|istospoln\w*|"
    r"la[\s._-]*putiza|putiza|jotos|maricones|chichifos|analife|puss[\s._-]*bucket)\b)"
)

BLOCKED_NON_MOVIE_COMPILATION_RE = re.compile(
    r"(?i)(?:\b(?:computer\s+animation\s+(?:showcase|classics|celebration|magic)|"
    r"computer\s+(?:visions|magic|dreams)|mind'?s\s+eye\b.*(?:computer|animation)|"
    r"animation\s+(?:showcase|festival|anthology|compilation|demo|reel)|"
    r"siggraph|demoreel|demo[\s._-]*reel|vhs[\s._-]*rip\s+compilation)\b)"
)


def is_allowed_east_asian_movie(details, target_media_type):
    """Propušta istočnoazijske, grčke, turske i izraelske filmove samo ako su vrhunski po TMDB-u."""
    if target_media_type != "movie":
        return True
    orig_lang = (details.get("original_language") or "").lower()
    if orig_lang in RESTRICTED_REGIONAL_LANGS:
        vote_avg = float(details.get("vote_average") or 0.0)
        tmdb_pop = float(details.get("popularity") or 0.0)
        if vote_avg < MIN_RESTRICTED_LANG_TMDB_RATING or tmdb_pop < MIN_RESTRICTED_LANG_TMDB_POPULARITY:
            return False
    return True


def build_monthly_windows():
    """Svi mjeseci uploada od 2026-12 unatrag do 2006-01 (cijela povijest Archive.org videa)."""
    windows = []
    for yr in range(2026, 2005, -1):
        for mo in range(12, 0, -1):
            last_day = calendar.monthrange(yr, mo)[1]
            label = f"{yr}-{mo:02d}"
            d_from = f"{yr}-{mo:02d}-01T00:00:00Z"
            d_to = f"{yr}-{mo:02d}-{last_day:02d}T23:59:59Z"
            windows.append((label, d_from, d_to))
    return windows


ALLOWED_COLLECTION_FILTER = (
    '(collection:opensource_movies OR collection:additional_collections_video '
    'OR collection:moviesandfilms OR collection:feature_films '
    'OR collection:feature_films_unsorted OR collection:dvdtray '
    'OR collection:dvdtray_inbox OR collection:vhsvault)'
)

HD_SIGNAL_FILTER = (
    '(1080p OR 2160p OR 4k OR BluRay OR BDRip OR BRRip OR WEB-DL OR WEBRip '
    'OR HDRip OR x265 OR HEVC OR REMUX OR x264 OR H264 OR Criterion OR Arrow '
    'OR Eureka OR "Kino Lorber" OR Imprint OR Radiance OR "Disk Kino" OR BFI '
    'OR "Vinegar Syndrome" OR "Shout Factory" OR Indicator OR Carlotta OR "Second Sight" '
    'OR filmography OR trilogy OR anthology OR collection OR DVD)'
)

IMDB_ID_RE = re.compile(r"\b(tt\d{7,8})\b", re.IGNORECASE)
EPISODE_MARKER_RE = re.compile(
    r"(?i)(?:\b\d{1,2}x(?!264\b|265\b|480\b|540\b|576\b|720\b|1080\b)\d{2,3}\b|\bs\d{1,2}e\d{1,3}\b|\bseason\s*\d+\b|\bepisode\s*\d+\b)"
)
PART2_ONLY_RE = re.compile(r"(?i)(?:^|[\s._(\[-])(?:part|pt|disc|disk|cd|side)[\s._-]*([2-9])\b")
PART1_MARKER_RE = re.compile(r"(?i)(?:^|[\s._(\[-])(?:part|pt|disc|disk|cd|side)[\s._-]*1\b")
JUNK_NOISE_RE = re.compile(
    r"(?i)(?:\b(?:trailer|sample|teaser|cam|hdcam|camrip|ts|hdts|tc|telesync|telecine|featurette|parody|rifftrax|"
    r"commentary|walkthrough|longplay|gameplay|playthrough|speedrun|olympic|championship|"
    r"tournament|sermon|church|prayer|lecture|course|podcast|vlog|karaoke|"
    r"clipchamp|legendary[\s._-]+entrance|opening[\s._-]+scene|ending[\s._-]+scene|fight[\s._-]+scene|best[\s._-]+scenes?|movie[\s._-]+clip|"
    r"thomas[\s._-]*(?:&|and)[\s._-]*friends|the[\s._-]+wiggles|sesame[\s._-]+street|elmo'?s[\s._-]+potty[\s._-]+time|"
    r"tv[\s._-]+burp|benny[\s._-]+hill|smeg[\s._-]+outs|smeg[\s._-]+ups|outtakes|gag[\s._-]+reel|"
    r"wrestling|stardom|tjpw|seadlinnng|oz\s+academy|marvelous\s+10th|"
    r"formula\s*1|grand\s+prix|motogp|nascar|super\s+bowl|world\s+cup|uefa|fifa|highlights|full\s+race|full\s+match)\b|"
    r"дискуссионный\s+клуб|телепередача|выпуск|прямой\s+эфир|"
    r"tour\s+de\s+france|giro\s+d['\s]?italia|making[\s._-]+of|behind[\s._-]+the[\s._-]+scenes)"
)
GENERIC_STEM_RE = re.compile(
    r"(?i)^(?:(?:img|vid|mov|dsc|dcim|title|dvd|disc|disk|cd|part|pt|file|track|chapter|vts|segment|feature|main|rip|stream|video|movie|film|output|final|encode)[\s._-]*\d*|"
    r"vts[\s._-]*\d+[\s._-]*\d*|dvd[\s._-]*video|screen[\s._-]*recording.*|"
    r"snapsave|rumble|original|m4v\d+|nveexport|[a-z]\d+[\s._-]*t\d+|\d+[\s._-]*\d+|"
    r"[0-9a-f]{12,}|[a-z0-9]{10,})$"
)

EXPLICIT_DUB_RE = re.compile(
    r"(?i)(?:^|[\s._(\[-])(?:lat|latino|castellano|doblado|espanol|español|audio[\s._-]*esp|"
    r"peliculasbluray|cinecalidad|gnula|repelis|cuevana|wawacity|zone[\s._-]*telechargement|torrent9|cpasbien|"
    r"dublado|vff|vfq|truefrench|italian[\s._-]*dub|german[\s._-]*dub|russian[\s._-]*dub|"
    r"hindi[\s._-]*dub|lektor|pldub|dubbed)(?:$|[\s._)\]-])"
)
FOREIGN_TAG_RE = re.compile(
    r"(?i)(?:^|[\s._(\[-])(?:esp|spa|spanish|french|fra|fre|italian|ita|german|ger|deu|deutsch|"
    r"russian|rus|portuguese|por|pt[\s._-]*br|hindi|hin|tamil|telugu|turkish|tur|arabic|ara|"
    r"polish|pol|pl|dutch|nld|swedish|swe|korean|kor|japanese|jap|jpn|chinese|chi|mandarin|cantonese)(?:$|[\s._)\]-])"
)
ENGLISH_OR_DUAL_RE = re.compile(
    r"(?i)(?:^|[\s._(\[-])(?:eng|english|dual|dual[\s._-]*audio|multi|multi[\s._-]*audio|vostfr|ensub|ensubbed|subbed|subs|subtitles|altyaz[ıi])(?:$|[\s._)\]-])"
)

NARRATIVE_GENRE_IDS = {28, 12, 16, 35, 80, 18, 10751, 14, 36, 27, 9648, 10749, 878, 10770, 53, 10752, 37}

CLASSICAL_JAZZ_RE = re.compile(
    r"(?i)\b(?:symphon\w*|philharmon\w*|orchestra\w*|jazz|blues|opera|ballet|classical|concerto|sonata|"
    r"quartet|quintet|chamber\s+music|mozart|beethoven|bach|chopin|tchaikovsky|vivaldi|verdi|puccini|"
    r"mahler|brahms|debussy|stravinsky|miles\s+davis|john\s+coltrane|duke\s+ellington|louis\s+armstrong|"
    r"ella\s+fitzgerald|bb\s+king|b\.b\.\s+king|eric\s+clapton.*blues|montreux\s+jazz)\b"
)
ROCK_METAL_RE = re.compile(
    r"(?i)\b(?:rock|metal|heavy\s+metal|thrash|death\s+metal|black\s+metal|punk|hardcore|grunge|alternative|"
    r"indie\s+rock|prog\s+rock|psychedelic|gwar|horse\s+the\s+band|metallica|iron\s+maiden|megadeth|slayer|anthrax|pantera|"
    r"slipknot|korn|system\s+of\s+a\s+down|tool|rammstein|ac/?dc|led\s+zeppelin|pink\s+floyd|queen|"
    r"rolling\s+stones|the\s+who|black\s+sabbath|deep\s+purple|judas\s+priest|motorhead|motörhead|"
    r"nirvana|pearl\s+jam|soundgarden|foo\s+fighters|red\s+hot\s+chili|green\s+day|blink[\s._-]*182|"
    r"linkin\s+park|muse|radiohead|oasis|blur|u2|coldplay|depeche\s+mode|the\s+cure|jimi\s+hendrix|"
    r"doors|bon\s+jovi|guns\s+n['\s]?roses|aerosmith|van\s+halen|kiss|rush|genesis|yes|king\s+crimson|"
    r"dream\s+theater|nightwish|sepultura|gojira|mastodon|opeth|in\s+flames|wacken|download\s+festival|"
    r"monsters\s+of\s+rock|woodstock|glastonbury|rock\s+in\s+rio)\b"
)

_REJECTED_BUFFER = []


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


def sync_discovered_uploaders_to_supabase(uploader_emails):
    """Trajno sprema sve novootkrivene uploadere u Supabase tablicu trusted_uploaders."""
    clean_emails = sorted({
        str(e).strip().lower()
        for e in (uploader_emails or [])
        if e and "@" in str(e)
    })
    if not clean_emails or not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return 0
    try:
        r = _HTTP_SESSION.post(
            f"{SUPABASE_URL}/rest/v1/trusted_uploaders",
            params={"on_conflict": "email"},
            headers=_supabase_headers(prefer="resolution=ignore-duplicates,return=minimal"),
            json=[{"email": em, "is_active": True} for em in clean_emails],
            timeout=(5, 20),
        )
        if r.status_code in (200, 201, 204):
            return len(clean_emails)
    except Exception:
        pass
    return 0


CONCERT_EVENT_HINT_RE = re.compile(
    r"(?i)\b(?:live\s+at|live\s+in|live\s+from|live\s+on|concert|in\s+concert|unplugged|mtv|"
    r"world\s+tour|tour\s+\d{4}|symphony|philharmonic|festival|ao\s+vivo|bootleg|"
    r"music\s+videos?|videography|home\s+video|rusted\s+pieces|monsters\s+of\s+rock|"
    r"rock\s+in\s+rio|wacken|woodstock|glastonbury|donington|budokan|wembley)\b"
)


def classify_concert_route(details, arch_md, ident, filename, raw_title):
    """Prepoznaje koncerte i glazbene filmove (čak i bez TMDB žanra 10402) te vraća ('concert', ['Rock i Metal' | 'Pop glazba' | 'Klasika i Jazz'])."""
    g_ids = set(details.get("genre_ids") or [])
    blob = " ".join(
        str(x) for x in [
            ident,
            filename,
            raw_title,
            details.get("orig_title") or "",
            details.get("hr_title") or "",
            details.get("overview_hr") or "",
            arch_md.get("subject") or "",
            arch_md.get("description") or "",
        ] if x
    )

    is_classical_artist = bool(CLASSICAL_JAZZ_RE.search(blob))
    is_rock_artist = bool(ROCK_METAL_RE.search(blob))
    has_concert_hint = bool(CONCERT_EVENT_HINT_RE.search(blob))
    is_pop_legend = bool(re.search(
        r"(?i)\b(?:beatles|the\s+beatles|john\s+lennon|paul\s+mccartney|george\s+harrison|ringo\s+starr|"
        r"elvis\s+presley|michael\s+jackson|prince|madonna|david\s+bowie|bob\s+dylan|"
        r"abba|bee\s+gees|spice\s+girls|one\s+direction|bts|weird\s+al\s+yankovic)\b",
        blob,
    ))

    is_concert = False
    if 10402 in g_ids and not (g_ids & NARRATIVE_GENRE_IDS):
        is_concert = True
    elif 10402 in g_ids and (has_concert_hint or is_classical_artist or is_rock_artist or is_pop_legend):
        is_concert = True
    elif not (g_ids & (NARRATIVE_GENRE_IDS - {10770})) and (
        (is_rock_artist and (has_concert_hint or 99 in g_ids or not g_ids))
        or (is_classical_artist and (has_concert_hint or 99 in g_ids or not g_ids))
        or (is_pop_legend and has_concert_hint)
    ):
        is_concert = True

    if not is_concert:
        return None, None

    if is_classical_artist:
        return "concert", ["Klasika i Jazz"]
    if is_rock_artist:
        return "concert", ["Rock i Metal"]
    return "concert", ["Pop glazba"]


def has_non_original_dub_audio(arch_md, ident, filename, raw_title, orig_lang, tmdb_details=None):
    """Vraća True ako je datoteka sinkronizirana na strani jezik umjesto originalnog audija."""
    if is_foreign_dub_without_english(arch_md, ident, filename, orig_lang, tmdb_details=tmdb_details):
        return True

    fn_clean = unquote(str(filename or ""))
    meta_lang = str(arch_md.get("language") or "").lower()
    combined = f"{ident} {fn_clean} {raw_title}"
    lang_norm = (orig_lang or "").lower()

    if EXPLICIT_DUB_RE.search(combined):
        if not re.search(r"(?i)\b(?:dual|multi)\b", combined):
            return True

    if lang_norm == "en":
        if meta_lang and not any(k in meta_lang for k in ("eng", "en", "und", "mul")):
            return True
        if FOREIGN_TAG_RE.search(combined) and not ENGLISH_OR_DUAL_RE.search(combined):
            return True
    elif lang_norm:
        if re.search(
            r"(?i)\b(?:dub|dubbed|eng[\s._-]*dub|english[\s._-]*dub|lat|latino|castellano|doblado|dublado|lektor)\b",
            combined,
        ):
            if not re.search(r"(?i)\b(?:dual|multi)\b", combined):
                return True
        if lang_norm != "pl" and re.search(r"(?i)(?:^|[\s._(\[-])(?:pl|pol|polish)(?:$|[\s._)\]-])", combined):
            if not ENGLISH_OR_DUAL_RE.search(combined):
                return True
        if lang_norm != "es" and re.search(r"(?i)(?:^|[\s._(\[-])(?:esp|spa|spanish|lat)(?:$|[\s._)\]-])", combined):
            if not ENGLISH_OR_DUAL_RE.search(combined):
                return True

    return False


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


def probe_archive_upload_year_counts():
    """Brzi 1-sekundni upit koji otkriva koje godine uploada na Archive.org-u imaju najviše HD filmova."""
    q = (
        f'mediatype:(movies OR data) AND {ALLOWED_COLLECTION_FILTER} '
        f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
        f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO *] '
        f'AND {HD_SIGNAL_FILTER} '
        f'AND NOT access-restricted-item:true'
    )
    year_counts = {}
    try:
        r = _HTTP_SESSION.get(
            "https://archive.org/services/search/v1/scrape",
            params={"q": q, "fields": "publicdate", "count": 5000},
            timeout=(3, 6),
        )
        if r.status_code == 200:
            for item in (r.json().get("items") or []):
                pd_str = str(item.get("publicdate") or "")
                if len(pd_str) >= 7 and pd_str[:4].isdigit():
                    ym = pd_str[:7]
                    year_counts[ym] = year_counts.get(ym, 0) + 1
    except Exception:
        pass

    if not year_counts:
        for yr in range(2026, 2005, -1):
            sample_q = (
                f'mediatype:(movies OR data) AND {ALLOWED_COLLECTION_FILTER} '
                f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
                f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO *] '
                f'AND publicdate:[{yr}-01-01T00:00:00Z TO {yr}-12-31T23:59:59Z] '
                f'AND {HD_SIGNAL_FILTER} AND NOT access-restricted-item:true'
            )
            data = direct_json_get(
                "https://archive.org/advancedsearch.php",
                params={"q": sample_q, "rows": 0, "output": "json"},
                timeout=(2.5, 4),
            )
            cnt = int(((data or {}).get("response") or {}).get("numFound") or 0)
            est_per_month = max(1, cnt // 12) if cnt > 0 else 0
            for mo in range(1, 13):
                year_counts[f"{yr}-{mo:02d}"] = est_per_month
    return year_counts


def load_miner_checkpoint():
    for cid in (CHECKPOINT_ARCHIVE_ID, "checkpoint:hd_miner_monthly_v2", "checkpoint:hd_miner_monthly_v1"):
        try:
            r = _HTTP_SESSION.get(
                f"{SUPABASE_URL}/rest/v1/catalog_items",
                params={
                    "select": "description_hr",
                    "archive_id": f"eq.{cid}",
                    "limit": 1,
                },
                headers=_supabase_headers(),
                timeout=(5, 20),
            )
            if r.status_code == 200:
                rows = r.json() or []
                if rows and rows[0].get("description_hr"):
                    data = json.loads(rows[0]["description_hr"])
                    month_stats = dict(data.get("month_stats") or {})
                    for cm in (data.get("completed_months") or []):
                        if cm not in month_stats:
                            month_stats[cm] = {"completed": True, "next_page": 1, "total_found": 0, "added": 0}
                        else:
                            month_stats[cm]["completed"] = True
                    return {
                        "month_stats": month_stats,
                        "year_stats": dict(data.get("year_stats") or {}),
                        "uploader_stats": dict(data.get("uploader_stats") or {}),
                        "mined_uploaders": list(data.get("mined_uploaders") or []),
                        "queued_uploaders": list(data.get("queued_uploaders") or []),
                    }
        except Exception:
            pass
    return {
        "month_stats": {},
        "year_stats": {},
        "uploader_stats": {},
        "mined_uploaders": [],
        "queued_uploaders": [],
    }


def save_miner_checkpoint(state):
    try:
        completed_list = sorted([m for m, st in (state.get("month_stats") or {}).items() if st.get("completed")])
        payload = {
            "completed_months": completed_list,
            "month_stats": state.get("month_stats") or {},
            "year_stats": state.get("year_stats") or {},
            "uploader_stats": state.get("uploader_stats") or {},
            "mined_uploaders": (state.get("mined_uploaders") or [])[-600:],
            "queued_uploaders": (state.get("queued_uploaders") or [])[-250:],
        }
        supabase_upsert(
            "catalog_items",
            [{
                "archive_id": CHECKPOINT_ARCHIVE_ID,
                "tmdb_id": 0,
                "title": "HD Smart Priority Miner Checkpoint v3",
                "media_type": "movie",
                "genres": [],
                "release_year": 0,
                "rating": 0.0,
                "popularity_score": -9999.0,
                "description_hr": json.dumps(payload, ensure_ascii=False),
                "poster_url": "",
                "backdrop_url": "",
                "stream_url": "",
                "is_featured": False,
                "is_valid": False,
                "tmdb_runtime": 0,
                "archive_runtime": 0,
            }],
            "archive_id",
        )
    except Exception:
        pass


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
    if is_archive_outage_active():
        return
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
                if exact == 0 and votes < 25:
                    continue
                ydiff = abs(hy - parsed_y) if (parsed_y > 0 and hy > 0) else 1
                score = (exact, 1 if votes >= 15 else 0, -ydiff, votes, float(hit.get("popularity") or 0.0))
                if best_score is None or score > best_score:
                    best_score = score
                    best = hit
            if best is not None:
                return best
    return None


def extract_candidates_for_file(ident, doc, video_obj, arch_md, allow_item_fallback=True):
    """Izvlači IMDb ID, kandidate naslova i godinu za pojedinačnu datoteku (ili cijeli item)."""
    fn = unquote(str(video_obj.get("filename") or ""))
    imdb_match = IMDB_ID_RE.search(fn)
    if not imdb_match and allow_item_fallback:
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

    if allow_item_fallback:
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


def choose_streamable_video_file(videos):
    valid_sized = [v for v in videos if MIN_HD_FILE_SIZE_MB <= float(v.get("size_mb") or 0) <= MAX_HD_FILE_SIZE_MB]
    if not valid_sized:
        return None
    mp4_vids = [v for v in valid_sized if str(v.get("filename") or "").lower().endswith((".mp4", ".m4v"))]
    if mp4_vids:
        best_mp4 = pick_best_video_file(mp4_vids)
        if best_mp4:
            return best_mp4
    return pick_best_video_file(valid_sized)


def group_multi_movie_files(videos):
    valid_sized = [
        v for v in videos
        if MIN_HD_FILE_SIZE_MB <= float(v.get("size_mb") or 0) <= MAX_HD_FILE_SIZE_MB
        and not JUNK_NOISE_RE.search(v.get("filename") or "")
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
    for key, grp in list(groups.items())[:MAX_FILES_PER_MULTI_ITEM]:
        best = choose_streamable_video_file(grp)
        if best:
            selected.append((best, grp))
    return selected


def collect_pages_slice_for_query(
    q,
    start_page,
    max_pages_this_slice,
    existing_archive_ids,
    candidate_docs,
    deadline_ts,
    source_tag="",
    max_candidates=None,
):
    """Prikuplja isječak stranica (sortirano po downloads desc) i vraća (total_found, next_page, finished_all)."""
    total_found = 0
    finished_all = False
    cur_page = max(1, int(start_page or 1))
    end_page = cur_page + max_pages_this_slice - 1

    for page in range(cur_page, end_page + 1):
        if time.monotonic() > deadline_ts or (max_candidates and len(candidate_docs) >= max_candidates):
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
            break
        resp = data.get("response") or {}
        total_found = int(resp.get("numFound") or 0)
        if page == 1 and total_found == 0:
            break
        docs = resp.get("docs") or []
        cur_page = page + 1
        if not docs:
            finished_all = True
            break
        for doc in docs:
            if max_candidates and len(candidate_docs) >= max_candidates:
                break
            ident = (doc.get("identifier") or "").strip()
            if not ident or ident in candidate_docs:
                continue
            if ident.lower().startswith(("youtube-", "yt-")):
                continue
            if ident in existing_archive_ids:
                if not MULTI_PACKAGE_HINT_RE.search(f"{ident} {doc.get('title') or ''}"):
                    continue
            blob = f"{ident} {doc.get('title') or ''} {doc.get('subject') or ''}"
            if (
                DOCTOR_WHO_RE.search(blob)
                or EPISODE_MARKER_RE.search(blob)
                or JUNK_NOISE_RE.search(blob)
                or EXPLICIT_DUB_RE.search(blob)
            ):
                mark_rejected(ident, doc.get("title") or ident, 0, existing_archive_ids)
                continue
            if (
                BLOCKED_LGBT_RE.search(blob)
                or BLOCKED_NON_MOVIE_COMPILATION_RE.search(blob)
                or contains_hentai_or_adult(ident, blob)
                or contains_blocked_regional_or_arabic(ident, blob)
            ):
                mark_rejected(ident, doc.get("title") or ident, 0, existing_archive_ids)
                continue
            doc_copy = dict(doc)
            doc_copy["_source_tag"] = source_tag
            candidate_docs[ident] = doc_copy

        if (page * 100 >= total_found) or (page >= 100):
            finished_all = True
            break

    return total_found, cur_page, finished_all


def mine_hidden_hd_movies():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_MINE_DURATION_SECONDS
    monthly_deadline_ts = deadline_ts - UPLOADER_RESERVE_SECONDS
    print(
        "=== [SMART PRIORITY HD MINER v3] Preskakanje prema najbogatijim mjesecima (400MB+, downloads desc) ===",
        flush=True,
    )

    existing_archive_ids, seen_tmdb_ids, seen_title_years, all_movie_rows = fetch_existing_catalog_state("movie")
    c_arch_ids, c_tmdb_ids, c_title_years, _ = fetch_existing_catalog_state("concert")
    existing_archive_ids.update(c_arch_ids)
    seen_concert_tmdb_ids = set(c_tmdb_ids)
    seen_concert_title_years = set(c_title_years)

    existing_archive_ids.update({
        CHECKPOINT_ARCHIVE_ID,
        "checkpoint:hd_miner_monthly_v2",
        "checkpoint:hd_miner_monthly_v1",
        "checkpoint:hd_miner_state_v1",
        "checkpoint:hd_miner_state_v2",
        "checkpoint:hd_miner_state_v3",
        "checkpoint:tmdb_first_miner",
    })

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

    checkpoint = load_miner_checkpoint()
    month_stats = checkpoint["month_stats"]
    year_stats = checkpoint["year_stats"]
    uploader_stats = checkpoint["uploader_stats"]
    mined_uploaders = set(checkpoint["mined_uploaders"])
    queued_uploaders = list(checkpoint["queued_uploaders"])

    all_months = build_monthly_windows()
    density_map = probe_archive_upload_year_counts()

    def month_priority_key(w):
        m_lbl = w[0]
        st = month_stats.get(m_lbl) or {}
        known_found = int(st.get("total_found") or 0)
        est_density = int(density_map.get(m_lbl) or 0)
        pages_done = max(0, int(st.get("next_page") or 1) - 1)
        added_so_far = int(st.get("added") or 0)
        hit_bonus = added_so_far * 250
        score = max(known_found, est_density * 10) + hit_bonus - (pages_done * 80)
        return (score, m_lbl)

    pending_months = [w for w in all_months if not (month_stats.get(w[0]) or {}).get("completed")]
    pending_months.sort(key=month_priority_key, reverse=True)
    completed_cnt = len(all_months) - len(pending_months)

    total_active_versions = sum(len(v) for v in tmdb_versions.values())
    top_preview = ", ".join(w[0] for w in pending_months[:5])
    print(
        f"  Trenutno u katalogu: {len(seen_tmdb_ids)} filmova ({total_active_versions} verzija), "
        f"{len(seen_concert_tmdb_ids)} koncerata | Dovršeno mjeseci: {completed_cnt}/{len(all_months)} | "
        f"Prioritetni skok na mjesece: [{top_preview}...] | Uploadera u redu: {len(queued_uploaders)}.",
        flush=True,
    )

    candidate_docs = {}
    slice_updates = {}

    if pending_months:
        print(f"1/3 Pametno skakanje kroz najbogatije mjesece (do {MAX_PAGES_PER_MONTH_SLICE} str./mjesec, cilj ~{TARGET_CANDIDATES_PER_RUN} kandidata)...", flush=True)
        for m_label, d_from, d_to in pending_months:
            if len(candidate_docs) >= TARGET_CANDIDATES_PER_RUN or time.monotonic() > monthly_deadline_ts - 480:
                break
            st = dict(month_stats.get(m_label) or {})
            start_pg = int(st.get("next_page") or 1)
            half_pages = max(2, MAX_PAGES_PER_MONTH_SLICE // 2)
            # Sloj A: kurirane filmske kolekcije s HD signalima
            q_col = (
                f'mediatype:(movies OR data) AND {ALLOWED_COLLECTION_FILTER} '
                f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
                f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO *] '
                f'AND publicdate:[{d_from} TO {d_to}] '
                f'AND {HD_SIGNAL_FILTER} '
                f'AND NOT access-restricted-item:true '
                f'AND -subject:trailer AND -subject:news AND -subject:"video games" AND -subject:television'
            )
            # Sloj B: svi veliki video zapisi u mediatype:movies (uklj. community_movies, neindeksirane uploadove i čiste nazive bez 1080p oznake)
            q_open = (
                f'mediatype:movies '
                f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
                f'AND item_size:[650000000 TO *] '
                f'AND publicdate:[{d_from} TO {d_to}] '
                f'AND NOT access-restricted-item:true '
                f'AND -identifier:openpublica* AND -identifier:legistar* AND -identifier:granicus* AND -identifier:swagit* '
                f'AND -subject:trailer AND -subject:news AND -subject:"video games" AND -subject:television AND -subject:government'
            )
            before_cnt = len(candidate_docs)
            num_found_a, next_pg_a, fin_a = collect_pages_slice_for_query(
                q_col,
                start_page=start_pg,
                max_pages_this_slice=half_pages,
                existing_archive_ids=existing_archive_ids,
                candidate_docs=candidate_docs,
                deadline_ts=monthly_deadline_ts,
                source_tag=f"month:{m_label}",
                max_candidates=TARGET_CANDIDATES_PER_RUN,
            )
            open_start_pg = int(st.get("open_next_page") or 1)
            num_found_b, next_pg_b, fin_b = collect_pages_slice_for_query(
                q_open,
                start_page=open_start_pg,
                max_pages_this_slice=half_pages,
                existing_archive_ids=existing_archive_ids,
                candidate_docs=candidate_docs,
                deadline_ts=monthly_deadline_ts,
                source_tag=f"month:{m_label}",
                max_candidates=TARGET_CANDIDATES_PER_RUN,
            )
            num_found = max(num_found_a, num_found_b)
            next_pg = next_pg_a
            finished_all = bool(fin_a and fin_b)
            st["open_next_page"] = next_pg_b
            st["total_found"] = max(int(st.get("total_found") or 0), num_found)
            st["next_page"] = next_pg
            st["completed"] = bool(finished_all)
            st["last_run"] = time.strftime("%Y-%m-%d")
            slice_updates[m_label] = st
            print(
                f"  · Mjesec {m_label} (str. {start_pg}->{next_pg - 1}): ukupno {num_found} HD stavki -> "
                f"+{len(candidate_docs) - before_cnt} novih kandidata (ukupno u redu: {len(candidate_docs)}){' [DOVRŠEN]' if finished_all else ''}.",
                flush=True,
            )
    else:
        all_film_years = list(range(2026, 1949, -1))
        pending_years = [y for y in all_film_years if not (year_stats.get(str(y)) or {}).get("completed")]
        if not pending_years:
            print("  Svi mjeseci i sve godine filmova su završeni — resetiranje evidencije!", flush=True)
            month_stats.clear()
            year_stats.clear()
            pending_years = all_film_years
        print("1/3 Dodatno skeniranje po godini produkcije filma (1950–2026)...", flush=True)
        for fy in pending_years:
            if len(candidate_docs) >= TARGET_CANDIDATES_PER_RUN or time.monotonic() > monthly_deadline_ts - 480:
                break
            yst = dict(year_stats.get(str(fy)) or {})
            start_pg = int(yst.get("next_page") or 1)
            q = (
                f'mediatype:(movies OR data) AND {ALLOWED_COLLECTION_FILTER} '
                f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
                f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO *] '
                f'AND year:{fy} '
                f'AND {HD_SIGNAL_FILTER} '
                f'AND NOT access-restricted-item:true '
                f'AND -subject:trailer AND -subject:news AND -subject:"video games" AND -subject:television'
            )
            before_cnt = len(candidate_docs)
            num_found, next_pg, finished_all = collect_pages_slice_for_query(
                q,
                start_page=start_pg,
                max_pages_this_slice=MAX_PAGES_PER_MONTH_SLICE,
                existing_archive_ids=existing_archive_ids,
                candidate_docs=candidate_docs,
                deadline_ts=monthly_deadline_ts,
                source_tag=f"year:{fy}",
                max_candidates=TARGET_CANDIDATES_PER_RUN,
            )
            yst["total_found"] = max(int(yst.get("total_found") or 0), num_found)
            yst["next_page"] = next_pg
            yst["completed"] = bool(finished_all)
            year_stats[str(fy)] = yst
            print(
                f"  · Godina filma {fy} (str. {start_pg}->{next_pg - 1}): ukupno {num_found} stavki -> "
                f"+{len(candidate_docs) - before_cnt} novih kandidata.",
                flush=True,
            )

    flush_rejected(force=True)
    cand_list = sorted(
        candidate_docs.values(),
        key=lambda d: float(d.get("downloads") or 0),
        reverse=True,
    )

    print(f"2/3 Dubinska inspekcija {len(cand_list)} prikupljenih kandidata (uklj. Multi-Movie pakete)...", flush=True)

    added_count = [0]
    upgraded_count = [0]
    added_concerts = [0]
    discovered_gold_uploaders = []

    def record_source_hit(doc):
        src = str(doc.get("_source_tag") or "")
        if src.startswith("month:"):
            m_k = src.split(":", 1)[1]
            if m_k in slice_updates:
                slice_updates[m_k]["added"] = int(slice_updates[m_k].get("added") or 0) + 1
        elif src.startswith("year:"):
            y_k = src.split(":", 1)[1]
            if y_k in year_stats:
                year_stats[y_k]["added"] = int(year_stats[y_k].get("added") or 0) + 1

    def process_single_video_file(ident, doc, arch_md, raw_title, best, sibling_videos, is_multi_package, active_deadline):
        if time.monotonic() > active_deadline:
            return False

        if not best or float(best.get("size_mb") or 0) > MAX_HD_FILE_SIZE_MB:
            return False
        if best["stream_url"] in existing_stream_urls:
            return False
        if JUNK_NOISE_RE.search(best["filename"]):
            return False
        if (
            DOCTOR_WHO_RE.search(f"{ident} {best['filename']} {raw_title}")
            or BLOCKED_LGBT_RE.search(f"{ident} {best['filename']} {raw_title}")
            or BLOCKED_NON_MOVIE_COMPILATION_RE.search(f"{ident} {best['filename']} {raw_title}")
        ):
            return False

        imdb_id, title_candidates, parsed_y = extract_candidates_for_file(
            ident, doc, best, arch_md, allow_item_fallback=(not is_multi_package)
        )
        used_container_probe = False
        if not imdb_id and not title_candidates:
            c_title, c_year = probe_video_container_title(best.get("stream_url") or "", _HTTP_SESSION)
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
        match_via = f"IMDb:{imdb_id}" if chosen_hit else ("CONTAINER-HDR/TMDB" if used_container_probe else ("MULTI-PKG/TMDB" if is_multi_package else "FILENAME/TMDB"))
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
            if len(existing_vers) >= MAX_VERSIONS_PER_MOVIE:
                weakest_q = existing_vers[-1]["quality_score"]
                if q_score <= weakest_q:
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
        if (
            DOCTOR_WHO_RE.search(full_check_blob)
            or BLOCKED_LGBT_RE.search(full_check_blob)
            or BLOCKED_NON_MOVIE_COMPILATION_RE.search(full_check_blob)
            or PRO_WRESTLING_AND_PPV_RE.search(full_check_blob)
        ):
            return False

        concert_mtype, concert_genres = classify_concert_route(details, arch_md, ident, best["filename"], str(raw_title))
        target_media_type = concert_mtype or "movie"

        # Ako je stavka potvrđeni pravi TMDB dugometražni film >= 500 MB (ne kečer/LGBT/Doctor Who),
        # zabilježi filmskog uploadera u bazu i kad konkretan primjerak bude odbijen zbog 1970. ili off-mainstream filtra.
        if target_media_type == "movie" and float(best.get("size_mb") or 0) >= 500:
            upl_cand = doc.get("uploader") or arch_md.get("uploader") or ""
            if isinstance(upl_cand, list):
                upl_cand = upl_cand[0]
            upl_cand = str(upl_cand).strip().lower()
            if upl_cand and "@" in upl_cand:
                with mem_lock:
                    ust = uploader_stats.setdefault(upl_cand, {"hits": 0, "inspected": 0})
                    ust["film_hits"] = int(ust.get("film_hits") or 0) + 1
                    if ust["film_hits"] >= 2 or int(ust.get("hits") or 0) >= 1:
                        if upl_cand not in discovered_gold_uploaders:
                            discovered_gold_uploaders.append(upl_cand)
                        if upl_cand not in mined_uploaders and upl_cand not in queued_uploaders:
                            queued_uploaders.append(upl_cand)

        if target_media_type == "movie" and not is_allowed_mainstream_production(details):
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
        size_mb_val = float(best.get("size_mb") or 0)
        if tmdb_rt >= 65 and arch_rt > 0:
            if not (int(tmdb_rt * 0.72) <= arch_rt <= int(tmdb_rt * 1.30)):
                return False
        elif tmdb_rt >= 75 and arch_rt == 0:
            h_px = int(best.get("height") or 0)
            if h_px >= 1000:
                min_required_mb = 1200.0
            elif h_px >= 700:
                min_required_mb = 750.0
            else:
                min_required_mb = 450.0
            if size_mb_val < min_required_mb:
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
                best["stream_url"],
                "" if is_multi_package else str(raw_title),
                details.get("original_language", ""),
                tmdb_details=details,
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

            record_source_hit(doc)
            upl = doc.get("uploader") or arch_md.get("uploader") or ""
            if isinstance(upl, list):
                upl = upl[0]
            upl = str(upl).strip().lower()
            if upl and "@" in upl:
                ust = uploader_stats.setdefault(upl, {"hits": 0, "inspected": 0})
                ust["hits"] = int(ust.get("hits") or 0) + 1
                if float(best.get("size_mb") or 0) >= 500:
                    if upl not in discovered_gold_uploaders:
                        discovered_gold_uploaders.append(upl)
                    if upl not in mined_uploaders and upl not in queued_uploaders:
                        queued_uploaders.append(upl)

        if replaced_arch_id:
            supabase_deactivate_archive_id(replaced_arch_id)

        if target_media_type == "concert":
            genres = concert_genres
        else:
            genres = determine_primary_genres(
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
                upgraded_count[0] += 1
            elif target_media_type == "concert":
                added_concerts[0] += 1
            else:
                added_count[0] += 1
        tag = "ZAMJENA" if replaced_arch_id else ("KONCERT" if target_media_type == "concert" else "HD")
        print(
            f"  + [{tag} {int(best['size_mb'])}MB | {res_lbl} | Q:{q_score} | {match_via}] "
            f"{details['hr_title']} ({rel_year}) [{os.path.basename(best['filename'])}] -> {', '.join(genres)}",
            flush=True,
        )
        return True

    def inspect_hd_candidate(doc, active_deadline):
        if time.monotonic() > active_deadline:
            return
        ident = doc.get("identifier") or ""
        raw_title = doc.get("title") or ident
        if isinstance(raw_title, list):
            raw_title = raw_title[0]

        upl_raw = doc.get("uploader") or ""
        if isinstance(upl_raw, list):
            upl_raw = upl_raw[0]
        upl_norm = str(upl_raw).strip().lower()
        if upl_norm and "@" in upl_norm:
            with mem_lock:
                ust = uploader_stats.setdefault(upl_norm, {"hits": 0, "inspected": 0})
                ust["inspected"] = int(ust.get("inspected") or 0) + 1

        videos, arch_md = get_archive_item_details(ident, min_size_mb=MIN_HD_FILE_SIZE_MB, allow_mkv=True)
        if not videos:
            pub_str = str(arch_md.get("publicdate") or arch_md.get("addeddate") or "")
            is_fresh_upload = pub_str.startswith(time.strftime("%Y-%m-"))
            if not is_fresh_upload and ident not in existing_archive_ids:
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
                if time.monotonic() > active_deadline:
                    break
                process_single_video_file(
                    ident=ident,
                    doc=doc,
                    arch_md=arch_md,
                    raw_title=raw_title,
                    best=best_vid,
                    sibling_videos=sibling_grp,
                    is_multi_package=True,
                    active_deadline=active_deadline,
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

        ok_saved = process_single_video_file(
            ident=ident,
            doc=doc,
            arch_md=arch_md,
            raw_title=raw_title,
            best=best,
            sibling_videos=videos,
            is_multi_package=False,
            active_deadline=active_deadline,
        )
        if not ok_saved:
            mark_rejected(ident, raw_title, 0, existing_archive_ids)

    def run_candidate_pool(items_to_inspect, active_deadline):
        pool = ThreadPoolExecutor(max_workers=16)
        try:
            for start_i in range(0, len(items_to_inspect), 32):
                if time.monotonic() > active_deadline:
                    break
                chunk = items_to_inspect[start_i:start_i + 32]
                futs = [pool.submit(inspect_hd_candidate, d, active_deadline) for d in chunk]
                try:
                    for fut in as_completed(futs, timeout=min(45, max(2.0, active_deadline - time.monotonic()))):
                        try:
                            fut.result(timeout=1)
                        except Exception:
                            pass
                except Exception:
                    for f in futs:
                        f.cancel()
                flush_rejected(force=True)
                if (start_i // 32 + 1) % 4 == 0:
                    print(
                        f"  ... Obrađeno {min(start_i + 32, len(items_to_inspect))}/{len(items_to_inspect)} kandidata "
                        f"(novi: {added_count[0]}, nadograđeni: {upgraded_count[0]}, koncerti: {added_concerts[0]})...",
                        flush=True,
                    )
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    run_candidate_pool(cand_list, monthly_deadline_ts)

    for m_k, st_val in slice_updates.items():
        month_stats[m_k] = st_val

    save_miner_checkpoint({
        "month_stats": month_stats,
        "year_stats": year_stats,
        "uploader_stats": uploader_stats,
        "mined_uploaders": sorted(mined_uploaders),
        "queued_uploaders": queued_uploaders,
    })

    all_found_uploaders = list(dict.fromkeys(discovered_gold_uploaders + queued_uploaders))
    saved_upl_cnt = sync_discovered_uploaders_to_supabase(all_found_uploaders)
    if saved_upl_cnt > 0:
        print(f"  ✓ Spremljeno/sinkronizirano {saved_upl_cnt} uploadera u Supabase tablicu 'trusted_uploaders'.", flush=True)

    def uploader_priority_key(u):
        ust = uploader_stats.get(u) or {}
        hits = int(ust.get("hits") or 0)
        insp = int(ust.get("inspected") or 0)
        if insp >= 25 and hits == 0:
            return (-100, -insp)
        rate = (hits / max(1, insp)) if insp > 0 else 0.25
        return (hits * 10 + rate * 20, -insp)

    candidate_upls = [
        u for u in dict.fromkeys(discovered_gold_uploaders + queued_uploaders)
        if u and u not in mined_uploaders
    ]
    candidate_upls.sort(key=uploader_priority_key, reverse=True)
    target_upls = candidate_upls[:12]

    if target_upls and time.monotonic() < deadline_ts - 90:
        print(f"3/3 Prioritetno praćenje profila {len(target_upls)} uploadera: {', '.join(target_upls)}...", flush=True)
        per_uploader_lists = []
        for upl in target_upls:
            if time.monotonic() > deadline_ts - 180:
                break
            mined_uploaders.add(upl)
            if upl in queued_uploaders:
                queued_uploaders.remove(upl)
            uq = (
                f'mediatype:(movies OR data) AND uploader:"{upl}" '
                f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
                f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO *] '
                f'AND NOT access-restricted-item:true'
            )
            single_upl_docs = {}
            collect_pages_slice_for_query(
                uq,
                start_page=1,
                max_pages_this_slice=3,
                existing_archive_ids=existing_archive_ids,
                candidate_docs=single_upl_docs,
                deadline_ts=deadline_ts - 150,
                source_tag=f"uploader:{upl}",
                max_candidates=150,
            )
            sorted_single = sorted(
                single_upl_docs.values(),
                key=lambda d: float(d.get("downloads") or 0),
                reverse=True,
            )[:80]
            per_uploader_lists.append(sorted_single)
            print(f"  · Uploader '{upl}': +{len(single_upl_docs)} novih stavki na profilu (uzorak: {len(sorted_single)}).", flush=True)

        upl_list = []
        seen_upl_idents = set()
        max_len = max((len(lst) for lst in per_uploader_lists), default=0)
        for idx in range(max_len):
            for lst in per_uploader_lists:
                if idx < len(lst):
                    d_item = lst[idx]
                    d_id = d_item.get("identifier") or ""
                    if d_id and d_id not in seen_upl_idents:
                        seen_upl_idents.add(d_id)
                        upl_list.append(d_item)
                if len(upl_list) >= 600:
                    break
            if len(upl_list) >= 600:
                break

        if upl_list:
            print(f"  Dubinska inspekcija {len(upl_list)} stavki s profila uploadera...", flush=True)
            run_candidate_pool(upl_list, deadline_ts - 30)

    flush_rejected(force=True)

    save_miner_checkpoint({
        "month_stats": month_stats,
        "year_stats": year_stats,
        "uploader_stats": uploader_stats,
        "mined_uploaders": sorted(mined_uploaders),
        "queued_uploaders": queued_uploaders,
    })

    new_completed_cnt = sum(1 for st in month_stats.values() if st.get("completed"))
    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [SMART PRIORITY HD MINER v3] Završeno za {elapsed:.1f} min! "
        f"Dodano {added_count[0]} filmova, nadograđeno {upgraded_count[0]} verzija, dodano {added_concerts[0]} koncerata | "
        f"Ukupno u bazi: {len(seen_tmdb_ids)} filmova, {len(seen_concert_tmdb_ids)} koncerata | "
        f"Mjeseci (2006–2026): {new_completed_cnt}/{len(all_months)} | Obrađeno uploadera: {len(mined_uploaders)}. ===",
        flush=True,
    )


if __name__ == "__main__":
    mine_hidden_hd_movies()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
