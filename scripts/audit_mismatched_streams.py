import difflib
import json
import os
import random
import re
import signal
import socket
import struct
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import unquote

import requests
import requests.api


def _immediate_cancel_exit(signum, _frame):
    try:
        sys.stdout.write(f"\n[PREKID] Primljen signal {signum} — trenutno zaustavljam skriptu.\n")
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(128 + signum)


for _sig_name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT"):
    if hasattr(signal, _sig_name):
        signal.signal(getattr(signal, _sig_name), _immediate_cancel_exit)

socket.setdefaulttimeout(25)

_ORIG_SESSION_REQUEST = requests.Session.request
_ORIG_API_REQUEST = requests.api.request


class _ArchiveRateController:
    """Globalni limiter i zaštita od zagušenja / blokade na Archive.org-u."""
    def __init__(self, min_interval=0.075):
        self._lock = threading.Lock()
        self._min_interval = min_interval
        self._next_allowed = 0.0
        self._cooldown_until = 0.0
        self.throttle_events = 0

    def wait_slot(self, url):
        if "archive.org" not in str(url):
            return
        while True:
            with self._lock:
                now = time.monotonic()
                wait_until = max(self._next_allowed, self._cooldown_until)
                if now >= wait_until:
                    self._next_allowed = now + self._min_interval
                    return
                sleep_s = wait_until - now
            if sleep_s > 0:
                time.sleep(min(sleep_s, 1.5))

    def report_congestion(self, url, reason=""):
        if "archive.org" not in str(url):
            return
        with self._lock:
            self.throttle_events += 1
            now = time.monotonic()
            self._min_interval = min(0.30, self._min_interval + 0.015)
            self._cooldown_until = max(self._cooldown_until, now + random.uniform(3.5, 6.5))


_RATE_CTRL = _ArchiveRateController(min_interval=0.075)


def _smart_http_request(orig_fn, self_or_method, method_or_url, *args, **kwargs):
    is_session = orig_fn is _ORIG_SESSION_REQUEST
    url = str(method_or_url if is_session else args[0] if args else kwargs.get("url", ""))

    if "supabase.co" in url:
        kwargs["timeout"] = (5, 25)
        return orig_fn(self_or_method, method_or_url, *args, **kwargs)

    if kwargs.get("timeout") is None:
        kwargs["timeout"] = (6.0, 15.0)

    is_ia = "archive.org" in url
    max_attempts = 3 if is_ia else 2

    for attempt in range(max_attempts):
        if is_ia:
            _RATE_CTRL.wait_slot(url)
        try:
            resp = orig_fn(self_or_method, method_or_url, *args, **kwargs)
            if is_ia and resp.status_code in (429, 500, 502, 503, 504):
                _RATE_CTRL.report_congestion(url, f"HTTP {resp.status_code}")
                if attempt + 1 < max_attempts:
                    time.sleep(1.4 * (attempt + 1) + random.uniform(0.2, 0.7))
                    continue
            return resp
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            if is_ia:
                _RATE_CTRL.report_congestion(url, type(exc).__name__)
            if attempt + 1 < max_attempts:
                time.sleep(1.2 * (attempt + 1) + random.uniform(0.2, 0.6))
                continue
            raise


def _enforced_timeout_request(self, method, url, *args, **kwargs):
    return _smart_http_request(_ORIG_SESSION_REQUEST, self, method, url, *args, **kwargs)


def _enforced_api_request(method, url, **kwargs):
    return _smart_http_request(_ORIG_API_REQUEST, method, url, **kwargs)


requests.Session.request = _enforced_timeout_request
requests.api.request = _enforced_api_request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sync_common as sc
from sync_authors import AUTHORS as _CURATED_AUTHORS
from sync_concerts import (
    CONCERT_CLASSICAL_JAZZ_ARTISTS,
    CONCERT_POP_ARTISTS,
    CONCERT_ROCK_METAL_ARTISTS,
    classify_concert_genre,
    is_junk_concert,
)
from sync_movies import queue_series_candidate_for_tv_sync
from sync_common import (
    CONTAINER_JUNK_TITLE_RE,
    CURATED_CANON_ARCHIVE_SLUGS,
    ENGLISH_OR_ORIG_TRACK_NAME_RE,
    EX_YU_ISO_639_2,
    EX_YU_LANGUAGES,
    EXPLICIT_DUB_KEYWORDS,
    EXTENDED_CUT_TAG_RE,
    FOREIGN_TRACK_NAME_RE,
    ISO_639_1_TO_2,
    PRO_WRESTLING_AND_PPV_RE,
    SB_HEADERS,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_API_KEY,
    TMDB_BASE,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    clean_filename_to_title,
    compute_hollywood_popularity_score,
    compute_true_quality_score,
    determine_primary_genres,
    extract_year_from_text,
    flush_audit_log,
    get_tmdb_movie_details,
    has_animation_live_action_mismatch,
    has_sequel_number_mismatch,
    inspect_media_container_full,
    is_allowed_mainstream_production,
    is_future_release,
    normalize_for_exact_title_compare,
    sanitize_tmdb_rating,
    supabase_patch_row,
    supabase_upsert,
    titles_match_flexibly,
)

mem_lock = threading.RLock()


def _create_fresh_http_session():
    sess = requests.Session()
    sess.headers.update({"User-Agent": "MediaStudioCatalogAudit/2.6 (+https://archive.org)"})
    adp = requests.adapters.HTTPAdapter(pool_connections=24, pool_maxsize=24, max_retries=0)
    sess.mount("https://", adp)
    sess.mount("http://", adp)
    if hasattr(sc, "session"):
        sc.session = sess
    return sess


_HTTP_SESSION = _create_fresh_http_session()

PROTECTED_GENRES_LOW = {
    "18+ soft", "18+ hard", "18+",
    "ex-yu filmovi", "ex-yu klasici", "ex-yu crtići", "ex-yu animirani",
    "klasični crtići", "disney kratki crtići",
}

_AUTHOR_BASE_IDS = {aid.strip().lower() for _, aid in _CURATED_AUTHORS if aid}

OBVIOUS_NON_MOVIE_INTRUDER_RE = re.compile(
    r"(?i)(?:\b(?:soul[\s._-]*train|amphitheater|concerts?[\s._-]*in[\s._-]*the[\s._-]*park|"
    r"recorded[\s._-]*live|live[\s._-]*in[\s._-]*concert|full[\s._-]*concert|"
    r"press[\s._-]*junket|red[\s._-]*carpet|cast[\s._-]*interview|full[\s._-]*interview|"
    r"charlie[\s._-]*rose|q\s*&\s*a\s+with|featurette|making[\s._-]*of|"
    r"behind[\s._-]*the[\s._-]*scenes|deleted[\s._-]*scenes?|bloopers?|gag[\s._-]*reel|"
    r"video[\s._-]*essay|film[\s._-]*review|ending[\s._-]*explained|podcast|webinar|lecture)\b)"
)

GENERIC_FILENAME_STEM_RE = re.compile(
    r"(?i)^(?:(?:video|movie|film|output|final|encode|title|track|disc|disk|dvd|cd|part|pt|"
    r"file|chapter|vts|segment|feature|main|rip|stream|img|vid|mov|dsc|dcim|tape|capture|avseq)[\s._-]*\d*|"
    r"main[\s._-]*feature.*|.*[\s._-]*reencode.*|"
    r"vts[\s._-]*\d+[\s._-]*\d*|dvd[\s._-]*video|dvd[\s._-]*volume|screen[\s._-]*recording.*|"
    r"vlc[\s._-]*record.*|obs[\s._-]*record.*|"
    r"20\d{2}[-_.]\d{2}[-_.]\d{2}(?:[\s._-]+\d{2}[-_.]\d{2}[-_.]\d{2})?|"
    r"\d{5,}-[a-z0-9]{10,}(?:-\d+)?|"
    r"m4v\d+|nveexport|[a-z]\d+[\s._-]*t\d+|\d+[\s._-]*\d+|[0-9a-f]{10,}|[a-z0-9]{10,})$"
)

# Sveobuhvatna zaštita za Director's Cut, Extended, Redux (npr. Dina Redux / Apocalypse Now Redux),
# Spicediver, Workprint, Assembly Cut, Ultimate Cut, Open Matte, Despecialized, Final Cut, Uncut, Criterion, itd.
SPECIAL_EDITION_PROTECT_RE = re.compile(
    r"(?i)(?:" + EXTENDED_CUT_TAG_RE.pattern.replace("(?i)", "", 1) +
    r"|\b(?:redux|spicediver|final[\s._-]*cut|assembly[\s._-]*cut|workprint|rough[\s._-]*cut|"
    r"special[\s._-]*edition|ultimate[\s._-]*(?:cut|edition)|collector'?s?[\s._-]*edition|"
    r"anniversary[\s._-]*edition|criterion|restored|remastered|4k[\s._-]*remaster|"
    r"theatrical[\s._-]*(?:cut|edition|version)|international[\s._-]*(?:cut|version)|"
    r"tv[\s._-]*(?:cut|version|edition)|television[\s._-]*(?:cut|version|edition)|"
    r"uncut|unrated|open[\s._-]*matte|despecialized|4k77|4k80|4k83|"
    r"alternat(?:e|ive)[\s._-]*(?:cut|edition|version|ending)|"
    r"complete[\s._-]*(?:cut|version)|integral[\s._-]*(?:cut|version)|"
    r"hybrid[\s._-]*(?:cut|edition)|colorized|black[\s._-]*and[\s._-]*white)\b)"
)

# Tagovi verzija koji se uklanjaju iz imena datoteke prilikom usporedbe s čistim TMDB naslovom
EDITION_STRIP_FOR_TITLE_COMPARE_RE = re.compile(
    r"(?i)\b(?:redux|spicediver|director'?s?[\s._-]*cut|extended(?:[\s._-]*(?:cut|edition|version))?|"
    r"final[\s._-]*cut|assembly[\s._-]*cut|workprint|rough[\s._-]*cut|"
    r"special[\s._-]*edition|ultimate[\s._-]*(?:cut|edition)|collector'?s?[\s._-]*edition|"
    r"anniversary[\s._-]*edition|criterion(?:[\s._-]*collection)?|restored|remastered|"
    r"theatrical[\s._-]*(?:cut|edition|version)|international[\s._-]*(?:cut|version)|"
    r"taiwanese[\s._-]*(?:cut|version)|usa[\s._-]*(?:cut|version)|us[\s._-]*(?:cut|version)|"
    r"uk[\s._-]*(?:cut|version)|hong[\s._-]*kong[\s._-]*(?:cut|version)|european[\s._-]*(?:cut|version)|"
    r"tv[\s._-]*(?:cut|version|edition)|uncut|unrated|open[\s._-]*matte|despecialized|"
    r"4k77|4k80|4k83|alternat(?:e|ive)[\s._-]*(?:cut|edition|version|ending)|"
    r"hybrid[\s._-]*(?:cut|edition)|colorized|high[\s._-]*code|highcode|dvdrip|dv[\s._-]*drip|fxg|axxo|yify|rarbg)\b"
)

# Očiti parodijski ili tuđi mashupovi koji NISU legitimne verzije filma
FAKE_PARODY_MASHUP_RE = re.compile(
    r"(?i)\b(?:anti-cheese|de-feminized|minecraft[\s._-]*movie|gameplay|walkthrough|cutscenes|"
    r"reaction[\s._-]*video|(?:movie|film)[\s._-]*review|ending[\s._-]*explained|"
    r"video[\s._-]*essay|audio[\s._-]*book|audiobook)\b"
)

CONTAINER_ENCODER_WATERMARK_RE = re.compile(
    r"(?i)(?:encoded\s+by|ripped\s+by|video-editor|free\s+video\s+editor|video\s+compressor|"
    r"video\s+converter|handbrake|ffmpeg|lavf|mkvmerge|gpac|yts|yify|rarbg|galaxyrg|etrg|psa|pahe|"
    r"bdrip|brrip|webrip|web-dl|bluray|1080p|720p|2160p|x264|x265|hevc|dts|aac|ac3|"
    r"\b(?:www[\s._-]+)?[a-z0-9-]+(?:[\s._-]+(?:com|net|org|tv|me|io|cc|co|ru|br|es|fr|de|it))\b|"
    r"^(?:my\s+great|my\s+movie|my\s+video|untitled|sequence\s*\d*|project\s*\d*|movie\s*\d*|video\s*\d*)$|"
    r"^age[\s._-]*rating\b|^(?:drama|comedy|action|horror|thriller|family|adventure|romance)(?:\s*&\s*(?:drama|comedy|action|horror|thriller|family|adventure|romance))+$)"
)

DUAL_OR_SUBBED_RELEASE_RE = re.compile(
    r"(?i)(?:^|[\W_])(?:dual[\s._-]*audio|dual[\s._-]*[aá]udio|dual|multi[\s._-]*audio|"
    r"2audio|3audio|vietsub|viet[\s._-]*sub|ensub|subbed|vostfr|sub[\s._-]*esp|sub[\s._-]*por)(?:$|[\W_])"
)

MULTILINGUAL_LANG_NAMES = {
    "en": {"english", "ingles", "inglés", "inglês", "anglais", "englisch", "inglese", "eng"},
    "ja": {"japanese", "japones", "japonés", "japonês", "japonais", "japanisch", "giapponese", "jpn", "jap"},
    "fr": {"french", "frances", "francés", "francês", "francais", "français", "franzosisch", "französisch", "francese", "fre", "fra"},
    "es": {"spanish", "espanol", "español", "espanhol", "espagnol", "spanisch", "spagnolo", "spa", "esp", "latino", "castellano"},
    "de": {"german", "aleman", "alemán", "alemao", "alemão", "allemand", "deutsch", "tedesco", "ger", "deu"},
    "it": {"italian", "italiano", "italien", "italienisch", "ita"},
    "pt": {"portuguese", "portugues", "portugués", "português", "portugais", "portugiesisch", "portoghese", "por"},
    "ru": {"russian", "ruso", "russo", "russe", "russisch", "rus"},
    "ko": {"korean", "coreano", "coreen", "coréen", "koreanisch", "kor"},
    "zh": {"chinese", "chino", "chines", "chinês", "chinois", "chinesisch", "cinese", "mandarin", "cantonese", "chi", "zho"},
    "cs": {"czech", "checo", "tcheque", "tchèque", "tschechisch", "ceco", "cesky", "český", "cze", "ces"},
    "pl": {"polish", "polaco", "polonais", "polnisch", "polacco", "polski", "pol"},
    "sv": {"swedish", "sueco", "suedois", "suédois", "schwedisch", "svedese", "svenska", "swe"},
    "da": {"danish", "danes", "danés", "dinamarques", "danois", "danisch", "dänisch", "danese", "dansk", "dan"},
    "no": {"norwegian", "noruego", "noruegues", "norvegien", "norvégien", "norwegisch", "norvegese", "norsk", "nor"},
    "nl": {"dutch", "holandes", "holandés", "holandes", "neerlandais", "néerlandais", "niederlandisch", "niederländisch", "olandese", "nederlands", "dut", "nld"},
    "tr": {"turkish", "turco", "turc", "turkisch", "türkisch", "turkce", "türkçe", "tur"},
    "hi": {"hindi", "hin"},
    "ar": {"arabic", "arabe", "árabe", "arabisch", "arabo", "ara"},
}

STOP_WORDS = {
    "the", "a", "an", "of", "and", "in", "on", "to", "for", "at", "by", "with", "from",
    "la", "le", "les", "el", "los", "las", "der", "die", "das", "il", "lo", "i", "gli",
    "os", "as", "o", "um", "uma", "de", "do", "da", "dos", "das", "em", "no", "na", "part", "dio"
}

_ALL_TMDB_TITLES_CACHE = {}
_TMDB_IMDB_CACHE = {}
_TMDB_TRANSLATIONS_CACHE = {}
_ARCHIVE_ITEM_MD_CACHE = {}


def _parse_cli_int(flag, default_val):
    for i, arg in enumerate(sys.argv[1:], start=1):
        if arg == flag and i + 1 < len(sys.argv) and sys.argv[i + 1].isdigit():
            return int(sys.argv[i + 1])
        if arg.startswith(f"{flag}=") and arg.split("=", 1)[1].isdigit():
            return int(arg.split("=", 1)[1])
    return default_val


def _parse_cli_str(flag, default_val=""):
    for i, arg in enumerate(sys.argv[1:], start=1):
        if arg == flag and i + 1 < len(sys.argv):
            return sys.argv[i + 1].strip()
        if arg.startswith(f"{flag}="):
            return arg.split("=", 1)[1].strip()
    return default_val


def is_protected_curated_row(row):
    genres = [str(g).strip().lower() for g in (row.get("genres") or []) if g]
    if any(g in PROTECTED_GENRES_LOW for g in genres):
        return True
    aid_low = str(row.get("archive_id") or "").strip().lower()
    base_id = aid_low.split(",tmdb-")[0].split(",mp4")[0].strip()
    if (
        "filmography" in aid_low
        or "complete-films" in aid_low
        or base_id in _AUTHOR_BASE_IDS
        or any(slug in aid_low for slug in CURATED_CANON_ARCHIVE_SLUGS)
    ):
        return True
    return False


def fetch_all_active_movies(start_id=0):
    rows = []
    offset = 0
    page_size = 1000
    cols = (
        "id,archive_id,tmdb_id,title,media_type,genres,release_year,rating,"
        "popularity_score,stream_url,tmdb_runtime,archive_runtime,original_language,is_valid"
    )
    id_filter = f"&id=gte.{start_id}" if start_id > 0 else ""
    while True:
        h = dict(SB_HEADERS)
        h["Range"] = f"{offset}-{offset + page_size - 1}"
        r = _HTTP_SESSION.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select={cols}&media_type=eq.movie&is_valid=eq.true{id_filter}&order=id.asc",
            headers=h,
            timeout=(5, 25),
        )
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


def _expand_with_subtitles(titles_set):
    expanded = set(titles_set)
    for t in list(titles_set):
        if ":" in t:
            after_colon = t.split(":", 1)[1].strip()
            if len(after_colon) >= 4:
                expanded.add(after_colon)
            before_colon = t.split(":", 1)[0].strip()
            if len(before_colon) >= 5:
                expanded.add(before_colon)
        if " - " in t:
            after_dash = t.split(" - ", 1)[1].strip()
            if len(after_dash) >= 4:
                expanded.add(after_dash)
    return expanded


def get_all_tmdb_known_titles(tmdb_id, details=None, local_title=""):
    mid = int(tmdb_id or 0)
    base_titles = set()
    if local_title:
        base_titles.add(local_title.strip())
    if details:
        for k in ("hr_title", "orig_title", "en_title"):
            v = str(details.get(k) or "").strip()
            if v:
                base_titles.add(v)
    if mid <= 0:
        return list(_expand_with_subtitles(base_titles))

    with mem_lock:
        cached = _ALL_TMDB_TITLES_CACHE.get(mid)
    if cached is not None:
        return list(_expand_with_subtitles(base_titles | cached))

    fetched = set()
    imdb_val = ""
    try:
        r = _HTTP_SESSION.get(
            f"{TMDB_BASE}/movie/{mid}",
            params={
                "api_key": TMDB_API_KEY,
                "language": "en-US",
                "append_to_response": "alternative_titles,external_ids",
            },
            timeout=(6.0, 14.0),
        )
        if r.status_code == 200:
            en_data = r.json() or {}
            imdb_val = str(
                en_data.get("imdb_id")
                or ((en_data.get("external_ids") or {}).get("imdb_id"))
                or ""
            ).strip().lower()
            for k in ("title", "original_title"):
                v = str(en_data.get(k) or "").strip()
                if v:
                    fetched.add(v)
            for alt in ((en_data.get("alternative_titles") or {}).get("titles") or []):
                t_val = str(alt.get("title") or "").strip()
                if t_val:
                    fetched.add(t_val)
    except Exception:
        pass

    with mem_lock:
        if len(_ALL_TMDB_TITLES_CACHE) > 20000:
            _ALL_TMDB_TITLES_CACHE.clear()
        _ALL_TMDB_TITLES_CACHE[mid] = fetched
        if imdb_val.startswith("tt"):
            _TMDB_IMDB_CACHE[mid] = imdb_val

    return list(_expand_with_subtitles(base_titles | fetched))


def get_tmdb_imdb_id_on_demand(tmdb_id, details=None):
    """Dohvaća stvarni IMDb ID (ttXXXXXXX) iz detalja ili TMDB external_ids endpointa."""
    if details:
        d_imdb = str(details.get("imdb_id") or "").strip().lower()
        if d_imdb.startswith("tt"):
            return d_imdb
    mid = int(tmdb_id or 0)
    if mid <= 0:
        return ""
    with mem_lock:
        if mid in _TMDB_IMDB_CACHE:
            return _TMDB_IMDB_CACHE[mid]
    imdb_val = ""
    try:
        r = _HTTP_SESSION.get(
            f"{TMDB_BASE}/movie/{mid}/external_ids",
            params={"api_key": TMDB_API_KEY},
            timeout=(6.0, 14.0),
        )
        if r.status_code == 200:
            imdb_val = str((r.json() or {}).get("imdb_id") or "").strip().lower()
    except Exception:
        pass
    with mem_lock:
        if len(_TMDB_IMDB_CACHE) > 20000:
            _TMDB_IMDB_CACHE.clear()
        _TMDB_IMDB_CACHE[mid] = imdb_val
    return imdb_val


def get_tmdb_translated_titles_on_demand(tmdb_id):
    mid = int(tmdb_id or 0)
    if mid <= 0:
        return []
    with mem_lock:
        if mid in _TMDB_TRANSLATIONS_CACHE:
            return list(_TMDB_TRANSLATIONS_CACHE[mid])

    tr_titles = set()
    try:
        r = _HTTP_SESSION.get(
            f"{TMDB_BASE}/movie/{mid}/translations",
            params={"api_key": TMDB_API_KEY},
            timeout=(6.0, 14.0),
        )
        if r.status_code == 200:
            data = r.json() or {}
            for tr in (data.get("translations") or []):
                t_val = str((tr.get("data") or {}).get("title") or "").strip()
                if t_val:
                    tr_titles.add(t_val)
    except Exception:
        pass

    with mem_lock:
        if len(_TMDB_TRANSLATIONS_CACHE) > 15000:
            _TMDB_TRANSLATIONS_CACHE.clear()
        _TMDB_TRANSLATIONS_CACHE[mid] = tr_titles

    return list(_expand_with_subtitles(tr_titles))


def get_archive_item_metadata_on_demand(archive_id):
    """Dohvaća Archive.org item metadata (status stavke, naslov paketa, godinu i popis datoteka)."""
    base_id = str(archive_id or "").split(",tmdb-")[0].split(",mp4")[0].strip()
    if not base_id or base_id.startswith("http"):
        return None
    with mem_lock:
        if base_id in _ARCHIVE_ITEM_MD_CACHE:
            return _ARCHIVE_ITEM_MD_CACHE[base_id]

    info = None
    try:
        r = _HTTP_SESSION.get(f"https://archive.org/metadata/{base_id}", timeout=(6.0, 14.0))
        if r.status_code == 200:
            j = r.json() or {}
            if not j or j.get("is_dark"):
                info = {"is_dark_or_deleted": True}
            else:
                md = j.get("metadata") or {}
                files = j.get("files") or []
                video_files = [
                    f for f in files
                    if str(f.get("name") or "").lower().endswith((".mp4", ".mkv", ".avi", ".mov", ".m4v", ".ogv", ".webm"))
                    and str(f.get("source") or "").lower() == "original"
                ]
                is_multi_bundle = len(video_files) > 3
                raw_title = md.get("title")
                if isinstance(raw_title, list):
                    raw_title = " ".join(str(x) for x in raw_title)
                raw_year = md.get("year") or md.get("date") or ""
                if isinstance(raw_year, list):
                    raw_year = str(raw_year[0]) if raw_year else ""
                info = {
                    "is_dark_or_deleted": False,
                    "title": str(raw_title or "").strip(),
                    "year": extract_year_from_text(str(raw_year)),
                    "is_multi_bundle": is_multi_bundle,
                    "video_count": len(video_files),
                    "file_names": {str(f.get("name") or "") for f in files},
                }
    except Exception:
        pass

    with mem_lock:
        if len(_ARCHIVE_ITEM_MD_CACHE) > 15000:
            _ARCHIVE_ITEM_MD_CACHE.clear()
        _ARCHIVE_ITEM_MD_CACHE[base_id] = info
    return info


def _parse_mp4_mvhd_duration_minutes(buf):
    if not buf:
        return 0
    idx = buf.find(b"mvhd")
    if idx < 0 or idx + 24 >= len(buf):
        return 0
    try:
        version = buf[idx + 4]
        if version == 0 and idx + 24 <= len(buf):
            timescale, duration = struct.unpack(">II", buf[idx + 16:idx + 24])
            if timescale > 0 and duration > 0:
                mins = int(round((duration / float(timescale)) / 60.0))
                if 1 <= mins <= 600:
                    return mins
        elif version == 1 and idx + 36 <= len(buf):
            timescale, duration = struct.unpack(">IQ", buf[idx + 24:idx + 36])
            if timescale > 0 and duration > 0:
                mins = int(round((duration / float(timescale)) / 60.0))
                if 1 <= mins <= 600:
                    return mins
    except Exception:
        pass
    return 0


def _parse_mkv_duration_minutes(buf):
    """Izvlači stvarno trajanje (u minutama) iz Matroska (MKV/WebM) SegmentInfo zaglavlja."""
    if not buf or b"\x1a\x45\xdf\xa3" not in buf[:64]:
        return 0
    try:
        ts_scale = 1000000
        ts_idx = buf.find(b"\x2a\xd7\xb1")
        if 0 <= ts_idx and ts_idx + 8 < len(buf):
            sz_byte = buf[ts_idx + 3]
            if sz_byte & 0x80:
                sz = sz_byte & 0x7F
                if 1 <= sz <= 8 and ts_idx + 4 + sz <= len(buf):
                    val = int.from_bytes(buf[ts_idx + 4:ts_idx + 4 + sz], "big")
                    if val > 0:
                        ts_scale = val
        dur_idx = buf.find(b"\x44\x89")
        if 0 <= dur_idx and dur_idx + 7 < len(buf):
            sz_byte = buf[dur_idx + 2]
            if sz_byte == 0x84 and dur_idx + 7 <= len(buf):
                dur_ticks = struct.unpack(">f", buf[dur_idx + 3:dur_idx + 7])[0]
                secs = (dur_ticks * ts_scale) / 1e9
                mins = int(round(secs / 60.0))
                if 1 <= mins <= 600:
                    return mins
            elif sz_byte == 0x88 and dur_idx + 11 <= len(buf):
                dur_ticks = struct.unpack(">d", buf[dur_idx + 3:dur_idx + 11])[0]
                secs = (dur_ticks * ts_scale) / 1e9
                mins = int(round(secs / 60.0))
                if 1 <= mins <= 600:
                    return mins
    except Exception:
        pass
    return 0


def _read_head_and_tail_full(s_url, archive_id=""):
    """
    Učitava HEAD + TAIL kontejnera (MP4 + MKV trajanje, audio/video trake, IMDb/naslov tagovi)
    uz zaštitu od Archive.org zagušenja (`io_inconclusive=True` ako mreža privremeno zakaže).
    """
    c_info = inspect_media_container_full(s_url, http_session=_HTTP_SESSION)
    f_size = int(c_info.get("file_size") or 0)
    c_info["container_runtime_min"] = 0
    c_info["confirmed_dead"] = False
    c_info["io_inconclusive"] = False

    already_parsed_rich = bool(
        f_size > 0 and (c_info.get("titles") or c_info.get("imdb_id") or c_info.get("langs") or c_info.get("track_names"))
    )

    if not already_parsed_rich or f_size <= 0:
        try:
            r_head = _HTTP_SESSION.get(
                s_url,
                headers={"Range": "bytes=0-262143"},
                allow_redirects=True,
                timeout=(6.0, 15.0),
            )
            head_status = r_head.status_code
            if head_status in (200, 206):
                head_buf = r_head.content or b""
                if f_size <= 0:
                    cr = r_head.headers.get("Content-Range") or ""
                    if "/" in cr:
                        try:
                            f_size = int(cr.split("/")[-1].strip())
                            c_info["file_size"] = f_size
                        except Exception:
                            pass
                rt_m = _parse_mp4_mvhd_duration_minutes(head_buf) or _parse_mkv_duration_minutes(head_buf)
                if rt_m > 0:
                    c_info["container_runtime_min"] = rt_m
            elif head_status in (429, 500, 502, 503, 504):
                c_info["io_inconclusive"] = True
                return c_info
            elif head_status in (403, 404, 410, 451):
                ia_md = get_archive_item_metadata_on_demand(archive_id)
                if ia_md is None:
                    c_info["io_inconclusive"] = True
                    return c_info
                if ia_md.get("is_dark_or_deleted"):
                    c_info["confirmed_dead"] = True
                    return c_info
                fn_raw = unquote(s_url.split("/")[-1]) if "/" in s_url else ""
                if fn_raw and fn_raw not in (ia_md.get("file_names") or set()):
                    c_info["confirmed_dead"] = True
                    return c_info
                c_info["io_inconclusive"] = True
                return c_info
        except Exception:
            if f_size <= 0:
                c_info["io_inconclusive"] = True
                return c_info

    # Za velike fajlove gdje trajanje još nije pronađeno u HEAD-u, čitamo i TAIL (zadnjih 512 KB)
    if f_size > 524288 and c_info["container_runtime_min"] == 0 and not already_parsed_rich:
        try:
            tail_start = max(0, f_size - 524288)
            r_tail = _HTTP_SESSION.get(
                s_url,
                headers={"Range": f"bytes={tail_start}-{f_size - 1}"},
                allow_redirects=True,
                timeout=(6.0, 15.0),
            )
            if r_tail.status_code in (200, 206):
                tail_buf = r_tail.content or b""
                rt_tail = _parse_mp4_mvhd_duration_minutes(tail_buf) or _parse_mkv_duration_minutes(tail_buf)
                if rt_tail > 0:
                    c_info["container_runtime_min"] = rt_tail
            elif r_tail.status_code in (429, 500, 502, 503, 504):
                c_info["io_inconclusive"] = True
        except Exception:
            pass

    return c_info


def _strip_accents_basic(s):
    repl = str.maketrans(
        "čćžšđłńóśźżűőäöüáàâãäéèêëíìîïóòôõöúùûüñçýřěůťďň",
        "cczsdlnoozz" + "uo" + "aou" + "aaaaaeeeeiiiiooooouuuuncyreutdn",
    )
    return s.lower().translate(repl)


_ROMAN_NUM_MAP = {
    "ii": "2", "iii": "3", "iv": "4", "v": "5",
    "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10",
}


def _roman_to_arabic_tokens(s):
    def _repl(m):
        tok = m.group(0).lower()
        return _ROMAN_NUM_MAP.get(tok, tok)
    return re.sub(r"\b(?:ii|iii|iv|v|vi|vii|viii|ix|x)\b", _repl, str(s or ""), flags=re.I)


def _strip_edition_tags_from_title(text):
    """Uklanja 'Redux', 'Spicediver', 'Director's Cut', 'Extended', 'Workprint', 'Open Matte' itd. radi čiste usporedbe naslova."""
    s = re.sub(r"([A-Za-zčćžšđČĆŽŠĐ0-9])([\(\[])", r"\1 \2", str(text or ""))
    s = re.sub(r"([\)\]])([A-Za-zčćžšđČĆŽŠĐ0-9])", r"\1 \2", s)
    s = EDITION_STRIP_FOR_TITLE_COMPARE_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def _normalize_compact(text):
    raw_unbracketed = re.sub(r"^\s*\[([^\]]+)\]", r"\1", str(text or ""))
    raw_no_ed = _strip_edition_tags_from_title(raw_unbracketed)
    raw_no_yr = re.sub(r"\b(?:19|20)\d{2}\b", " ", raw_no_ed)
    raw_arabic = _roman_to_arabic_tokens(raw_no_yr)
    norm = normalize_for_exact_title_compare(raw_arabic)
    if not norm:
        return ""
    norm = re.sub(r"\b0+(\d+)\b", r"\1", norm)
    return re.sub(r"[^a-z0-9]", "", _strip_accents_basic(norm))


def _title_tokens(text):
    cleaned_ed = _strip_edition_tags_from_title(text)
    norm = normalize_for_exact_title_compare(cleaned_ed)
    if not norm:
        return set()
    norm_ascii = _strip_accents_basic(norm)
    return {w for w in norm_ascii.split() if len(w) >= 2 and w not in STOP_WORDS}


def _build_acronym(title_text):
    words = re.findall(r"[a-z0-9]+", _strip_accents_basic(_strip_edition_tags_from_title(title_text)))
    if len(words) < 3:
        return ""
    return "".join(w[0] for w in words if w)


def _candidate_matches_any_expected(candidate_text, expected_titles):
    if not candidate_text or not expected_titles:
        return False
    cand_cleaned = _strip_edition_tags_from_title(candidate_text)
    cand_norm = normalize_for_exact_title_compare(cand_cleaned)
    if not cand_norm or len(cand_norm) < 2:
        return False
    cand_ascii = _strip_accents_basic(cand_norm)
    cand_compact = _normalize_compact(cand_cleaned)

    expected_norms = set()
    expected_compacts = set()
    expected_acronyms = set()
    for t in expected_titles:
        if not t:
            continue
        t_clean = _strip_edition_tags_from_title(t)
        n = normalize_for_exact_title_compare(t_clean)
        if n:
            expected_norms.add(n)
            expected_norms.add(_strip_accents_basic(n))
        c = _normalize_compact(t_clean)
        if len(c) >= 2:
            expected_compacts.add(c)
        acr = _build_acronym(t_clean)
        if len(acr) >= 4:
            expected_acronyms.add(acr)

    if not expected_norms:
        return False

    if len(cand_compact) >= 2 and (cand_compact in expected_compacts or cand_compact in expected_acronyms):
        return True

    if len(cand_compact) >= 8:
        for exp_c in expected_compacts:
            if len(exp_c) >= 7 and exp_c in cand_compact:
                return True
            if len(exp_c) >= 10 and cand_compact in exp_c:
                return True

    if len(cand_compact) >= 6:
        for exp_c in expected_compacts:
            if abs(len(cand_compact) - len(exp_c)) <= 4 and len(exp_c) >= 6:
                if difflib.SequenceMatcher(None, cand_compact, exp_c).ratio() >= 0.78:
                    return True

    if titles_match_flexibly(cand_norm, expected_norms) or titles_match_flexibly(cand_ascii, expected_norms):
        return True

    cand_words = _title_tokens(cand_cleaned)
    if not cand_words:
        return False

    if 1 <= len(cand_words) <= 3 and all(len(w) >= 4 for w in cand_words):
        for exp_c in expected_compacts:
            if len(exp_c) >= 8 and all(w in exp_c for w in cand_words):
                return True

    for exp in expected_titles:
        exp_words = _title_tokens(exp)
        if not exp_words:
            continue
        overlap = len(cand_words & exp_words)
        min_req = 1 if min(len(cand_words), len(exp_words)) == 1 else 2
        if overlap >= min_req and (overlap * 100 >= len(exp_words) * 50 or overlap * 100 >= len(cand_words) * 50):
            return True
    return False


def _extract_meaningful_container_titles(c_info):
    out = []
    for raw_t in (c_info.get("titles") or []):
        cleaned_raw = re.sub(r"[\x00-\x1f]+", " ", str(raw_t)).strip()
        if not cleaned_raw or len(cleaned_raw) < 4 or len(cleaned_raw) > 140:
            continue
        if re.match(r"^tt\d{7,8}$", cleaned_raw, re.I):
            continue
        if CONTAINER_JUNK_TITLE_RE.match(cleaned_raw) or CONTAINER_ENCODER_WATERMARK_RE.search(cleaned_raw):
            continue
        cleaned_title, _ = clean_filename_to_title(cleaned_raw, fallback_to_stem=False)
        if cleaned_title and len(cleaned_title) >= 4 and not CONTAINER_JUNK_TITLE_RE.match(cleaned_title):
            if not CONTAINER_ENCODER_WATERMARK_RE.search(cleaned_title) and cleaned_title not in out:
                out.append(cleaned_title)
    return out


def _detach_glued_year(stem_text):
    s = re.sub(r"([A-Za-zčćžšđČĆŽŠĐ0-9])([\(\[])", r"\1 \2", str(stem_text or ""))
    s = re.sub(r"([\)\]])([A-Za-zčćžšđČĆŽŠĐ0-9])", r"\1 \2", s)
    return re.sub(r"([A-Za-zčćžšđČĆŽŠĐ]{3,})((?:19|20)\d{2})\b", r"\1 \2", s)


def _extract_all_candidate_years(filename_stem):
    s = _detach_glued_year(filename_stem)
    s = re.sub(r"\b20\d{2}[-_.]\d{2}[-_.]\d{2}\b", " ", s)
    s = re.sub(r"\b20\d{6}\b", " ", s)
    s = re.sub(r"_20\d{4,6}\b", " ", s)
    s = re.sub(r"(?i)\b(?:usdvd|dvd|bluray|bd|repack|remaster|edge|yts|rarbg|psa|pahe)20\d{2}\b", " ", s)
    s = re.sub(r"(?i)-edge20\d{2}\b", " ", s)
    s = re.sub(r"\b2048\b", " ", s)
    years = [int(y) for y in re.findall(r"\b((?:19|20)\d{2})\b", s)]
    return [y for y in years if 1890 <= y <= 2030]


def _track_name_matches_allowed_lang(track_name, orig_lang):
    tn_low = str(track_name or "").strip().lower()
    if not tn_low:
        return False
    if ENGLISH_OR_ORIG_TRACK_NAME_RE.search(tn_low):
        return True
    allowed_words = set(MULTILINGUAL_LANG_NAMES.get("en", set()))
    if orig_lang:
        allowed_words |= MULTILINGUAL_LANG_NAMES.get(orig_lang.lower(), set())
    tokens = set(re.findall(r"[a-zčćžšđáàâãäéèêëíìîïóòôõöúùûüñç]+", tn_low))
    return bool(tokens & allowed_words)


def _track_name_looks_foreign(track_name, orig_lang):
    tn_low = str(track_name or "").strip().lower()
    if not tn_low or _track_name_matches_allowed_lang(tn_low, orig_lang):
        return False
    if FOREIGN_TRACK_NAME_RE.search(tn_low):
        return True
    tokens = set(re.findall(r"[a-zčćžšđáàâãäéèêëíìîïóòôõöúùûüñç]+", tn_low))
    for lang_code, words in MULTILINGUAL_LANG_NAMES.items():
        if lang_code in ("en", (orig_lang or "").lower()):
            continue
        if tokens & words:
            return True
    return False


_AMBIGUOUS_SINGLE_WORD_BANDS = {"live", "the", "yes", "rush", "kiss", "queen", "cream", "cake", "tool", "heart", "poison", "europe", "asia", "chicago", "boston", "kansas", "america", "genesis", "journey", "foreigner", "survivor", "styx", "rainbow", "status", "police", "doors", "who", "cars", "cure", "cult", "bush", "muse", "blur", "pulp", "suede", "oasis", "verve", "korn", "slipknot"}
_ALL_CONCERT_ARTISTS = [
    a.lower() for a in (CONCERT_ROCK_METAL_ARTISTS + CONCERT_POP_ARTISTS + CONCERT_CLASSICAL_JAZZ_ARTISTS)
    if len(a) >= 6 and a.lower() not in _AMBIGUOUS_SINGLE_WORD_BANDS
]
STRONG_CONCERT_VENUE_RE = re.compile(
    r"(?i)(?:\b(?:in[\s._-]*concert|full[\s._-]*concert|live[\s._-]*from[\s._-]*the[\s._-]*heartland|"
    r"unplugged|world[\s._-]*tour|wembley|budokan|montreux|woodstock|glastonbury|live[\s._-]*aid)\b)"
)


def _detect_reclassifiable_concert(aid, fn_decoded, arch_rt, details=None):
    if arch_rt > 0 and arch_rt < 25:
        return None
    clean_stem_pre, _ = clean_filename_to_title(os.path.splitext(os.path.basename(fn_decoded))[0], fallback_to_stem=True)
    if details and details.get("release_date"):
        g_ids = set(details.get("genre_ids") or [])
        tmdb_titles = [details.get("hr_title") or "", details.get("en_title") or "", details.get("orig_title") or ""]
        if g_ids and 10402 not in g_ids and _candidate_matches_any_expected(clean_stem_pre, tmdb_titles):
            return None
    clean_stem, parsed_y = clean_filename_to_title(os.path.splitext(os.path.basename(fn_decoded))[0], fallback_to_stem=True)
    if not clean_stem or len(clean_stem) < 6:
        return None
    blob = f"{aid} {fn_decoded} {clean_stem}"
    if is_junk_concert(aid, blob):
        return None
    low = blob.lower()
    has_artist = any(re.search(rf"(?i)(?:^|[\W_]){re.escape(art)}(?:$|[\W_])", low) for art in _ALL_CONCERT_ARTISTS)
    has_concert_sig = bool(STRONG_CONCERT_VENUE_RE.search(blob))
    if has_artist and has_concert_sig:
        genre = classify_concert_genre(clean_stem, "", "", None)
        base_id = aid.split(",tmdb-")[0].split(",mp4")[0].strip()
        return {
            "title": clean_stem[:180],
            "genre": genre,
            "release_year": parsed_y if 1950 <= parsed_y <= 2026 else 0,
            "poster_url": f"https://archive.org/services/img/{base_id}" if base_id else "",
        }
    return None


SERIES_EPISODE_INTRUDER_RE = re.compile(
    r"(?i)(?:\bs0?\d{1,2}[\s._-]*e\d{1,3}\b|"
    r"\b\d{1,2}x(?!264\b|265\b|480\b|540\b|576\b|720\b|1080\b)\d{2,3}\b|"
    r"\b(?:season|sezona|staffel|temporada|stagione|saison)[\s._-]*\d{1,2}\b|"
    r"\bcomplete[\s._-]*series\b|"
    r"\b(?:episode|epizoda)[\s._-]*(?:0?\d{1,3})\b)"
)


def _is_series_episode_intruder(aid, fn_decoded, title, details, expected_titles=None):
    fn_only = str(fn_decoded or "")
    if not SERIES_EPISODE_INTRUDER_RE.search(fn_only):
        return False
    if re.search(r"(?i)\bepisode[\s._-]*(?:i|ii|iii|iv|v|vi|vii|viii|ix)\b", fn_only):
        return False
    if details:
        t_blob = f"{title} {details.get('orig_title') or ''} {details.get('en_title') or ''}"
        if SERIES_EPISODE_INTRUDER_RE.search(t_blob):
            return False
    if expected_titles:
        clean_fn, _ = clean_filename_to_title(os.path.splitext(os.path.basename(fn_only))[0], fallback_to_stem=False)
        if clean_fn and _candidate_matches_any_expected(clean_fn, expected_titles):
            return False
    return True



def _attempt_direct_tmdb_rematch(row, fn_decoded, stem_no_ia, c_info, old_mid):
    """
    Pokušava pronaći TOČAN TMDB zapis za dobar film koji je greškom bio pridružen pogrešnom TMDB ID-u
    (npr. po ugrađenom IMDb ID-u u kontejneru/nazivu datoteke ili po čistom naslovu + godini datoteke).
    Vraća dict s poljima za PATCH u catalog_items ili None ako se ne može 100% pouzdano potvrditi.
    """
    f_size = int(c_info.get("file_size") or 0)
    container_rt = int(c_info.get("container_runtime_min") or 0)
    arch_rt = int(row.get("archive_runtime") or 0)
    eff_rt = container_rt if container_rt > 0 else arch_rt
    aid = str(row.get("archive_id") or "").strip()

    # Odbaci očite ne-filmske datoteke i generičke nazive
    if PRO_WRESTLING_AND_PPV_RE.search(f"{aid} {fn_decoded}") or OBVIOUS_NON_MOVIE_INTRUDER_RE.search(f"{aid} {fn_decoded}"):
        return None
    if FAKE_PARODY_MASHUP_RE.search(f"{aid} {fn_decoded}"):
        return None
    if GENERIC_FILENAME_STEM_RE.match(stem_no_ia):
        return None

    candidate_mid = 0

    # A) Provjera ugrađenog IMDb ID-a iz kontejnera ili naziva datoteke -> TMDB /find/{imdb_id}
    imdb_cand = str(c_info.get("imdb_id") or "").strip().lower()
    if not imdb_cand.startswith("tt"):
        m_fn_tt = re.search(r"(?:^|[\W_])(tt\d{7,8})(?:$|[\W_])", stem_no_ia, re.I)
        if m_fn_tt:
            imdb_cand = m_fn_tt.group(1).lower()

    if imdb_cand.startswith("tt"):
        try:
            r_find = _HTTP_SESSION.get(
                f"{TMDB_BASE}/find/{imdb_cand}",
                params={"api_key": TMDB_API_KEY, "external_source": "imdb_id"},
                timeout=(6.0, 14.0),
            )
            if r_find.status_code == 200:
                m_res = (r_find.json() or {}).get("movie_results") or []
                if m_res:
                    found_id = int(m_res[0].get("id") or 0)
                    if found_id > 0 and found_id != old_mid:
                        candidate_mid = found_id
        except Exception:
            pass

    # B) Ako nemamo IMDb ID, pretraži TMDB po očišćenom nazivu i godini iz datoteke / kontejnera
    c_titles = _extract_meaningful_container_titles(c_info)
    cleaned_fn, parsed_y = clean_filename_to_title(stem_no_ia, fallback_to_stem=False)
    cand_years = _extract_all_candidate_years(stem_no_ia)
    search_year = parsed_y or (cand_years[0] if cand_years else 0)

    search_queries = []
    if cleaned_fn and len(cleaned_fn) >= 4 and not re.match(r"^tt\d{7,8}$", cleaned_fn, re.I):
        cleaned_fn_no_ed = _strip_edition_tags_from_title(cleaned_fn)
        if len(cleaned_fn_no_ed) >= 4:
            search_queries.append(cleaned_fn_no_ed)
        if cleaned_fn not in search_queries:
            search_queries.append(cleaned_fn)
    for ct in c_titles:
        ct_no_ed = _strip_edition_tags_from_title(ct)
        if len(ct_no_ed) >= 4 and ct_no_ed not in search_queries:
            search_queries.append(ct_no_ed)

    if candidate_mid <= 0 and search_queries and search_year > 0:
        for q_title in search_queries[:2]:
            try:
                r_s = _HTTP_SESSION.get(
                    f"{TMDB_BASE}/search/movie",
                    params={"api_key": TMDB_API_KEY, "query": q_title, "year": search_year, "language": "en-US"},
                    timeout=(6.0, 14.0),
                )
                if r_s.status_code == 200:
                    results = (r_s.json() or {}).get("results") or []
                    for item in results[:5]:
                        cand_id = int(item.get("id") or 0)
                        if cand_id <= 0 or cand_id == old_mid:
                            continue
                        ry = extract_year_from_text(item.get("release_date") or "")
                        if ry <= 0 or abs(ry - search_year) > 1:
                            continue
                        cand_titles = [
                            str(item.get("title") or "").strip(),
                            str(item.get("original_title") or "").strip(),
                        ]
                        if _candidate_matches_any_expected(q_title, cand_titles):
                            candidate_mid = cand_id
                            break
                if candidate_mid > 0:
                    break
            except Exception:
                pass

    if candidate_mid <= 0 or candidate_mid == old_mid:
        return None

    new_details = get_tmdb_movie_details(candidate_mid)
    if not new_details:
        return None
    if new_details.get("adult") or not is_allowed_mainstream_production(new_details):
        return None

    rel_date = new_details.get("release_date") or ""
    status = str(new_details.get("status") or "")
    new_year = extract_year_from_text(rel_date)
    if is_future_release(rel_date) or new_year > 2026 or new_year <= 0:
        return None
    if status and status not in ("Released", ""):
        return None

    if search_year > 0 and abs(new_year - search_year) > 2:
        return None

    new_expected_titles = get_all_tmdb_known_titles(
        candidate_mid, details=new_details, local_title=new_details.get("hr_title") or ""
    )

    # Provjera naslova i broja nastavka protiv novog TMDB filma
    if has_sequel_number_mismatch(new_expected_titles, fn_decoded):
        return None

    is_new_anim = 16 in (new_details.get("genre_ids") or [])
    if has_animation_live_action_mismatch(is_new_anim, {}, aid, fn_decoded):
        return None

    title_ok = bool(imdb_cand.startswith("tt"))
    if not title_ok:
        for q_t in search_queries:
            if _candidate_matches_any_expected(q_t, new_expected_titles):
                title_ok = True
                break
    if not title_ok:
        return None

    # Provjera trajanja i minimalne veličine
    new_tmdb_rt = int(new_details.get("runtime") or 0)
    is_special_cut = bool(SPECIAL_EDITION_PROTECT_RE.search(f"{aid} {fn_decoded}"))
    is_doc = 99 in (new_details.get("genre_ids") or [])
    if not is_doc and new_tmdb_rt >= 70:
        if eff_rt > 0:
            min_ok = int(new_tmdb_rt * (0.55 if is_special_cut else 0.72))
            max_ok = min(460, int(new_tmdb_rt * (2.45 if is_special_cut else 1.50)))
            if eff_rt < min_ok or eff_rt > max_ok:
                return None
        elif f_size > 0 and f_size < 160_000_000:
            return None

    # Provjera jezika audio traka u kontejneru za novi film
    new_orig_lang = str(new_details.get("original_language") or "").strip().lower()
    if new_orig_lang and new_orig_lang not in EX_YU_LANGUAGES:
        allowed_iso = {"eng", "und", "zxx"} | EX_YU_ISO_639_2 | ISO_639_1_TO_2.get(new_orig_lang, set())
        track_langs = c_info.get("langs") or set()
        if c_info.get("audio_count", 0) >= 1 and track_langs and not (track_langs & {"und", "zxx"}):
            if not (track_langs & allowed_iso):
                return None

    hr_title = str(new_details.get("hr_title") or new_details.get("orig_title") or "").strip()
    orig_title = str(new_details.get("orig_title") or hr_title).strip()
    overview_hr = str(new_details.get("overview_hr") or "").strip()
    poster_path = str(new_details.get("poster_path") or "").strip()
    backdrop_path = str(new_details.get("backdrop_path") or "").strip()
    poster_url = f"{TMDB_IMG_POSTER}{poster_path}" if poster_path else ""
    backdrop_url = f"{TMDB_IMG_BACKDROP}{backdrop_path}" if backdrop_path else ""
    if not poster_url:
        return None

    genres = determine_primary_genres(
        new_details.get("genre_ids") or [],
        new_details.get("companies") or [],
        orig_title,
        hr_title,
        overview_hr,
        orig_lang=new_orig_lang,
        countries=new_details.get("countries") or [],
        rel_year=new_year,
        vote_average=new_details.get("vote_average") or 0.0,
        has_backdrop=bool(backdrop_url),
    )
    q_score = compute_true_quality_score(fn_decoded, size_mb=(f_size / (1024.0 * 1024.0)) if f_size > 0 else 0.0, duration_mins=eff_rt)
    pop_score = compute_hollywood_popularity_score(new_details, new_year, q_score)
    rating_val = sanitize_tmdb_rating(new_details)

    patch_payload = {
        "tmdb_id": candidate_mid,
        "title": hr_title[:180],
        "genres": genres,
        "release_year": new_year,
        "rating": rating_val,
        "popularity_score": pop_score,
        "description_hr": overview_hr,
        "poster_url": poster_url,
        "backdrop_url": backdrop_url,
        "tmdb_runtime": new_tmdb_rt,
        "is_valid": True,
    }
    if eff_rt > 0:
        patch_payload["archive_runtime"] = eff_rt

    return {
        "new_tmdb_id": candidate_mid,
        "new_title": hr_title,
        "new_year": new_year,
        "genres": genres,
        "patch": patch_payload,
    }



def _find_next_playable_version_on_archive(row, dead_url):
    """
    Ako je primarni stream mrtav ili nečitljiv ni nakon 3. kruga, traži sljedeću
    najkvalitetniju čitljivu verziju istog filma na istom Archive.org itemu
    (npr. lakši .ia.mp4 derivat ili drugu kopiju među 5-6 dostupnih verzija).
    """
    aid = str(row.get("archive_id") or "").strip()
    base_id = aid.split(",tmdb-")[0].split(",mp4")[0].strip()
    if not base_id or base_id.startswith("http"):
        return None
    title = str(row.get("title") or "").strip()
    dead_norm = unquote(str(dead_url or "")).lower().split("?")[0]
    try:
        r = _HTTP_SESSION.get(f"https://archive.org/metadata/{base_id}", timeout=(6.0, 14.0))
        if r.status_code != 200:
            return None
        meta = r.json() or {}
        if not meta or meta.get("is_dark") or meta.get("is_restricted"):
            return None
        files = meta.get("files") or []
    except Exception:
        return None

    candidates = []
    from urllib.parse import quote
    for f in files:
        fname = str(f.get("name") or "")
        low = fname.lower()
        if not low.endswith((".mp4", ".m4v", ".mkv", ".avi", ".mov")):
            continue
        if any(skip in low for skip in ("trailer", "sample", "teaser", "preview", "promo", "featurette")):
            continue
        try:
            size_mb = int(f.get("size", 0)) / (1024 * 1024)
        except Exception:
            size_mb = 0
        if size_mb < 120:
            continue
        encoded_name = "/".join(quote(p) for p in fname.split("/"))
        cand_url = f"https://archive.org/download/{base_id}/{encoded_name}"
        if unquote(cand_url).lower().split("?")[0] == dead_norm:
            continue
        is_mp4 = low.endswith((".mp4", ".m4v"))
        is_ia = ".ia.mp4" in low or str(f.get("source") or "").lower() == "derivative"
        try:
            h = int(float(f.get("height") or 0))
            w = int(float(f.get("width") or 0))
        except Exception:
            h, w = 0, 0
        dur_mins = 0
        try:
            raw_len = f.get("length")
            if raw_len:
                dur_mins = int(round(float(raw_len) / 60.0))
        except Exception:
            pass
        q_score = compute_true_quality_score(fname, size_mb=size_mb, duration_mins=dur_mins, width=w, height=h, is_derivative=is_ia)
        # Preferiramo čitljiv MP4 / lakšu .ia.mp4 verziju ako je original zapeo ili je mrtav
        compat_bonus = 25 if is_mp4 else 0
        ia_bonus = 10 if (is_ia and is_mp4) else 0
        candidates.append((q_score + compat_bonus + ia_bonus, q_score, cand_url, dur_mins, fname, size_mb))

    if not candidates:
        return None
    candidates.sort(key=lambda x: (x[0], x[1], -x[5]), reverse=True)

    for _, q_score, cand_url, dur_mins, fname, size_mb in candidates[:5]:
        c_test = _read_head_and_tail_full(cand_url, archive_id=aid)
        if c_test.get("confirmed_dead") or c_test.get("io_inconclusive"):
            continue
        f_sz = int(c_test.get("file_size") or 0)
        if c_test.get("audio_count", 0) > 0 and c_test.get("video_count", 0) == 0 and (0 < f_sz < 220_000_000):
            continue
        eff_rt = int(c_test.get("container_runtime_min") or 0) or dur_mins
        patch = {"stream_url": cand_url, "is_valid": True}
        if eff_rt > 0:
            patch["archive_runtime"] = eff_rt
        return {
            "stream_url": cand_url,
            "filename": fname,
            "size_mb": round(size_mb, 1),
            "q_score": q_score,
            "archive_runtime": eff_rt,
            "patch": patch,
        }
    return None


def inspect_row_for_mismatch(row, check_containers=True, rematch_store=None):
    """
    Obavezno provodi HEAD + TAIL inspekciju kontejnera uz zaštitu od Archive.org zagušenja/timeouta
    te punu podršku za posebne verzije filmova (Director's Cut, Extended, Redux, Spicediver, Workprint, Open Matte...).
    """
    aid = str(row.get("archive_id") or "").strip()
    title = str(row.get("title") or "").strip()
    s_url = str(row.get("stream_url") or "").strip()
    mid = int(row.get("tmdb_id") or 0)
    rel_year = int(row.get("release_year") or 0)
    arch_rt = int(row.get("archive_runtime") or 0)
    tmdb_rt = int(row.get("tmdb_runtime") or 0)
    orig_lang = str(row.get("original_language") or "").strip().lower()

    if not s_url.startswith("http"):
        return True, "EMPTY_STREAM_URL", "Nedostaje ispravan http stream_url"

    fn_decoded = unquote(s_url.split("/")[-1]) if "/" in s_url else aid
    stem_raw = os.path.splitext(os.path.basename(fn_decoded))[0]
    stem_no_ia = _detach_glued_year(re.sub(r"(?i)\.ia$", "", stem_raw).strip())
    file_and_id_blob = f"{aid} {fn_decoded}"
    full_context_blob = f"{title} {file_and_id_blob}"

    is_dual_or_subbed_release = bool(DUAL_OR_SUBBED_RELEASE_RE.search(file_and_id_blob))
    is_fake_mashup = bool(FAKE_PARODY_MASHUP_RE.search(file_and_id_blob))
    is_special_cut = bool(SPECIAL_EDITION_PROTECT_RE.search(full_context_blob)) and not is_fake_mashup

    details = get_tmdb_movie_details(mid) if mid > 0 else None
    expected_titles = get_all_tmdb_known_titles(mid, details=details, local_title=title)

    # 1. Preusmjeravanje koncerata i serija
    concert_info = _detect_reclassifiable_concert(aid, fn_decoded, arch_rt, details=details)
    if concert_info is not None:
        return True, "RECLASSIFY_TO_CONCERT", f"Prebaciti u Koncerte [{concert_info['genre']}]: '{concert_info['title']}' ({fn_decoded})"
    if _is_series_episode_intruder(aid, fn_decoded, title, details, expected_titles=expected_titles):
        return True, "QUEUE_TO_SERIES", f"Epizoda/sezona serije pod filmom -> prebaciti u tv_queue: {fn_decoded}"

    # 2. OBAVEZNO učitavanje HEAD + TAIL kontejnera za SVAKI unos prije konačne odluke!
    c_info = _read_head_and_tail_full(s_url, archive_id=aid) if check_containers else {
        "file_size": 0, "video_count": 1, "audio_count": 1, "langs": set(),
        "titles": [], "track_names": [], "imdb_id": "", "container_runtime_min": 0,
        "confirmed_dead": False, "io_inconclusive": False,
    }
    f_size = int(c_info.get("file_size") or 0)
    size_gb = f_size / (1024.0 ** 3) if f_size > 0 else 0.0
    container_rt = int(c_info.get("container_runtime_min") or 0)
    io_inconclusive = bool(c_info.get("io_inconclusive"))

    if c_info.get("confirmed_dead"):
        return True, "DEAD_OR_UNREACHABLE_STREAM", f"Potvrđeno obrisan/nedostupan na Archive.org: {fn_decoded}"
    if io_inconclusive:
        return True, "IO_INCONCLUSIVE", f"Privremeno nečitljiv stream/kontejner (timeout/5xx/429): {fn_decoded}"

    # Audio-only datoteka bez video trake
    if c_info["audio_count"] > 0 and c_info["video_count"] == 0 and (0 < f_size < 220_000_000):
        return True, "AUDIO_ONLY_CONTAINER", f"Kontejner bez video trake ({fn_decoded})"

    if details and not orig_lang:
        orig_lang = str(details.get("original_language") or "").strip().lower()

    # Provjera audio traka i višejezičnih naziva traka iz zaglavlja kontejnera
    if orig_lang and orig_lang not in EX_YU_LANGUAGES:
        allowed_iso = {"eng", "und", "zxx"} | EX_YU_ISO_639_2 | ISO_639_1_TO_2.get(orig_lang, set())
        track_cnt = c_info["audio_count"]
        track_langs = c_info["langs"]
        track_names = c_info.get("track_names") or []

        if track_names:
            allowed_tnames = [tn for tn in track_names if _track_name_matches_allowed_lang(tn, orig_lang)]
            foreign_tnames = [tn for tn in track_names if _track_name_looks_foreign(tn, orig_lang)]
            if foreign_tnames and not allowed_tnames and len(foreign_tnames) >= max(1, track_cnt):
                return True, "CONTAINER_AUDIO_DUB", f"Kontejner naziv trake strani ({track_names[:3]}) != {orig_lang} ({size_gb:.2f} GB)"

        if track_cnt >= 1 and track_langs and not (track_langs & {"und", "zxx"}):
            if not (track_langs & allowed_iso):
                return True, "CONTAINER_AUDIO_DUB", f"Kontejner audio trake {sorted(track_langs)} != {orig_lang} ({size_gb:.2f} GB)"

    # Provjera ugrađenog IMDb ID-a i stvarnog naslova unutar kontejnera
    container_confirmed_film = False
    c_imdb = str(c_info.get("imdb_id") or "").strip().lower()
    if details and c_imdb.startswith("tt"):
        expected_imdb = get_tmdb_imdb_id_on_demand(mid, details=details)
        if expected_imdb.startswith("tt"):
            if c_imdb != expected_imdb:
                return _mismatch_or_rematch("CONTAINER_IMDB_MISMATCH", f"IMDb u kontejneru {c_imdb} != {expected_imdb} ({fn_decoded})")
            container_confirmed_film = True

    container_titles = _extract_meaningful_container_titles(c_info)
    for ct in container_titles:
        if OBVIOUS_NON_MOVIE_INTRUDER_RE.search(ct):
            return True, "CONTAINER_INTRUDER_TITLE", f"Ugrađeni naslov u kontejneru '{ct}' ({size_gb:.2f} GB)"
        if SPECIAL_EDITION_PROTECT_RE.search(ct) and not FAKE_PARODY_MASHUP_RE.search(ct):
            is_special_cut = True
        if expected_titles and _candidate_matches_any_expected(ct, expected_titles):
            container_confirmed_film = True

    raw_stem_matches_film = _candidate_matches_any_expected(stem_no_ia, expected_titles)
    aid_slug_clean = re.sub(r",tmdb-\d+.*$", "", aid).replace("-", " ").replace("_", " ")
    aid_matches_film = _candidate_matches_any_expected(aid_slug_clean, expected_titles)

    if not container_confirmed_film:
        for ct in container_titles:
            if expected_titles and len(_title_tokens(ct)) >= 2 and not (aid_matches_film and raw_stem_matches_film):
                if not _candidate_matches_any_expected(ct, expected_titles):
                    return _mismatch_or_rematch("CONTAINER_TITLE_MISMATCH", f"Naslov u kontejneru '{ct}' != '{title}' ({size_gb:.2f} GB)")

    def _mismatch_or_rematch(m_code, m_msg):
        if rematch_store is not None:
            rm = _attempt_direct_tmdb_rematch(row, fn_decoded, stem_no_ia, c_info, mid)
            if rm is not None:
                with mem_lock:
                    rematch_store[int(row["id"])] = rm["patch"]
                return (
                    True,
                    "REMATCH_TO_TMDB",
                    f"Prebaciti na točan TMDB id={rm['new_tmdb_id']}: '{rm['new_title']}' ({rm['new_year']}) {rm['genres']} ({fn_decoded})",
                )
        return True, m_code, m_msg

    # 3. Provjera ne-filmskih uljeza u imenu datoteke / URL-a
    if PRO_WRESTLING_AND_PPV_RE.search(file_and_id_blob) and not container_confirmed_film:
        return True, "WRESTLING_OR_PPV", f"Kečeri/PPV u streamu: {fn_decoded}"
    if OBVIOUS_NON_MOVIE_INTRUDER_RE.search(file_and_id_blob) and not container_confirmed_film:
        return True, "NON_MOVIE_INTRUDER", f"Koncert/intervju/emisija umjesto filma: {fn_decoded}"

    # 4. Provjera TMDB detalja uz punu toleranciju za Director's Cut / Extended / Redux / Spicediver / Workprint
    if details:
        rel_date = details.get("release_date") or ""
        status = str(details.get("status") or "")
        tmdb_year = extract_year_from_text(rel_date) or rel_year
        valid_years = {y for y in (tmdb_year, rel_year) if y > 0}

        if is_future_release(rel_date) or tmdb_year > 2026:
            return True, "FUTURE_UNRELEASED", f"Film još nije izašao (release_date={rel_date})"
        if status and status not in ("Released", ""):
            return True, "NOT_RELEASED_STATUS", f"TMDB status nije Released ({status})"

        eff_tmdb_rt = int(details.get("runtime") or 0) or tmdb_rt
        eff_actual_rt = container_rt if container_rt > 0 else arch_rt

        if container_rt > 0 and eff_tmdb_rt >= 70:
            if is_special_cut:
                if int(eff_tmdb_rt * 0.55) <= container_rt <= min(460, int(eff_tmdb_rt * 2.45)):
                    container_confirmed_film = True
            elif int(eff_tmdb_rt * 0.88) <= container_rt <= int(eff_tmdb_rt * 1.15):
                container_confirmed_film = True

        is_doc = 99 in (details.get("genre_ids") or [])
        if not is_doc and eff_tmdb_rt >= 70 and eff_actual_rt > 0:
            if is_special_cut:
                # Director's Cut / Extended / Redux / Spicediver / Workprint / TV Cut: široki raspon do 460 min
                min_ok = int(eff_tmdb_rt * 0.55)
                max_ok = min(460, int(eff_tmdb_rt * 2.45))
            else:
                min_ok = int(eff_tmdb_rt * 0.68)
                max_ok = max(int(eff_tmdb_rt * 1.45), min(255, int(eff_tmdb_rt * 1.75)))
            if eff_actual_rt < min_ok or eff_actual_rt > max_ok:
                rt_src = "kontejner" if container_rt > 0 else "baza"
                return True, "SEVERE_RUNTIME_MISMATCH", f"Trajanje ({rt_src}) {eff_actual_rt}m vs TMDB {eff_tmdb_rt}m ({fn_decoded})"

        if not container_confirmed_film and has_sequel_number_mismatch(expected_titles, fn_decoded):
            return _mismatch_or_rematch("SEQUEL_NUMBER_MISMATCH", f"Nesklad broja nastavka: '{fn_decoded}' za '{title}'")

        is_tmdb_anim = 16 in (details.get("genre_ids") or [])
        directors_low = {str(d).strip().lower() for d in (details.get("directors") or []) if d}
        is_hybrid_stopmotion_auteur = bool(directors_low & {"jan švankmajer", "jan svankmajer", "brothers quay", "terry gilliam", "henry selick"})
        if not container_confirmed_film and not is_hybrid_stopmotion_auteur and has_animation_live_action_mismatch(is_tmdb_anim, {}, aid, fn_decoded):
            return _mismatch_or_rematch("ANIM_LIVE_MISMATCH", f"Nesklad animirani/igrani u datoteci: {fn_decoded}")

        # Provjera IMDb ID-a u imenu datoteke (npr. tt0106262.mp4 ili art-9-tt13149356.mp4)
        fn_imdb_m = re.search(r"(?:^|[\W_])(tt\d{7,8})(?:$|[\W_])", stem_no_ia, re.I)
        if fn_imdb_m:
            fn_imdb = fn_imdb_m.group(1).lower()
            exp_imdb = get_tmdb_imdb_id_on_demand(mid, details=details)
            if exp_imdb.startswith("tt"):
                if fn_imdb == exp_imdb:
                    raw_stem_matches_film = True
                    container_confirmed_film = True
                else:
                    return _mismatch_or_rematch("FILENAME_IMDB_MISMATCH", f"IMDb u nazivu datoteke {fn_imdb} != {exp_imdb} ({fn_decoded})")

        # Ako se kontejner NIJE mogao očitati zbog privremenog zagušenja Archive.org-a, ne odbacujemo po nazivu datoteke
        is_generic_stem = bool(GENERIC_FILENAME_STEM_RE.match(stem_no_ia))
        if not container_confirmed_film and not io_inconclusive and not is_generic_stem:
            cleaned_file_title, _ = clean_filename_to_title(stem_no_ia, fallback_to_stem=False)
            candidate_years = _extract_all_candidate_years(stem_no_ia)
            if valid_years and candidate_years:
                # Ako se naslov datoteke poklapa s filmom (npr. produkcijska 1979 vs emitiranje 1982), dopuštamo ±3 god.
                year_tol = 3 if (raw_stem_matches_film or aid_matches_film) else 2
                if not any(abs(cy - vy) <= year_tol for cy in candidate_years for vy in valid_years):
                    return _mismatch_or_rematch("FILE_YEAR_MISMATCH", f"Godina u datoteci {candidate_years[0]} vs TMDB {tmdb_year} ({fn_decoded})")

            if not raw_stem_matches_film and cleaned_file_title and len(cleaned_file_title) >= 4:
                f_words = _title_tokens(cleaned_file_title)
                if (len(f_words) >= 2 or len(cleaned_file_title) >= 7) and not _candidate_matches_any_expected(cleaned_file_title, expected_titles):
                    tr_titles = get_tmdb_translated_titles_on_demand(mid)
                    if tr_titles:
                        expected_titles = list(set(expected_titles) | set(tr_titles))
                        raw_stem_matches_film = _candidate_matches_any_expected(stem_no_ia, expected_titles)
                        aid_matches_film = _candidate_matches_any_expected(aid_slug_clean, expected_titles)

                    if not raw_stem_matches_film and not _candidate_matches_any_expected(cleaned_file_title, expected_titles):
                        ia_md = get_archive_item_metadata_on_demand(aid)
                        saved_by_ia_md = False
                        if ia_md and not ia_md.get("is_dark_or_deleted") and not ia_md.get("is_multi_bundle") and ia_md.get("title"):
                            ia_title_clean, _ = clean_filename_to_title(ia_md["title"], fallback_to_stem=True)
                            ia_year = int(ia_md.get("year") or 0)
                            year_ok = (not valid_years or ia_year <= 0 or any(abs(ia_year - vy) <= 3 for vy in valid_years))
                            if year_ok and (_candidate_matches_any_expected(ia_md["title"], expected_titles) or _candidate_matches_any_expected(ia_title_clean, expected_titles)):
                                saved_by_ia_md = True
                        if not saved_by_ia_md:
                            return _mismatch_or_rematch("FILENAME_TITLE_MISMATCH", f"Datoteka '{cleaned_file_title}' ({fn_decoded}) ne odgovara '{title}' (HEAD+TAIL provjereno)")

        if not is_dual_or_subbed_release and orig_lang and orig_lang not in EX_YU_LANGUAGES:
            has_eng_tag = bool(re.search(r"(?i)(?:^|[\W_])(eng|english|orig|original)(?:$|[\W_])", file_and_id_blob))
            native_full_movie_kws = {
                "it": {"film completo"},
                "pt": {"filme completo"},
                "es": {"pelicula completa", "película completa"},
                "fr": {"film complet"},
                "de": {"ganzer film"},
            }.get(orig_lang, set())
            effective_dub_kws = [kw for kw in EXPLICIT_DUB_KEYWORDS if kw not in native_full_movie_kws]
            if not has_eng_tag and any(kw in file_and_id_blob.lower() for kw in effective_dub_kws):
                return True, "FOREIGN_DUB_RULE", f"Oznaka strane sinkronizacije u nazivu ({orig_lang}): {fn_decoded}"

    return False, "OK", ""


AUDIT_CHECKPOINT_ARCHIVE_ID = "checkpoint:audit_mismatched_streams_v1"


def load_audit_checkpoint():
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return 0
    try:
        r = _HTTP_SESSION.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            headers=SB_HEADERS,
            params={
                "select": "description_hr",
                "archive_id": f"eq.{AUDIT_CHECKPOINT_ARCHIVE_ID}",
                "limit": 1,
            },
            timeout=(5, 15),
        )
        rows = r.json() if r.status_code == 200 else []
        if rows and rows[0].get("description_hr"):
            data = json.loads(rows[0]["description_hr"])
            if isinstance(data, dict):
                return int(data.get("next_start_id") or 0)
    except Exception:
        pass
    return 0


def save_audit_checkpoint(next_start_id, checked_total=0, completed=False):
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return
    try:
        supabase_upsert(
            "catalog_items",
            [{
                "archive_id": AUDIT_CHECKPOINT_ARCHIVE_ID,
                "tmdb_id": 0,
                "title": "Audit Mismatched Streams Checkpoint v1",
                "media_type": "movie",
                "genres": [],
                "release_year": 0,
                "rating": 0.0,
                "popularity_score": -9999.0,
                "description_hr": json.dumps({
                    "next_start_id": int(next_start_id or 0),
                    "checked_total": int(checked_total or 0),
                    "completed": bool(completed),
                }),
                "poster_url": "",
                "backdrop_url": "",
                "stream_url": "",
                "is_featured": False,
                "is_valid": False,
            }],
            "archive_id",
        )
    except Exception:
        pass


def run_audit_mismatched_streams():
    start_ts = time.monotonic()
    apply_changes = "--apply" in sys.argv
    no_container = "--fast" in sys.argv
    limit_rows = _parse_cli_int("--limit", 0)
    explicit_start_id = any(a == "--start-id" or a.startswith("--start-id=") for a in sys.argv[1:])
    reset_checkpoint = "--reset-checkpoint" in sys.argv
    start_id = _parse_cli_int("--start-id", 0)
    title_filter = _parse_cli_str("--filter", "").lower()

    use_auto_checkpoint = (not explicit_start_id) and (not title_filter) and (limit_rows <= 0)
    if reset_checkpoint:
        save_audit_checkpoint(0, 0, completed=False)
        start_id = 0
    elif use_auto_checkpoint:
        saved_next_id = load_audit_checkpoint()
        if saved_next_id > 0:
            start_id = saved_next_id

    mode_lbl = "AKTIVNO ČIŠĆENJE + RE-UPARIVANJE U HODU (STREAMING DB PATCH)" if apply_changes else "DRY-RUN (samo izvještaj bez izmjena u bazi)"
    print(f"=== [AUDIT MISMATCHED STREAMS v2.7] Način: {mode_lbl} ===", flush=True)
    if use_auto_checkpoint:
        if start_id > 0:
            print(f"  ↻ Nastavljam od spremljenog checkpointa: --start-id {start_id}", flush=True)
        else:
            print("  ↻ Checkpoint: krećem od početka (id=0), napredak se automatski sprema svakih 500 filmova.", flush=True)
    print(
        f"  HEAD + TAIL pregled + Anti-Throttle + Zaštita posebnih verzija (Redux/Extended/DC do 460m): "
        f"{'ISKLJUČENO (--fast)' if no_container else 'UKLJUČENO'}",
        flush=True,
    )

    all_movies = fetch_all_active_movies(start_id=start_id)
    candidates = []
    protected_skipped = 0

    for row in all_movies:
        if is_protected_curated_row(row):
            protected_skipped += 1
            continue
        if title_filter:
            blob = f"{row.get('title') or ''} {row.get('archive_id') or ''} {row.get('stream_url') or ''}".lower()
            if title_filter not in blob:
                continue
        candidates.append(row)

    if limit_rows > 0:
        candidates = candidates[:limit_rows]

    print(
        f"  Aktivnih filmova u bazi: {len(all_movies)} | Zaštićeno (Ex-Yu/18+/Autori): {protected_skipped} | "
        f"Za provjeru: {len(candidates)}",
        flush=True,
    )

    findings = []
    rematch_payloads = {}
    checked = [0]
    last_checked_id = [start_id]
    reasons_count = {}

    applied_stats = {"rematched": 0, "replaced_copy": 0, "concerts": 0, "series": 0, "disabled": 0}
    inconclusive_next_round = []
    replacement_payloads = {}

    def _apply_finding_immediately(row, code):
        if code == "REPLACE_WITH_NEXT_COPY":
            patch_rep = replacement_payloads.get(int(row["id"]))
            if patch_rep:
                supabase_patch_row("catalog_items", row["id"], patch_rep)
                with mem_lock:
                    applied_stats["replaced_copy"] += 1
                return
        if code == "REMATCH_TO_TMDB":
            patch_m = rematch_payloads.get(int(row["id"]))
            if patch_m:
                supabase_patch_row("catalog_items", row["id"], patch_m)
                with mem_lock:
                    applied_stats["rematched"] += 1
                return
        if code == "RECLASSIFY_TO_CONCERT":
            fn_dec = unquote(str(row.get("stream_url") or "").split("/")[-1])
            c_meta = _detect_reclassifiable_concert(
                str(row.get("archive_id") or ""), fn_dec, int(row.get("archive_runtime") or 0)
            )
            if c_meta:
                patch_c = {
                    "media_type": "concert",
                    "tmdb_id": 0,
                    "title": c_meta["title"],
                    "genres": [c_meta["genre"]],
                    "is_featured": False,
                    "is_valid": True,
                }
                if c_meta["release_year"] > 0:
                    patch_c["release_year"] = c_meta["release_year"]
                if c_meta["poster_url"]:
                    patch_c["poster_url"] = c_meta["poster_url"]
                supabase_patch_row("catalog_items", row["id"], patch_c)
                with mem_lock:
                    applied_stats["concerts"] += 1
                return
        if code == "QUEUE_TO_SERIES":
            aid_str = str(row.get("archive_id") or "")
            fn_dec = unquote(str(row.get("stream_url") or "").split("/")[-1])
            clean_s_title, _ = clean_filename_to_title(os.path.splitext(os.path.basename(fn_dec))[0], fallback_to_stem=True)
            queue_series_candidate_for_tv_sync(aid_str, clean_s_title or str(row.get("title") or ""))
            supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
            with mem_lock:
                applied_stats["series"] += 1
            return
        supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
        with mem_lock:
            applied_stats["disabled"] += 1

    def worker(row):
        is_bad, code, msg = inspect_row_for_mismatch(row, check_containers=(not no_container), rematch_store=rematch_payloads)
        with mem_lock:
            checked[0] += 1
            rid = int(row.get("id") or 0)
            if rid > last_checked_id[0]:
                last_checked_id[0] = rid
            if checked[0] % 500 == 0:
                if use_auto_checkpoint:
                    save_audit_checkpoint(last_checked_id[0] + 1, checked[0], completed=False)
                print(
                    f"  ... Provjereno {checked[0]}/{len(candidates)} filmova (zadnji id={last_checked_id[0]}) | "
                    f"Pronađeno uljeza: {len(findings)} | Spremljeno u bazu: {sum(applied_stats.values())} | "
                    f"Throttle pauza: {_RATE_CTRL.throttle_events}...",
                    flush=True,
                )
            if is_bad and code == "IO_INCONCLUSIVE":
                inconclusive_next_round.append(row)
                return
            if is_bad:
                reasons_count[code] = reasons_count.get(code, 0) + 1
                findings.append((row, code, msg))
                print(
                    f"  ⚠ [{code}] id={row['id']} | {row.get('title')} ({row.get('release_year') or '?'}) "
                    f"[{row.get('archive_id')}] -> {msg}",
                    flush=True,
                )
        if is_bad and apply_changes:
            _apply_finding_immediately(row, code)

    pool = ThreadPoolExecutor(max_workers=14)
    try:
        for i in range(0, len(candidates), 50):
            chunk = candidates[i:i + 50]
            futs = [pool.submit(worker, r) for r in chunk]
            for fut in as_completed(futs):
                try:
                    fut.result()
                except Exception:
                    pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    # Krugovi 2 i 3 za privremeno nečitljive streamove (tek nakon 3. kruga: zamjena sljedećom kopijom ili is_valid=false)
    for retry_round in (2, 3):
        if not inconclusive_next_round:
            break
        retry_batch = list(inconclusive_next_round)
        inconclusive_next_round.clear()
        pause_s = 6.0 if retry_round == 2 else 12.0
        print(
            f"\n  ↻ [KRUG {retry_round}/3] Ponovna provjera {len(retry_batch)} nečitljivih streamova nakon pauze od {pause_s:.0f}s...",
            flush=True,
        )
        time.sleep(pause_s)

        def retry_worker(row):
            is_bad, code, msg = inspect_row_for_mismatch(row, check_containers=(not no_container), rematch_store=rematch_payloads)
            if is_bad and code == "IO_INCONCLUSIVE":
                if retry_round < 3:
                    with mem_lock:
                        inconclusive_next_round.append(row)
                    return
                # 3. krug neuspješan -> pokušaj zamjenu sljedećom čitljivom verzijom na Archive.org
                rep = _find_next_playable_version_on_archive(row, str(row.get("stream_url") or ""))
                if rep is not None:
                    with mem_lock:
                        replacement_payloads[int(row["id"])] = rep["patch"]
                        reasons_count["REPLACE_WITH_NEXT_COPY"] = reasons_count.get("REPLACE_WITH_NEXT_COPY", 0) + 1
                        findings.append((row, "REPLACE_WITH_NEXT_COPY", f"Zamijenjeno kopijom {rep['filename']} ({rep['size_mb']} MB, Q={rep['q_score']})"))
                    print(
                        f"  ♻ [REPLACE_WITH_NEXT_COPY] id={row['id']} | {row.get('title')} -> {rep['filename']} ({rep['size_mb']} MB)",
                        flush=True,
                    )
                    if apply_changes:
                        _apply_finding_immediately(row, "REPLACE_WITH_NEXT_COPY")
                    return
                with mem_lock:
                    reasons_count["DEAD_AFTER_3_ROUNDS"] = reasons_count.get("DEAD_AFTER_3_ROUNDS", 0) + 1
                    findings.append((row, "DEAD_AFTER_3_ROUNDS", "Nečitljiv i nakon 3 kruga provjere (nema zamjenske kopije)"))
                print(
                    f"  ✕ [DEAD_AFTER_3_ROUNDS] id={row['id']} | {row.get('title')} [{row.get('archive_id')}] -> postavljeno false",
                    flush=True,
                )
                if apply_changes:
                    _apply_finding_immediately(row, "DEAD_AFTER_3_ROUNDS")
                return
            if is_bad:
                # Kod DEAD_OR_UNREACHABLE_STREAM također prvo provjeri postoji li druga čitljiva kopija
                if code == "DEAD_OR_UNREACHABLE_STREAM":
                    rep = _find_next_playable_version_on_archive(row, str(row.get("stream_url") or ""))
                    if rep is not None:
                        with mem_lock:
                            replacement_payloads[int(row["id"])] = rep["patch"]
                            reasons_count["REPLACE_WITH_NEXT_COPY"] = reasons_count.get("REPLACE_WITH_NEXT_COPY", 0) + 1
                            findings.append((row, "REPLACE_WITH_NEXT_COPY", f"Zamijenjeno kopijom {rep['filename']} ({rep['size_mb']} MB, Q={rep['q_score']})"))
                        print(
                            f"  ♻ [REPLACE_WITH_NEXT_COPY] id={row['id']} | {row.get('title')} -> {rep['filename']} ({rep['size_mb']} MB)",
                            flush=True,
                        )
                        if apply_changes:
                            _apply_finding_immediately(row, "REPLACE_WITH_NEXT_COPY")
                        return
                with mem_lock:
                    reasons_count[code] = reasons_count.get(code, 0) + 1
                    findings.append((row, code, msg))
                print(
                    f"  ⚠ [{code}] id={row['id']} | {row.get('title')} [{row.get('archive_id')}] -> {msg}",
                    flush=True,
                )
                if apply_changes:
                    _apply_finding_immediately(row, code)

        retry_pool = ThreadPoolExecutor(max_workers=8)
        try:
            futs = [retry_pool.submit(retry_worker, r) for r in retry_batch]
            for fut in as_completed(futs):
                try:
                    fut.result()
                except Exception:
                    pass
        finally:
            retry_pool.shutdown(wait=False, cancel_futures=True)

    print("\n--- SAŽETAK DETEKTIRANIH NEPODUDARANJA ---", flush=True)
    print(f"  · Zadnji provjereni id: {last_checked_id[0]} (za nastavak koristi: --start-id {last_checked_id[0] + 1})", flush=True)
    print(f"  · Ukupno aktiviranih Archive.org anti-throttle pauza: {_RATE_CTRL.throttle_events}", flush=True)
    if not findings:
        print("  ✓ Nije pronađen nijedan pogrešno upareni stream.", flush=True)
    else:
        for code, cnt in sorted(reasons_count.items(), key=lambda x: -x[1]):
            print(f"  · {code}: {cnt}", flush=True)

    if apply_changes and findings:
        flush_audit_log(force=True)
        print(
            f"\n  ✓ Prebačeno {applied_stats['rematched']} dobrih filmova na točan TMDB ID, "
            f"zamijenjeno {applied_stats['replaced_copy']} nečitljivih streamova sljedećom kopijom po kvaliteti, "
            f"prebačeno {applied_stats['concerts']} koncerata u Koncerte, "
            f"proslijeđeno {applied_stats['series']} serija u tv_queue i "
            f"deaktivirano {applied_stats['disabled']} neispravnih zapisa "
            f"(sve spremano odmah u hodu uz rollback dnevnik).",
            flush=True,
        )
    elif findings:
        print(
            "\n  ℹ️ Ovo je bio DRY-RUN — nijedan zapis u Supabaseu nije mijenjan. "
            "Za primjenu pokreni s zastavicom: --apply",
            flush=True,
        )

    if use_auto_checkpoint:
        save_audit_checkpoint(0, checked[0], completed=True)
        print("  ✓ Checkpoint resetiran na 0 (pregledana cijela baza do kraja).", flush=True)

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(f"=== [AUDIT MISMATCHED STREAMS v2.7] Završeno za {elapsed:.1f} min! ===", flush=True)


if __name__ == "__main__":
    run_audit_mismatched_streams()
    flush_audit_log(force=True)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
