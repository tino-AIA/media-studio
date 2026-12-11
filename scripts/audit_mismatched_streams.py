import difflib
import json
import os
import re
import signal
import socket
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

socket.setdefaulttimeout(20)

_ORIG_SESSION_REQUEST = requests.Session.request
_ORIG_API_REQUEST = requests.api.request


def _enforced_timeout_request(self, method, url, *args, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (5, 25)
        return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)
    if kwargs.get("timeout") is None:
        kwargs["timeout"] = (4.0, 12.0)
    return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)


def _enforced_api_request(method, url, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (5, 25)
        return _ORIG_API_REQUEST(method, url, **kwargs)
    if kwargs.get("timeout") is None:
        kwargs["timeout"] = (4.0, 12.0)
    return _ORIG_API_REQUEST(method, url, **kwargs)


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
    clean_filename_to_title,
    extract_year_from_text,
    flush_audit_log,
    get_tmdb_movie_details,
    has_animation_live_action_mismatch,
    has_sequel_number_mismatch,
    inspect_media_container_full,
    is_future_release,
    normalize_for_exact_title_compare,
    supabase_patch_row,
    titles_match_flexibly,
)

mem_lock = threading.RLock()


def _create_fresh_http_session():
    sess = requests.Session()
    adp = requests.adapters.HTTPAdapter(pool_connections=48, pool_maxsize=48, max_retries=0)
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
    r"vts[\s._-]*\d+[\s._-]*\d*|dvd[\s._-]*video|screen[\s._-]*recording.*|"
    r"vlc[\s._-]*record.*|obs[\s._-]*record.*|"
    r"20\d{2}[-_.]\d{2}[-_.]\d{2}(?:[\s._-]+\d{2}[-_.]\d{2}[-_.]\d{2})?|"
    r"m4v\d+|nveexport|[a-z]\d+[\s._-]*t\d+|\d+[\s._-]*\d+|[0-9a-f]{10,}|[a-z0-9]{10,})$"
)

SPECIAL_EDITION_PROTECT_RE = re.compile(
    r"(?i)(?:" + EXTENDED_CUT_TAG_RE.pattern.replace("(?i)", "", 1) +
    r"|\b(?:special\s+edition|ultimate\s+edition|collector'?s?\s+edition|anniversary\s+edition|"
    r"criterion|restored|remastered|theatrical\s+edition|theatrical\s+version|international\s+cut)\b)"
)

CONTAINER_ENCODER_WATERMARK_RE = re.compile(
    r"(?i)(?:encoded\s+by|ripped\s+by|video-editor|free\s+video\s+editor|video\s+compressor|"
    r"video\s+converter|handbrake|ffmpeg|lavf|mkvmerge|gpac|yts|yify|rarbg|galaxyrg|etrg|psa|pahe|"
    r"bdrip|brrip|webrip|web-dl|bluray|1080p|720p|2160p|x264|x265|hevc|dts|aac|ac3|"
    r"\bwww[\s._-]+[a-z0-9-]+[\s._-]+(?:com|net|org|tv|me|io|cc|co|ru|br|es|fr|de|it)\b|"
    r"^(?:my\s+great|my\s+movie|my\s+video|untitled|sequence\s*\d*|project\s*\d*|movie\s*\d*|video\s*\d*)$)"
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
_TMDB_TRANSLATIONS_CACHE = {}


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
    """Dohvaća SVE poznate naslove filma (HR, EN, izvorni + podnaslove + alternativne naslove)."""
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
    try:
        r = _HTTP_SESSION.get(
            f"{TMDB_BASE}/movie/{mid}",
            params={"api_key": TMDB_API_KEY, "language": "en-US", "append_to_response": "alternative_titles"},
            timeout=(5.0, 12.0),
        )
        if r.status_code == 200:
            en_data = r.json() or {}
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

    return list(_expand_with_subtitles(base_titles | fetched))


def get_tmdb_translated_titles_on_demand(tmdb_id):
    """On-demand dohvat svih međunarodnih prijevoda naslova (PL, HU, RU, PT, ES, IT, FR, DE, CS...) kad osnovni naslovi ne prođu."""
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
            timeout=(5.0, 12.0),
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


def _strip_accents_basic(s):
    repl = str.maketrans(
        "čćžšđłńóśźżűőäöüáàâãäéèêëíìîïóòôõöúùûüñçýřěůťďň",
        "cczsdlnoozz" + "uo" + "aou" + "aaaaaeeeeiiiiooooouuuuncyreutdn",
    )
    return s.lower().translate(repl)


def _normalize_compact(text):
    raw_unbracketed = re.sub(r"^\s*\[([^\]]+)\]", r"\1", str(text or ""))
    norm = normalize_for_exact_title_compare(raw_unbracketed)
    if not norm:
        return ""
    return re.sub(r"[^a-z0-9]", "", _strip_accents_basic(norm))


def _title_tokens(text):
    norm = normalize_for_exact_title_compare(text)
    if not norm:
        return set()
    norm_ascii = _strip_accents_basic(norm)
    return {w for w in norm_ascii.split() if len(w) >= 2 and w not in STOP_WORDS}


def _build_acronym(title_text):
    words = re.findall(r"[a-z0-9]+", _strip_accents_basic(str(title_text or "")))
    if len(words) < 3:
        return ""
    return "".join(w[0] for w in words if w)


def _candidate_matches_any_expected(candidate_text, expected_titles):
    if not candidate_text or not expected_titles:
        return False
    cand_norm = normalize_for_exact_title_compare(candidate_text)
    if not cand_norm or len(cand_norm) < 2:
        return False
    cand_ascii = _strip_accents_basic(cand_norm)
    cand_compact = _normalize_compact(candidate_text)

    expected_norms = set()
    expected_compacts = set()
    expected_acronyms = set()
    for t in expected_titles:
        if not t:
            continue
        n = normalize_for_exact_title_compare(t)
        if n:
            expected_norms.add(n)
            expected_norms.add(_strip_accents_basic(n))
        c = _normalize_compact(t)
        if len(c) >= 2:
            expected_compacts.add(c)
        acr = _build_acronym(t)
        if len(acr) >= 4:
            expected_acronyms.add(acr)

    if not expected_norms:
        return False

    # 1. Točno kompaktno poklapanje ili akronim (npr. 'amoflad' == 'A Matter of Life and Death', 'tbbm' == 'The Burning Buddha Man')
    if len(cand_compact) >= 2 and (cand_compact in expected_compacts or cand_compact in expected_acronyms):
        return True

    # 2. Cijeli kompaktni naslov (>= 7 znakova) sadržan unutar kompaktnog imena datoteke (ili obrnuto za skraćene datoteke >= 8 znakova)
    if len(cand_compact) >= 8:
        for exp_c in expected_compacts:
            if len(exp_c) >= 7 and exp_c in cand_compact:
                return True
            if len(exp_c) >= 10 and cand_compact in exp_c:
                return True

    # 3. Tolerancija na tipfelere uploadera (SequenceMatcher >= 0.78, npr. 'Destination Unknkown', 'Blue Shunshine', 'Centruy Hotel', 'Sudenly')
    if len(cand_compact) >= 6:
        for exp_c in expected_compacts:
            if abs(len(cand_compact) - len(exp_c)) <= 4 and len(exp_c) >= 6:
                if difflib.SequenceMatcher(None, cand_compact, exp_c).ratio() >= 0.78:
                    return True

    if titles_match_flexibly(cand_norm, expected_norms) or titles_match_flexibly(cand_ascii, expected_norms):
        return True

    cand_words = _title_tokens(candidate_text)
    if not cand_words:
        return False

    # 4. Ako su SVE značajne riječi iz kratke datoteke (npr. 'doramusical', 'spongebob pineapple', 'wonderpets reindeer')
    #    sadržane u kompaktnom naslovu filma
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
    return re.sub(r"([A-Za-zčćžšđČĆŽŠĐ]{3,})((?:19|20)\d{2})\b", r"\1 \2", str(stem_text or ""))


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
    r"(?i)(?:\\b(?:in[\\s._-]*concert|full[\\s._-]*concert|live[\\s._-]*from[\\s._-]*the[\\s._-]*heartland|"
    r"unplugged|world[\\s._-]*tour|wembley|budokan|montreux|woodstock|glastonbury|live[\\s._-]*aid)\\b)"
)


def _detect_reclassifiable_concert(aid, fn_decoded, arch_rt, details=None):
    if arch_rt > 0 and arch_rt < 25:
        return None
    # Ako je zapis već povezan sa stvarnim TMDB igranim ili dokumentarnim filmom i naslov se podudara, nije zalutali koncert
    if details and details.get("release_date"):
        g_ids = set(details.get("genre_ids") or [])
        if g_ids and 10402 not in g_ids:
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


def _is_series_episode_intruder(aid, fn_decoded, title, details):
    blob = f"{aid} {fn_decoded}"
    if not SERIES_EPISODE_INTRUDER_RE.search(blob):
        return False
    if re.search(r"(?i)\bepisode[\s._-]*(?:i|ii|iii|iv|v|vi|vii|viii|ix)\b", blob):
        return False
    if details:
        t_blob = f"{title} {details.get('orig_title') or ''} {details.get('en_title') or ''}"
        if SERIES_EPISODE_INTRUDER_RE.search(t_blob):
            return False
    return True


def inspect_row_for_mismatch(row, check_containers=True):
    """Vraća (is_bad, reason_code, detail_msg) uz punu zaštitu ispravnih filmova i posebnih izdanja."""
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

    is_dual_or_subbed_release = bool(DUAL_OR_SUBBED_RELEASE_RE.search(file_and_id_blob))
    is_special_cut = bool(SPECIAL_EDITION_PROTECT_RE.search(f"{title} {file_and_id_blob}"))
    is_fanedit_cut = bool(re.search(r"(?i)\b(?:fanedit|fan[\s._-]*edit|anti-cheese|de-feminized)\b", file_and_id_blob))

    details = get_tmdb_movie_details(mid) if mid > 0 else None

    # 1. Očiti ne-filmski uljezi u nazivu datoteke / URL-a / ID-a
    if PRO_WRESTLING_AND_PPV_RE.search(file_and_id_blob):
        return True, "WRESTLING_OR_PPV", f"Kečeri/PPV u streamu: {fn_decoded}"
    concert_info = _detect_reclassifiable_concert(aid, fn_decoded, arch_rt, details=details)
    if concert_info is not None:
        return True, "RECLASSIFY_TO_CONCERT", f"Prebaciti u Koncerte [{concert_info['genre']}]: '{concert_info['title']}' ({fn_decoded})"
    if _is_series_episode_intruder(aid, fn_decoded, title, details):
        return True, "QUEUE_TO_SERIES", f"Epizoda/sezona serije pod filmom -> prebaciti u tv_queue: {fn_decoded}"
    if OBVIOUS_NON_MOVIE_INTRUDER_RE.search(file_and_id_blob):
        return True, "NON_MOVIE_INTRUDER", f"Koncert/intervju/emisija umjesto filma: {fn_decoded}"

    # 2. Dohvat svih poznatih međunarodnih naslova ako postoji tmdb_id > 0
    expected_titles = get_all_tmdb_known_titles(mid, details=details, local_title=title)

    raw_stem_matches_film = _candidate_matches_any_expected(stem_no_ia, expected_titles)
    aid_slug_clean = re.sub(r",tmdb-\d+.*$", "", aid).replace("-", " ").replace("_", " ")
    aid_matches_film = _candidate_matches_any_expected(aid_slug_clean, expected_titles)

    if details:
        rel_date = details.get("release_date") or ""
        status = str(details.get("status") or "")
        tmdb_year = extract_year_from_text(rel_date) or rel_year
        valid_years = {y for y in (tmdb_year, rel_year) if y > 0}

        if is_future_release(rel_date) or tmdb_year > 2026:
            return True, "FUTURE_UNRELEASED", f"Film još nije izašao (release_date={rel_date})"
        if status and status not in ("Released", ""):
            return True, "NOT_RELEASED_STATUS", f"TMDB status nije Released ({status})"

        if not orig_lang:
            orig_lang = str(details.get("original_language") or "").strip().lower()
        eff_tmdb_rt = int(details.get("runtime") or 0) or tmdb_rt

        # Provjera trajanja uz zaštitu za Director's Cut / Extended / Special Edition (do 2.10x trajanja)
        is_doc = 99 in (details.get("genre_ids") or [])
        if not is_doc and eff_tmdb_rt >= 70 and arch_rt > 0:
            if is_special_cut and not is_fanedit_cut:
                min_ok = int(eff_tmdb_rt * 0.65)
                max_ok = min(295, int(eff_tmdb_rt * 2.10))
            else:
                min_ok = int(eff_tmdb_rt * 0.68)
                max_ok = max(int(eff_tmdb_rt * 1.45), min(255, int(eff_tmdb_rt * 1.75)))
            if arch_rt < min_ok or arch_rt > max_ok:
                return True, "SEVERE_RUNTIME_MISMATCH", f"Trajanje {arch_rt}m vs TMDB {eff_tmdb_rt}m ({fn_decoded})"

        # Pogrešan broj nastavka u imenu datoteke
        if has_sequel_number_mismatch(expected_titles, fn_decoded):
            return True, "SEQUEL_NUMBER_MISMATCH", f"Nesklad broja nastavka: '{fn_decoded}' za '{title}'"

        # Miješanje animacije i igranog filma
        is_tmdb_anim = 16 in (details.get("genre_ids") or [])
        if has_animation_live_action_mismatch(is_tmdb_anim, {}, aid, fn_decoded):
            return True, "ANIM_LIVE_MISMATCH", f"Nesklad animirani/igrani u datoteci: {fn_decoded}"

        # Provjera godine i naslova u datoteci
        is_generic_stem = bool(GENERIC_FILENAME_STEM_RE.match(stem_no_ia))
        if not is_generic_stem:
            cleaned_file_title, _ = clean_filename_to_title(stem_no_ia, fallback_to_stem=False)
            candidate_years = _extract_all_candidate_years(stem_no_ia)
            if valid_years and candidate_years:
                if not any(abs(cy - vy) <= 2 for cy in candidate_years for vy in valid_years):
                    return True, "FILE_YEAR_MISMATCH", f"Godina u datoteci {candidate_years[0]} vs TMDB {tmdb_year} ({fn_decoded})"

            if not raw_stem_matches_film and cleaned_file_title and len(cleaned_file_title) >= 4:
                f_words = _title_tokens(cleaned_file_title)
                if (len(f_words) >= 2 or len(cleaned_file_title) >= 7) and not _candidate_matches_any_expected(cleaned_file_title, expected_titles):
                    tr_titles = get_tmdb_translated_titles_on_demand(mid)
                    if tr_titles:
                        expected_titles = list(set(expected_titles) | set(tr_titles))
                        raw_stem_matches_film = _candidate_matches_any_expected(stem_no_ia, expected_titles)
                        aid_matches_film = _candidate_matches_any_expected(aid_slug_clean, expected_titles)
                    if not raw_stem_matches_film and not _candidate_matches_any_expected(cleaned_file_title, expected_titles):
                        return True, "FILENAME_TITLE_MISMATCH", f"Datoteka '{cleaned_file_title}' ({fn_decoded}) ne odgovara '{title}'"

        # Provjera eksplicitnih oznaka strane sinkronizacije u imenu datoteke/ID-u (titlovi/legendado NISU dub!)
        if not is_dual_or_subbed_release and orig_lang and orig_lang not in EX_YU_LANGUAGES:
            has_eng_tag = bool(re.search(r"(?i)(?:^|[\W_])(eng|english|orig|original)(?:$|[\W_])", file_and_id_blob))
            if not has_eng_tag and any(kw in file_and_id_blob.lower() for kw in EXPLICIT_DUB_KEYWORDS):
                return True, "FOREIGN_DUB_RULE", f"Oznaka strane sinkronizacije u nazivu ({orig_lang}): {fn_decoded}"

    # 3. Adaptivno čitanje početka (HEAD) i kraja (TAIL) kontejnera za velike fajlove (4–15+ GB)
    if check_containers:
        c_info = inspect_media_container_full(s_url, http_session=_HTTP_SESSION)
        f_size = int(c_info.get("file_size") or 0)
        size_gb = f_size / (1024.0 ** 3) if f_size > 0 else 0.0

        # Audio-only datoteka bez video trake
        if c_info["audio_count"] > 0 and c_info["video_count"] == 0 and (0 < f_size < 220_000_000):
            return True, "AUDIO_ONLY_CONTAINER", f"Kontejner bez video trake ({fn_decoded})"

        # Provjera audio traka i višejezičnih naziva traka iz zaglavlja kontejnera
        if orig_lang and orig_lang not in EX_YU_LANGUAGES:
            allowed_iso = {"eng", "und", "zxx"} | EX_YU_ISO_639_2 | ISO_639_1_TO_2.get(orig_lang, set())
            track_cnt = c_info["audio_count"]
            track_langs = c_info["langs"]
            track_names = c_info.get("track_names") or []

            if track_names:
                has_allowed_tname = any(_track_name_matches_allowed_lang(tn, orig_lang) for tn in track_names)
                has_foreign_tname = any(_track_name_looks_foreign(tn, orig_lang) for tn in track_names)
                if has_foreign_tname and not has_allowed_tname:
                    return True, "CONTAINER_AUDIO_DUB", f"Kontejner naziv trake strani ({track_names[:3]}) != {orig_lang} ({size_gb:.2f} GB)"

            if track_cnt >= 1 and track_langs and not (track_langs & {"und", "zxx"}):
                if not (track_langs & allowed_iso):
                    return True, "CONTAINER_AUDIO_DUB", f"Kontejner audio trake {sorted(track_langs)} != {orig_lang} ({size_gb:.2f} GB)"

        # Provjera ugrađenog IMDb ID-a i stvarnog naslova unutar kontejnera
        c_imdb = str(c_info.get("imdb_id") or "").strip().lower()
        if details and c_imdb.startswith("tt"):
            expected_imdb = str(details.get("imdb_id") or "").strip().lower()
            if expected_imdb.startswith("tt") and c_imdb != expected_imdb:
                return True, "CONTAINER_IMDB_MISMATCH", f"IMDb u kontejneru {c_imdb} != {expected_imdb} ({fn_decoded})"

        container_titles = _extract_meaningful_container_titles(c_info)
        for ct in container_titles:
            if OBVIOUS_NON_MOVIE_INTRUDER_RE.search(ct):
                return True, "CONTAINER_INTRUDER_TITLE", f"Ugrađeni naslov u kontejneru '{ct}' ({size_gb:.2f} GB)"
            if expected_titles and len(_title_tokens(ct)) >= 2 and not (aid_matches_film and raw_stem_matches_film):
                if not _candidate_matches_any_expected(ct, expected_titles):
                    return True, "CONTAINER_TITLE_MISMATCH", f"Naslov u kontejneru '{ct}' != '{title}' ({size_gb:.2f} GB)"

    return False, "OK", ""


def run_audit_mismatched_streams():
    start_ts = time.monotonic()
    apply_changes = "--apply" in sys.argv
    no_container = "--fast" in sys.argv
    limit_rows = _parse_cli_int("--limit", 0)
    start_id = _parse_cli_int("--start-id", 0)
    title_filter = _parse_cli_str("--filter", "").lower()

    mode_lbl = "AKTIVNO GAŠENJE (is_valid=false)" if apply_changes else "DRY-RUN (samo izvještaj bez izmjena u bazi)"
    print(f"=== [AUDIT MISMATCHED STREAMS v1.8] Način: {mode_lbl} ===", flush=True)
    print(
        f"  Čitanje kontejnera (HEAD + TAIL za velike fajlove): {'ISKLJUČENO (--fast)' if no_container else 'UKLJUČENO'}",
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
    checked = [0]
    reasons_count = {}

    def worker(row):
        is_bad, code, msg = inspect_row_for_mismatch(row, check_containers=(not no_container))
        with mem_lock:
            checked[0] += 1
            if checked[0] % 500 == 0:
                print(
                    f"  ... Provjereno {checked[0]}/{len(candidates)} filmova | Pronađeno uljeza: {len(findings)}...",
                    flush=True,
                )
            if is_bad:
                reasons_count[code] = reasons_count.get(code, 0) + 1
                findings.append((row, code, msg))
                print(
                    f"  ⚠ [{code}] id={row['id']} | {row.get('title')} ({row.get('release_year') or '?'}) "
                    f"[{row.get('archive_id')}] -> {msg}",
                    flush=True,
                )

    pool = ThreadPoolExecutor(max_workers=28)
    try:
        for i in range(0, len(candidates), 80):
            chunk = candidates[i:i + 80]
            futs = [pool.submit(worker, r) for r in chunk]
            for fut in as_completed(futs):
                try:
                    fut.result()
                except Exception:
                    pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    print("\n--- SAŽETAK DETEKTIRANIH NEPODUDARANJA ---", flush=True)
    if not findings:
        print("  ✓ Nije pronađen nijedan pogrešno upareni stream.", flush=True)
    else:
        for code, cnt in sorted(reasons_count.items(), key=lambda x: -x[1]):
            print(f"  · {code}: {cnt}", flush=True)

    if apply_changes and findings:
        moved_concerts = 0
        queued_series = 0
        disabled_bad = 0
        print(f"\n  Primjenjujem izmjene za {len(findings)} zapisa s punim rollback dnevnikom...", flush=True)
        for row, code, msg in findings:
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
                    moved_concerts += 1
                    continue
            if code == "QUEUE_TO_SERIES":
                aid_str = str(row.get("archive_id") or "")
                fn_dec = unquote(str(row.get("stream_url") or "").split("/")[-1])
                clean_s_title, _ = clean_filename_to_title(os.path.splitext(os.path.basename(fn_dec))[0], fallback_to_stem=True)
                queue_series_candidate_for_tv_sync(aid_str, clean_s_title or str(row.get("title") or ""))
                supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
                queued_series += 1
                continue
            supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
            disabled_bad += 1
        flush_audit_log(force=True)
        print(
            f"  ✓ Deaktivirano {disabled_bad} neispravnih zapisa, prebačeno {moved_concerts} koncerata u Koncerte "
            f"i proslijeđeno {queued_series} serija u tv_queue (moguć rollback preko scripts/rollback_run.py).",
            flush=True,
        )
    elif findings:
        print(
            "\n  ℹ️ Ovo je bio DRY-RUN — nijedan zapis u Supabaseu nije mijenjan. "
            "Za primjenu pokreni s zastavicom: --apply",
            flush=True,
        )

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(f"=== [AUDIT MISMATCHED STREAMS v1.8] Završeno za {elapsed:.1f} min! ===", flush=True)


if __name__ == "__main__":
    run_audit_mismatched_streams()
    flush_audit_log(force=True)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
