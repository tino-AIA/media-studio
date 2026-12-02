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

MAX_MINE_DURATION_SECONDS = 25 * 60
MIN_MOVIE_YEAR = 1970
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
MAX_PAGES_PER_UPLOADER = 12
CHECKPOINT_ARCHIVE_ID = "checkpoint:trusted_uploaders_v2"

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
    r"(?i)^(?:img|vid|mov|dsc|dcim|title|dvd[\s._-]*video|video|screen[\s._-]*recording|"
    r"snapsave|rumble|original|m4v\d+|nveexport|[a-z]\d+[\s._-]*t\d+|\d+[\s._-]*\d+|"
    r"[0-9a-f]{12,}|[a-z0-9]{10,}|movie|film|output|final|encode)$"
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


def is_allowed_east_asian_movie(details, target_media_type):
    if target_media_type != "movie":
        return True
    orig_lang = (details.get("original_language") or "").lower()
    if orig_lang in RESTRICTED_REGIONAL_LANGS:
        vote_avg = float(details.get("vote_average") or 0.0)
        tmdb_pop = float(details.get("popularity") or 0.0)
        if vote_avg < MIN_RESTRICTED_LANG_TMDB_RATING or tmdb_pop < MIN_RESTRICTED_LANG_TMDB_POPULARITY:
            return False
    return True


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

def has_non_original_dub_audio(arch_md, ident, filename, raw_title, orig_lang):
    if is_foreign_dub_without_english(arch_md, ident, filename, orig_lang):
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


def fetch_trusted_uploaders():
    """Učitava aktivne uploadere iz Supabase tablice trusted_uploaders."""
    emails = []
    try:
        r = _HTTP_SESSION.get(
            f"{SUPABASE_URL}/rest/v1/trusted_uploaders",
            params={
                "select": "email,is_active",
                "is_active": "eq.true",
                "limit": 1000,
            },
            headers=_supabase_headers(),
            timeout=(5, 20),
        )
        if r.status_code == 200:
            for row in (r.json() or []):
                em = str(row.get("email") or "").strip().lower()
                if em and "@" in em and em not in emails:
                    emails.append(em)
    except Exception:
        pass
    return emails


def load_trusted_checkpoint():
    try:
        r = _HTTP_SESSION.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            params={
                "select": "description_hr",
                "archive_id": f"eq.{CHECKPOINT_ARCHIVE_ID}",
                "limit": 1,
            },
            headers=_supabase_headers(),
            timeout=(5, 20),
        )
        if r.status_code == 200:
            rows = r.json() or []
            if rows and rows[0].get("description_hr"):
                return json.loads(rows[0]["description_hr"])
    except Exception:
        pass
    return {"uploaders": {}}


def save_trusted_checkpoint(state):
    try:
        supabase_upsert(
            "catalog_items",
            [{
                "archive_id": CHECKPOINT_ARCHIVE_ID,
                "tmdb_id": 0,
                "title": "Trusted Uploaders Miner Checkpoint v2",
                "media_type": "movie",
                "genres": [],
                "release_year": 0,
                "rating": 0.0,
                "popularity_score": -9999.0,
                "description_hr": json.dumps(state, ensure_ascii=False),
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



CONTAINER_JUNK_TITLE_RE = re.compile(
    r"(?i)^(?:video|movie|film|output|final|encode|title|track\s*\d+|"
    r"handbrake.*|ffmpeg.*|lavf\d+.*|mkvmerge.*|gpac.*|iso\s*media.*|mp4.*|matroska.*|"
    r"untitled.*|unknown.*|default.*|eng|english|und|n/a|none|test|sample|temp|tmp|clip\d*|vid_?\d*|img_?\d*|mov_?\d*)$"
)


def probe_video_container_title(stream_url):
    """Čita prvih 96 KB i zadnjih 96 KB MP4/MKV zaglavlja preko HTTP Range upita i izvlači ugrađeni naslov iz kontejnera."""
    if not stream_url or not str(stream_url).startswith("http"):
        return "", 0
    low_url = str(stream_url).lower()
    if not any(ext in low_url for ext in (".mp4", ".m4v", ".mkv", ".mov")):
        return "", 0

    chunks = []
    for rng in ("bytes=0-98303", "bytes=-98304"):
        try:
            r = _HTTP_SESSION.get(
                stream_url,
                headers={
                    "Range": rng,
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                },
                allow_redirects=True,
                timeout=(2.5, 4),
            )
            if r.status_code in (200, 206):
                ctype = (r.headers.get("Content-Type") or "").lower()
                if "text/html" not in ctype and r.content:
                    chunks.append(r.content)
                    if r.status_code == 200:
                        break
        except Exception:
            pass

    if not chunks:
        return "", 0

    raw_bytes = b"\n".join(chunks)
    raw_candidates = []

    # 1. MP4/M4V/MOV moov/udta/meta ©nam atom: \xa9nam + size/data header
    for m in re.finditer(b"\xa9nam", raw_bytes):
        pos = m.end()
        window = raw_bytes[pos:pos + 220]
        dm = re.search(b"data\x00\x00\x00\x01\x00\x00\x00\x00([^\x00-\x1f]{3,140})", window)
        if dm:
            try:
                raw_candidates.append(dm.group(1).decode("utf-8", errors="ignore").strip())
            except Exception:
                pass

    # 2. MKV / Matroska Info Segment Title element: 0x7BA9 + VINT size + UTF-8 string
    for m in re.finditer(b"\x7b\xa9", raw_bytes):
        pos = m.end()
        if pos < len(raw_bytes):
            vint = raw_bytes[pos]
            if 0x83 <= vint <= 0xFE:
                slen = vint & 0x7F
                val_bytes = raw_bytes[pos + 1:pos + 1 + slen]
                if len(val_bytes) == slen and all(32 <= b < 127 or b >= 0xC2 for b in val_bytes):
                    try:
                        raw_candidates.append(val_bytes.decode("utf-8", errors="ignore").strip())
                    except Exception:
                        pass

    for cand in raw_candidates:
        cand_clean = re.sub(r"[\x00-\x1f]+", " ", cand).strip()
        if not cand_clean or len(cand_clean) < 3 or len(cand_clean) > 120:
            continue
        if CONTAINER_JUNK_TITLE_RE.match(cand_clean):
            continue
        cleaned, yr = clean_filename_to_title(cand_clean, fallback_to_stem=False)
        if cleaned and len(cleaned) >= 3 and not GENERIC_STEM_RE.match(cleaned) and not CONTAINER_JUNK_TITLE_RE.match(cleaned):
            return cleaned, yr

    return "", 0


def extract_candidates_for_file(ident, doc, video_obj, arch_md, allow_item_fallback=True):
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


def fetch_uploader_items(uploader_email, start_page, max_pages, existing_archive_ids, deadline_ts):
    q = (
        f'mediatype:(movies OR data OR texts OR software OR opensource OR web) AND uploader:"{uploader_email}" '
        f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
        f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO *] '
        f'AND NOT access-restricted-item:true'
    )
    total_found = 0
    finished_all = False
    cur_page = max(1, int(start_page or 1))
    end_page = cur_page + max_pages - 1
    new_docs = []

    for page in range(cur_page, end_page + 1):
        if time.monotonic() > deadline_ts:
            break
        data = direct_json_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": q,
                "fl[]": ["identifier", "title", "mediatype", "year", "downloads", "description", "subject", "uploader"],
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
            finished_all = True
            break
        docs = resp.get("docs") or []
        cur_page = page + 1
        if not docs:
            finished_all = True
            break
        for doc in docs:
            ident = (doc.get("identifier") or "").strip()
            if not ident:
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
            new_docs.append(doc)

        if (page * 100 >= total_found) or (page >= 100):
            finished_all = True
            break

    return total_found, cur_page, finished_all, new_docs


def mine_trusted_uploaders():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_MINE_DURATION_SECONDS
    print("=== [TRUSTED UPLOADERS MINER] Ciljano skeniranje provjerenih profila iz Supabasea ===", flush=True)

    existing_archive_ids, seen_tmdb_ids, seen_title_years, all_movie_rows = fetch_existing_catalog_state("movie")
    c_arch_ids, c_tmdb_ids, c_title_years, _ = fetch_existing_catalog_state("concert")
    existing_archive_ids.update(c_arch_ids)
    seen_concert_tmdb_ids = set(c_tmdb_ids)
    seen_concert_title_years = set(c_title_years)

    existing_archive_ids.update({
        CHECKPOINT_ARCHIVE_ID,
        "checkpoint:trusted_uploaders_v1",
        "checkpoint:hd_miner_smart_v3",
        "checkpoint:hd_miner_monthly_v2",
        "checkpoint:hd_miner_monthly_v1",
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

    trusted_emails = fetch_trusted_uploaders()
    checkpoint = load_trusted_checkpoint()
    upl_state = checkpoint.setdefault("uploaders", {})

    never_scanned = sum(1 for em in trusted_emails if not upl_state.get(em))
    print(
        f"  Učitano {len(trusted_emails)} trusted uploadera (nikad skeniranih: {never_scanned}) | "
        f"Katalog: {len(seen_tmdb_ids)} filmova, {len(seen_concert_tmdb_ids)} koncerata.",
        flush=True,
    )

    def sort_key(em):
        st = upl_state.get(em) or {}
        if not st:
            return (3, 0, 0)
        if not st.get("completed"):
            return (2, int(st.get("hits") or 0), -int(st.get("next_page") or 1))
        hits = int(st.get("hits") or 0)
        runs = int(st.get("runs") or 0)
        if hits == 0 and runs >= 2:
            return (0, -runs, 0)
        return (1, hits, -runs)

    ordered_uploaders = sorted(trusted_emails, key=sort_key, reverse=True)

    added_count = [0]
    upgraded_count = [0]
    added_concerts = [0]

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

        item_mtype = str(doc.get("mediatype") or arch_md.get("mediatype") or "movies").strip().lower()
        is_disguised_mtype = item_mtype not in ("movies", "")
        imdb_id, title_candidates, parsed_y = extract_candidates_for_file(
            ident, doc, best, arch_md, allow_item_fallback=(not is_multi_package and not is_disguised_mtype)
        )
        used_container_probe = False
        if not imdb_id and not title_candidates:
            c_title, c_year = probe_video_container_title(best.get("stream_url") or "")
            if c_title:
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
                {} if (is_multi_package or is_disguised_mtype) else arch_md,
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
            f"    + [{tag} {int(best['size_mb'])}MB | {res_lbl} | Q:{q_score} | {match_via}] "
            f"{details['hr_title']} ({rel_year}) [{os.path.basename(best['filename'])}]",
            flush=True,
        )
        return True

    def inspect_candidate(doc, active_deadline):
        if time.monotonic() > active_deadline:
            return False
        ident = doc.get("identifier") or ""
        raw_title = doc.get("title") or ident
        if isinstance(raw_title, list):
            raw_title = raw_title[0]

        videos, arch_md = get_archive_item_details(ident, min_size_mb=MIN_HD_FILE_SIZE_MB, allow_mkv=True)
        if not videos:
            if ident not in existing_archive_ids:
                mark_rejected(ident, raw_title, 0, existing_archive_ids)
            return False

        ep_hits = sum(1 for v in videos if EPISODE_MARKER_RE.search(v.get("filename") or ""))
        if ep_hits >= 2:
            if ident not in existing_archive_ids:
                mark_rejected(ident, raw_title, 0, existing_archive_ids)
            return False

        grouped_movies = group_multi_movie_files(videos)
        if not grouped_movies:
            if ident not in existing_archive_ids:
                mark_rejected(ident, raw_title, 0, existing_archive_ids)
            return False

        if len(grouped_movies) >= 2:
            any_saved = False
            for best_vid, sibling_grp in grouped_movies:
                if time.monotonic() > active_deadline:
                    break
                if process_single_video_file(
                    ident=ident,
                    doc=doc,
                    arch_md=arch_md,
                    raw_title=raw_title,
                    best=best_vid,
                    sibling_videos=sibling_grp,
                    is_multi_package=True,
                    active_deadline=active_deadline,
                ):
                    any_saved = True
            if ident not in existing_archive_ids:
                mark_rejected(ident, f"[MULTI-PKG {len(grouped_movies)}] {raw_title}", 0, existing_archive_ids)
            return any_saved

        if ident in existing_archive_ids:
            return False

        part1_videos = [v for v in videos if PART1_MARKER_RE.search(v.get("filename") or "")]
        if part1_videos:
            best = choose_streamable_video_file(part1_videos)
        else:
            non_part2 = [v for v in videos if not PART2_ONLY_RE.search(v.get("filename") or "")]
            if not non_part2:
                mark_rejected(ident, raw_title, 0, existing_archive_ids)
                return False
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
        return ok_saved

    pool = ThreadPoolExecutor(max_workers=16)
    try:
        for idx, upl in enumerate(ordered_uploaders, start=1):
            if time.monotonic() > deadline_ts - 45:
                break
            st = dict(upl_state.get(upl) or {})
            if st.get("completed") and int(st.get("hits") or 0) == 0 and int(st.get("runs") or 0) >= 3:
                if int(st.get("runs") or 0) % 4 != 0:
                    st["runs"] = int(st.get("runs") or 0) + 1
                    upl_state[upl] = st
                    continue
            start_pg = 1 if st.get("completed") else int(st.get("next_page") or 1)
            total_found, next_pg, finished_all, docs = fetch_uploader_items(
                upl,
                start_page=start_pg,
                max_pages=MAX_PAGES_PER_UPLOADER,
                existing_archive_ids=existing_archive_ids,
                deadline_ts=deadline_ts - 45,
            )
            print(
                f"[{idx}/{len(ordered_uploaders)}] Uploader '{upl}': ukupno {total_found} na profilu, novih nepregledanih: {len(docs)}",
                flush=True,
            )

            upl_hits = 0
            if docs:
                for start_i in range(0, len(docs), 32):
                    if time.monotonic() > deadline_ts - 35:
                        break
                    chunk = docs[start_i:start_i + 32]
                    futs = [pool.submit(inspect_candidate, d, deadline_ts - 30) for d in chunk]
                    try:
                        for fut in as_completed(futs, timeout=min(45, max(2.0, deadline_ts - 30 - time.monotonic()))):
                            try:
                                if fut.result(timeout=1):
                                    upl_hits += 1
                            except Exception:
                                pass
                    except Exception:
                        for f in futs:
                            f.cancel()
                    flush_rejected(force=True)

            st["total_found"] = max(int(st.get("total_found") or 0), total_found)
            st["next_page"] = 1 if finished_all else next_pg
            st["completed"] = bool(finished_all)
            st["hits"] = int(st.get("hits") or 0) + upl_hits
            st["runs"] = int(st.get("runs") or 0) + 1
            st["last_run"] = time.strftime("%Y-%m-%d")
            upl_state[upl] = st

            if idx % 10 == 0:
                save_trusted_checkpoint(checkpoint)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    flush_rejected(force=True)
    save_trusted_checkpoint(checkpoint)

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [TRUSTED UPLOADERS MINER] Završeno za {elapsed:.1f} min! "
        f"Dodano {added_count[0]} filmova, nadograđeno {upgraded_count[0]} verzija, dodano {added_concerts[0]} koncerata | "
        f"Ukupno u bazi: {len(seen_tmdb_ids)} filmova, {len(seen_concert_tmdb_ids)} koncerata. ===",
        flush=True,
    )


if __name__ == "__main__":
    mine_trusted_uploaders()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
