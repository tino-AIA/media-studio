import json
import os
import re
import struct
import atexit
import threading
import sys
import time

import signal


def _immediate_cancel_exit(signum, _frame):
    try:
        sys.stdout.write(f"\n[PREKID] Primljen signal {signum} — trenutno zaustavljam skriptu.\n")
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(128 + signum)


for _sig_name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT"):
    if hasattr(signal, _sig_name):
        signal.signal(getattr(signal, _sig_name), _immediate_cancel_exit)

import urllib.parse
from datetime import datetime, timezone
import requests
from requests.adapters import HTTPAdapter

TMDB_API_KEY = os.environ["TMDB_API_KEY"].strip()
RAW_SB_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_URL = RAW_SB_URL[:-8] if RAW_SB_URL.endswith("/rest/v1") else RAW_SB_URL
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "").strip()

TMDB_BASE = "https://api.themoviedb.org/3"
TMDB_IMG_POSTER = "https://image.tmdb.org/t/p/w500"
TMDB_IMG_BACKDROP = "https://image.tmdb.org/t/p/w1280"

session = requests.Session()
adapter = HTTPAdapter(pool_connections=48, pool_maxsize=48, max_retries=1)
session.mount("https://", adapter)
session.mount("http://", adapter)
session.headers.update({
    "User-Agent": "MediaStudioCatalogSync/4.2 (AndroidTV App; contact@mediastudio.local)",
    "Accept-Encoding": "gzip, deflate"
})

state_lock = threading.RLock()

import random
import signal
import socket
import struct
import requests.api

socket.setdefaulttimeout(24)

_ORIG_SC_SESSION_REQUEST = requests.Session.request
_ORIG_SC_API_REQUEST = requests.api.request


class GlobalArchiveTrafficGuard:
    """Centralni anti-throttle limiter, health-check i retry sustav za Archive.org kroz SVE skripte."""
    HEALTH_PROBES = [
        "https://archive.org/advancedsearch.php?q=identifier:prelinger&fl[]=identifier&rows=1&output=json",
        "https://archive.org/metadata/night_of_the_living_dead",
        "https://archive.org/metadata/his_girl_friday",
        "https://archive.org/metadata/plan_9_from_outer_space",
    ]

    def __init__(self, min_interval=0.08):
        self._lock = threading.Lock()
        self._min_interval = min_interval
        self._next_allowed = 0.0
        self._cooldown_until = 0.0
        self.throttle_events = 0
        self.consecutive_failures = 0
        self.outage_detected = False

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

    def report_success(self, url):
        if "archive.org" not in str(url):
            return
        with self._lock:
            self.consecutive_failures = 0
            if self._min_interval > 0.08:
                self._min_interval = max(0.08, self._min_interval - 0.002)

    def report_congestion(self, url, reason=""):
        if "archive.org" not in str(url):
            return
        with self._lock:
            self.throttle_events += 1
            self.consecutive_failures += 1
            now = time.monotonic()
            self._min_interval = min(0.35, self._min_interval + 0.02)
            backoff = min(12.0, random.uniform(3.0, 6.0) + (self.consecutive_failures * 0.25))
            self._cooldown_until = max(self._cooldown_until, now + backoff)
            if self.consecutive_failures >= 45:
                self.outage_detected = True

    def verify_archive_available(self, max_rounds=3, pause_between_rounds=12.0):
        """Višekratna provjera dostupnosti Archive.org-a (3 kruga x 4 probe) prije obrade kandidata."""
        for rnd in range(1, max_rounds + 1):
            ok_probes = 0
            for probe_url in self.HEALTH_PROBES:
                for attempt in range(2):
                    try:
                        r = _ORIG_SC_SESSION_REQUEST(
                            session,
                            "GET",
                            probe_url,
                            headers={"User-Agent": "MediaStudioHealthCheck/2.0"},
                            timeout=(5, 10),
                        )
                        if r.status_code == 200 and len(r.text or "") > 20:
                            ok_probes += 1
                            break
                    except Exception:
                        pass
                    time.sleep(1.2)
            print(
                f"  [ARCHIVE.ORG HEALTH CHECK {rnd}/{max_rounds}] Uspješnih probnih upita: {ok_probes}/{len(self.HEALTH_PROBES)}",
                flush=True,
            )
            if ok_probes >= 3:
                with self._lock:
                    self.consecutive_failures = 0
                    self.outage_detected = False
                return True
            if rnd < max_rounds:
                print(
                    f"  ⏳ Archive.org trenutno usporen ili preopterećen — čekam {pause_between_rounds:.0f}s prije ponovne provjere...",
                    flush=True,
                )
                time.sleep(pause_between_rounds)
        with self._lock:
            self.outage_detected = True
        print(
            "  ⚠ [SIGURNOSNI PREKID] Archive.org je nedostupan nakon 3 kruga provjere — "
            "kandidati se NEĆE odbacivati niti brisati dok se server ne oporavi!",
            flush=True,
        )
        return False


ARCHIVE_GUARD = GlobalArchiveTrafficGuard(min_interval=0.08)


def verify_archive_org_available(max_rounds=3, pause_between_rounds=12.0):
    return ARCHIVE_GUARD.verify_archive_available(max_rounds=max_rounds, pause_between_rounds=pause_between_rounds)


def is_archive_outage_active():
    return bool(ARCHIVE_GUARD.outage_detected)


def _guarded_http_request(orig_fn, self_or_method, method_or_url, *args, **kwargs):
    is_session = orig_fn is _ORIG_SC_SESSION_REQUEST
    url = str(method_or_url if is_session else args[0] if args else kwargs.get("url", ""))

    if "supabase.co" in url:
        kwargs["timeout"] = (6, 25)
        return orig_fn(self_or_method, method_or_url, *args, **kwargs)

    is_ia = "archive.org" in url
    if kwargs.get("timeout") is None:
        kwargs["timeout"] = (5.0, 12.0) if is_ia else (4.0, 10.0)
    elif is_ia and isinstance(kwargs.get("timeout"), (int, float)) and kwargs["timeout"] < 6:
        kwargs["timeout"] = (5.0, 12.0)

    max_attempts = 3 if is_ia else 2
    for attempt in range(max_attempts):
        if is_ia:
            ARCHIVE_GUARD.wait_slot(url)
        try:
            resp = orig_fn(self_or_method, method_or_url, *args, **kwargs)
            if is_ia:
                if resp.status_code in (429, 500, 502, 503, 504):
                    ARCHIVE_GUARD.report_congestion(url, f"HTTP {resp.status_code}")
                    if attempt + 1 < max_attempts:
                        time.sleep(1.5 * (attempt + 1) + random.uniform(0.3, 0.8))
                        continue
                elif resp.status_code in (200, 206):
                    ARCHIVE_GUARD.report_success(url)
            return resp
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
            if is_ia:
                ARCHIVE_GUARD.report_congestion(url, type(exc).__name__)
            if attempt + 1 < max_attempts:
                time.sleep(1.3 * (attempt + 1) + random.uniform(0.3, 0.7))
                continue
            raise


def _guarded_session_request(self, method, url, *args, **kwargs):
    return _guarded_http_request(_ORIG_SC_SESSION_REQUEST, self, method, url, *args, **kwargs)


def _guarded_api_request(method, url, **kwargs):
    return _guarded_http_request(_ORIG_SC_API_REQUEST, method, url, **kwargs)


requests.Session.request = _guarded_session_request
requests.api.request = _guarded_api_request


def get_active_script_context():
    script_name = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else "unknown_script.py"
    gh_run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    gh_attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "").strip()
    if gh_run_id:
        run_id = f"gh_{gh_run_id}" + (f"_a{gh_attempt}" if gh_attempt else "")
    else:
        run_id = _LOCAL_RUN_ID
    return script_name, run_id


_LOCAL_RUN_ID = f"run_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
_AUDIT_BUFFER = []
_AUDIT_TABLE_AVAILABLE = True

MIN_FEATURE_RUNTIME_MINS = 48
MIN_SILENT_FEATURE_RUNTIME_MINS = 40

CURATED_PROTECTED_GENRES = {
    "18+ soft", "18+ hard", "18+",
    "ex-yu filmovi", "ex-yu klasici", "ex-yu crtići", "ex-yu animirani",
    "disney i pixar klasici", "disney kratki crtići",
    "božićni", "povijesni",
}

CURATED_POVIJESNI_TMDB_IDS = {
    270000, 665, 6844, 967, 30973, 615, 24192, 31510, 11051, 8095,
    1495, 81268, 68355, 2447, 29912, 17277, 181605, 271969, 127770,
    22750, 118517,
}


def flush_audit_log(force=False):
    global _AUDIT_TABLE_AVAILABLE
    if not _AUDIT_TABLE_AVAILABLE or not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return
    to_send = []
    with state_lock:
        if len(_AUDIT_BUFFER) >= 25 or (force and _AUDIT_BUFFER):
            to_send = list(_AUDIT_BUFFER)
            _AUDIT_BUFFER.clear()
    if not to_send:
        return
    try:
        r = session.post(
            f"{SUPABASE_URL}/rest/v1/catalog_audit_log",
            headers={**SB_HEADERS, "Prefer": "return=minimal"},
            json=to_send,
            timeout=(3, 8),
        )
        if r.status_code == 404:
            # Tablica još nije kreirana u Supabaseu — nastavi rad bez rušenja skripte
            _AUDIT_TABLE_AVAILABLE = False
    except Exception:
        pass



RUN_HISTORY_CHECKPOINT_ID = "checkpoint:run_history_v1"
_RUN_JOURNAL_INITIALIZED = False
_RUN_JOURNAL_LOCK = threading.RLock()
_RUN_JOURNAL_STATS = {
    "upserted": 0,
    "updated": 0,
    "deactivated": 0,
    "restored": 0,
    "snapshots": [],  # up to 400 recent row snapshots per run for instant rollback
}


def _record_run_journal_event(action, row_id=None, archive_id="", tmdb_id=0, title="", before_state=None, after_state=None):
    global _RUN_JOURNAL_INITIALIZED
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return
    script_name, run_id = get_active_script_context()
    if script_name in ("rollback_run.py", "export_catalog_mirror.py"):
        return
    with _RUN_JOURNAL_LOCK:
        _RUN_JOURNAL_INITIALIZED = True
        act = str(action or "").upper()
        if act == "UPSERT":
            _RUN_JOURNAL_STATS["upserted"] += 1
        elif act == "DEACTIVATE":
            _RUN_JOURNAL_STATS["deactivated"] += 1
        elif act == "RESTORE":
            _RUN_JOURNAL_STATS["restored"] += 1
        else:
            _RUN_JOURNAL_STATS["updated"] += 1

        if len(_RUN_JOURNAL_STATS["snapshots"]) < 400:
            _RUN_JOURNAL_STATS["snapshots"].append({
                "id": row_id,
                "archive_id": str(archive_id or "")[:200],
                "tmdb_id": int(tmdb_id or 0),
                "title": str(title or "")[:140],
                "action": act,
                "before": before_state,
            })


def flush_run_history_journal():
    if not _RUN_JOURNAL_INITIALIZED or not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return
    script_name, run_id = get_active_script_context()
    if script_name in ("rollback_run.py", "export_catalog_mirror.py"):
        return
    with _RUN_JOURNAL_LOCK:
        total_ops = (
            _RUN_JOURNAL_STATS["upserted"]
            + _RUN_JOURNAL_STATS["updated"]
            + _RUN_JOURNAL_STATS["deactivated"]
            + _RUN_JOURNAL_STATS["restored"]
        )
        if total_ops == 0:
            return
        entry_now = {
            "run_id": run_id,
            "script_name": script_name,
            "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "upserted": _RUN_JOURNAL_STATS["upserted"],
            "updated": _RUN_JOURNAL_STATS["updated"],
            "deactivated": _RUN_JOURNAL_STATS["deactivated"],
            "restored": _RUN_JOURNAL_STATS["restored"],
            "snapshots": list(_RUN_JOURNAL_STATS["snapshots"]),
        }

    try:
        r = session.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            headers=SB_HEADERS,
            params={
                "select": "description_hr",
                "archive_id": f"eq.{RUN_HISTORY_CHECKPOINT_ID}",
                "limit": 1,
            },
            timeout=(4, 12),
        )
        history = []
        if r.status_code == 200:
            rows = r.json() or []
            if rows and rows[0].get("description_hr"):
                parsed = json.loads(rows[0]["description_hr"])
                if isinstance(parsed, dict):
                    history = list(parsed.get("runs") or [])

        # Replace existing entry for same run_id or prepend
        history = [h for h in history if h.get("run_id") != run_id]
        history.insert(0, entry_now)
        history = history[:15]  # Keep last 15 runs

        payload = [{
            "archive_id": RUN_HISTORY_CHECKPOINT_ID,
            "tmdb_id": 0,
            "title": "Run History Journal v1",
            "media_type": "movie",
            "genres": [],
            "release_year": 0,
            "rating": 0.0,
            "popularity_score": -9999.0,
            "description_hr": json.dumps({"runs": history}, ensure_ascii=False),
            "poster_url": "",
            "backdrop_url": "",
            "stream_url": "",
            "is_featured": False,
            "is_valid": False,
            "tmdb_runtime": 0,
            "archive_runtime": 0,
        }]
        session.post(
            f"{SUPABASE_URL}/rest/v1/catalog_items?on_conflict=archive_id",
            headers=SB_HEADERS,
            json=payload,
            timeout=(4, 12),
        )
    except Exception:
        pass


def record_catalog_audit(action, catalog_row_id=None, archive_id="", tmdb_id=0, title="", before_state=None, after_state=None):
    _record_run_journal_event(action, catalog_row_id, archive_id, tmdb_id, title, before_state, after_state)
    if not _AUDIT_TABLE_AVAILABLE or not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return
    script_name, run_id = get_active_script_context()
    entry = {
        "run_id": run_id,
        "script_name": script_name,
        "action": action,
        "catalog_row_id": catalog_row_id,
        "archive_id": str(archive_id or "")[:250],
        "tmdb_id": int(tmdb_id or 0),
        "title": str(title or "")[:200],
        "before_state": before_state,
        "after_state": after_state,
    }
    with state_lock:
        _AUDIT_BUFFER.append(entry)
    flush_audit_log(force=False)

_translation_cache = {}
_audio_header_cache = {}

SB_HEADERS = {
    "apikey": SUPABASE_SERVICE_KEY,
    "Content-Type": "application/json",
    "Prefer": "resolution=merge-duplicates,return=representation"
}
if SUPABASE_SERVICE_KEY and not SUPABASE_SERVICE_KEY.startswith("sb_"):
    SB_HEADERS["Authorization"] = f"Bearer {SUPABASE_SERVICE_KEY}"

EX_YU_LANGUAGES = {"hr", "sr", "bs", "sl", "mk", "sh"}
EX_YU_ISO_639_2 = {"hrv", "scr", "srp", "scc", "bos", "slv", "mac", "mkd", "hbs"}
EX_YU_DUB_ALLOW_RE = re.compile(
    r"(?i)(?:^|[\W_])(?:hr|hrv|cro|croatian|hrvatski|sr|srp|serbian|srpski|bs|bos|bosnian|bosanski|sl|slv|slovenian|slovenski|ex[\s._-]*yu|sinkronizirano|sinhronizovano)(?:$|[\W_])"
)
MAINSTREAM_PRODUCTION_LANGS = {
    "en", "es", "ca", "gl", "eu", "fr", "it", "de", "pt", "nl", "sv", "da", "no", "fi", "is",
    "cs", "sk", "pl", "hu", "lv", "lt", "et", "ee",
} | EX_YU_LANGUAGES
EX_YU_COUNTRIES = {"YU", "HR", "RS", "BA", "SI", "MK", "ME"}
MAINSTREAM_PRODUCTION_COUNTRIES = {
    "US", "GB", "UK", "CA", "AU", "NZ", "IE",
    "IT", "DE", "ES", "FR", "PT", "NL", "BE",
    "SE", "DK", "NO", "FI", "IS", "AT", "CH",
    "CZ", "SK", "XC", "PL", "HU", "LV", "LT", "EE",
} | EX_YU_COUNTRIES

ISO_639_1_TO_2 = {
    "en": {"eng"},
    "ja": {"jpn"},
    "fr": {"fre", "fra"},
    "de": {"ger", "deu"},
    "es": {"spa"},
    "it": {"ita"},
    "pt": {"por"},
    "ru": {"rus"},
    "ko": {"kor"},
    "zh": {"chi", "zho", "cmn", "yue"},
    "cn": {"chi", "zho", "yue"},
    "hr": {"hrv", "scr"},
    "sr": {"srp", "scc"},
    "bs": {"bos"},
    "sl": {"slv"},
    "mk": {"mac", "mkd"},
    "pl": {"pol"},
    "cs": {"cze", "ces"},
    "hu": {"hun"},
    "sv": {"swe"},
    "da": {"dan"},
    "no": {"nor", "nob", "nno"},
    "fi": {"fin"},
    "nl": {"dut", "nld"},
    "ca": {"cat"},
    "gl": {"glg"},
    "eu": {"baq", "eus"},
    "el": {"gre", "ell"},
    "tr": {"tur"},
    "he": {"heb"},
    "th": {"tha"},
    "vi": {"vie"},
}

EX_YU_KEYWORDS = [
    "yugoslavia", "jugoslavija", "jugoslavenski", "jugoslovenski",
    "zagreb film", "avala film", "jadran film", "centar film",
    "sutjeska film", "bosna film", "viba film", "vardar film",
    "zeta film", "kosovo film", "croatia film", "rtv zagreb", "rtv beograd",
    "tv zagreb", "tv beograd", "tv sarajevo", "tv ljubljana",
    "profesor baltazar", "professor balthazar", "šegrt hlapić", "segrt hlapic",
    "čudesna šuma", "cudesna suma", "čarobnjakov šešir", "carobnjakov sesir",
    "cvrčak i mravica", "dušan vukotić", "dusan vukotic", "surogat",
    "mali leteći medvjedići", "mali leteci medvjedici", "cipelići", "cipelici", "inspektor maska",
    "ko to tamo peva", "maratonci trče", "maratonci trce", "balkanski špijun", "tko pjeva zlo ne misli",
    "vlak u snijegu", "družba pere kvržice", "bitka na neretvi", "sutjeska",
    "valter brani sarajevo", "kozara", "kapetan leši", "gosti iz galaksije",
    "dom za vešanje", "crna mačka, beli mačor",
    "otac na službenom putu", "sjećaš li se dolly bell", "variola vera",
    "lepa sela lepo gore", "mi nismo anđeli", "bure baruta", "sabirni centar",
    "nacionalna klasa", "varljivo leto", "davitelj protiv davitelja",
    "specijalno vaspitanje", "kuduz", "ničija zemlja", "quo vadis, aida",
    "banović strahinja", "kiklop", "sokol ga nije volio", "skupljači perja",
    "žikina dinastija", "tesna koža", "montevideo", "južni vetar",
    "metastaze", "kako je počeo rat na mom otoku", "svećenikova djeca",
    "glembajevi", "u raljama života", "samo jednom se ljubi", "okupacija u 26 slika",
    "povratak otpisanih", "izbavitelj"
]

BLOCKED_ORIGINAL_LANGS = {
    "ar", "hi", "ta", "te", "ml", "bn", "ur", "pa", "mr", "gu", "kn", "si", "ne", "fa",
    "id", "ms", "jv", "su", "tl"
}

BLOCKED_REGIONAL_AND_ARABIC_KEYWORDS = [
    "bollywood", "tollywood", "kollywood", "hindi", "telugu", "tamil", "urdu",
    "punjabi", "desi", "bengali", "malayalam", "marathi", "gujarati", "kannada",
    "arabic", "arab", "islam", "quran", "khutba", "dourous", "muslim", "sheikh",
    "hindi dubbed", "dual audio hindi", "urdu dubbed",
    "indonesian", "indonesia", "malay", "malaysia", "tagalog", "bahasa", "sinetron",
    "dengan", "cinta", "jakarta", "yogyakarta", "bandung", "surabaya"
]

ARABIC_OR_INDIC_SCRIPT_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u0900-\u0D7F]")
NON_LATIN_TITLE_RE = re.compile(r"[^\u0000-\u024F\u1E00-\u1EFF\s\d\W]")

ENGLISH_STOPWORDS_RE = re.compile(
    r"(?i)\b(?:the|and|with|from|into|their|they|them|his|her|she|who|when|where|which|while|after|before|between|through|about|against|during|without|under|over|young|woman|story|life|world|family|father|mother|daughter|son|love|death|find|finds|must|become|becomes|discovers|trying|begins|returns|takes|makes|lives)\b"
)
CROATIAN_MARKERS_RE = re.compile(
    r"(?i)(?:[čćžšđ]|(?:\b(?:koji|koja|koje|kojeg|kojem|njegov|njegova|njegovo|njezin|njezina|nakon|prije|tijekom|između|prema|protiv|kroz|svijet|obitelj|priča|život|mladi|žena|čovjek|otac|majka|sin|kći|ljubav|smrt|otkriva|pokušava|počinje|vraća|postaje|godine|kada|gdje|dok)\b))"
)

MYMEMORY_GARBAGE_RE = re.compile(
    r"(?i)(?:city\s+name|probably\s+does\s+not\s+need|optional|mymemory|no\s+query\s+specified|invalid\s+language)"
)

ANIMATION_SOURCE_MARKER_RE = re.compile(
    r"(?i)(?:\b(?:cartoon|cartoons|animated|animation|anime|ova|ona|brickfilm|lego|stop[\s._-]*motion|"
    r"motion[\s._-]*comic|claymation|puppet[\s._-]*show|clone[\s._-]*wars|ratovi[\s._-]*klonova|"
    r"crtić|crtic|crtani|animirani|looney[\s._-]*tunes|merrie[\s._-]*melodies|hanna[\s._-]*barbera|"
    r"disney[\s._-]*cartoon|pixar[\s._-]*short|silly[\s._-]*symphony)\b)"
)

KIDS_AND_ANIMATED_SERIES_RE = re.compile(
    r"(?i)(?:\b(?:barney(?:'s)?|sesame[\s._-]*street|ulica[\s._-]*sezam|elmo(?:'s)?|"
    r"thomas[\s._-]*(?:&|and)[\s._-]*friends|the[\s._-]*wiggles|peppa[\s._-]*pig|paw[\s._-]*patrol|"
    r"bob[\s._-]*the[\s._-]*builder|teletubbies|blue'?s[\s._-]*clues|baby[\s._-]*einstein|"
    r"veggietales|caillou|my[\s._-]*little[\s._-]*pony|muppet\w*|fraggle[\s._-]*rock|"
    r"bear[\s._-]*in[\s._-]*the[\s._-]*big[\s._-]*blue[\s._-]*house)\b)"
)

LIVE_ACTION_SOURCE_MARKER_RE = re.compile(
    r"(?i)\b(?:live[\s._-]*action|igrani[\s._-]*film)\b"
)

MUSIC_CONCERT_SERIES_RE = re.compile(
    r"(?i)(?:\bclassic[\s._-]*albums\b|\blive[\s._-]*at[\s._-]*wembley\b|\bmtv[\s._-]*unplugged\b|\bvh1[\s._-]*storytellers\b|\brockpalast\b|\blive[\s._-]*aid\b)"
)

NON_ADULT_GENRE_OVERRIDE_IDS = {27, 9648, 80, 10402, 99, 37, 10752, 878}

HENTAI_AND_ADULT_KEYWORDS = [
    "hentai", "ecchi", "yaoi", "yuri", "erotic", "erotica", "xxx", "porn", "porno",
    "pornography", "adult anime", "adult film", "softcore", "hardcore", "nsfw",
    "nude", "naked", "sex", "uncensored hentai", "overflow", "bible black",
    "la blue girl", "urotsukidoji", "redo of healer", "high school dxd", "interspecies reviewers",
    "handjob", "blowjob", "femdom", "joi", "cei", "giantess",
    "la putiza", "putiza", "jotos", "maricones", "chichifos", "analife", "puss bucket"
]

PRO_WRESTLING_AND_PPV_RE = re.compile(
    r"(?i)\b(?:wwe|wwf|wcw|ecw|aew|tna|nxt|wrestlemania|summerslam|royal[\s._-]*rumble|"
    r"survivor[\s._-]*series|smackdown|monday[\s._-]*night[\s._-]*raw|pro[\s._-]*wrestling|wrestling|"
    r"undisputed[\s._-]*championship|intercontinental[\s._-]*championship)\b"
)

SPAM_OR_FAKE_KEYWORDS = [
    "joyblix", "for the full movie or to download", "superfans", "bestof", "best of",
    "ending explained", "movie review", "film review", "reaction", "gameplay",
    "walkthrough", "playthrough", "vtuber", "podcast", "trailer", "teaser",
    "behind the scenes", "fan made", "fan-made", "parody", "recap", "soundtrack only",
    "promo", "commercial", "bloopers", "deleted scenes", "starting soon", "twitch",
    "live stream", "livestream", "stage play", "theater production", "homelessness",
    "documentary about", "making of", "totally rad show", "half in the bag",
    "redlettermedia", "nostalgia critic", "cinemasins", "honest trailers", "watchmojo",
    "holiday special", "tv special", "featurette", "rifftrax", "mockbuster", "classic albums",
    "thomas & friends", "thomas and friends", "the wiggles", "sesame street",
    "elmo's potty time", "дискуссионный клуб", "телепередача", "выпуск", "прямой эфир",
    "doctor who", "doktor who", "clipchamp", "legendary entrance",
    "tv burp", "benny hill", "smeg outs", "smeg ups", "outtakes", "gag reel",
    "wwe", "wwf", "wcw", "ecw", "aew", "tna", "wrestlemania", "summerslam",
    "royal rumble", "survivor series", "smackdown", "monday night raw",
    "pro wrestling", "wrestling", "lucha underground",
    "global health media", "story of cholera", "cholera", "unicef", "world health organization"
] + HENTAI_AND_ADULT_KEYWORDS + BLOCKED_REGIONAL_AND_ARABIC_KEYWORDS

NON_MOVIE_SUBTITLE_SUFFIX_RE = re.compile(
    r"(?i)\b(?:holiday\s+special|tv\s+special|special|making\s+of|behind\s+the\s+scenes|"
    r"documentary|featurette|parody|rifftrax|mockbuster|review|interview|trailer|"
    r"teaser|deleted\s+scenes|bloopers|outtakes|gag\s+reel|fan\s*film|recap)\b"
)

EXPLICIT_DUB_KEYWORDS = [
    "dublado", "dublagem", "doblado", "doblaje", "ozvuchka", "дубляж", "озвучка",
    "russian dub", "spanish dub", "portuguese dub", "portugues dub", "french dub",
    "german dub", "italian dub", "hindi dubbed", "truefrench", "vostfr",
    "audio latino", "latino", "castellano", "espanol", "español", "sub espanol", "sub español",
    "en español", "en espanol", "en français", "en francais", "auf deutsch", "in italiano", "em português", "em portugues",
    "conejo en fuga", "pelicula completa", "película completa", "filme completo", "film complet", "ganzer film",
    "lektor pl", "lektor polski", "polski lektor", "dubbing pl", "polski dubbing", "polish dub", "pldub",
    "staffel", "german audio", "deutsch dub",
    "thuyet minh", "thuyetminh", "vietsub", "viet sub", "long tieng", "longtieng",
    "tagalog dub", "indonesian dub", "bahasa dub",
    "dutch dub", "dutch dubbed", "nederlands", "vlaams", "nl dub"
]

NON_ENGLISH_LANG_TOKENS = {
    "por", "portuguese", "portugues", "português",
    "spa", "spanish", "espanol", "español", "castellano", "latino", "temporada",
    "rus", "russian", "русский",
    "fre", "fra", "french", "francais", "français", "saison",
    "ger", "deu", "german", "deutsch", "staffel", "folge",
    "ita", "italian", "italiano", "stagione",
    "hin", "hindi", "ara", "arabic", "tur", "turkish",
    "pol", "polish", "polski", "lektor", "ind", "indonesian", "may", "malay",
    "dut", "nld", "dutch", "nederlands", "vlaams", "cat", "catalan", "català"
}

RELEASE_TAG_PATTERN = re.compile(
    r"(?i)\b("
    r"1080p|2160p|4k|720p|480p|360p|240p|24fps|25fps|30fps|60fps|128kbit|320kbit|"
    r"bluray|blu[\s._-]*ray(?:[\s._-]*light)?|bdrip|brrip|brxd|webrip|web[\s._-]*dl|webdl|web|"
    r"dvdrip|hdrip|hd[\s._-]*ri[\s._-]*p|vhs|vhdrip|laserdisc|ldrip|hdtv|x264|x265|h[\s._-]*264|h[\s._-]*265|hevc|avc|xvid|divx|"
    r"aac|ac3|dts|ddp5\s*1|ddp2\s*0|10bit|8bit|mp4|mkv|avi|mov|ia|remastered|restored|"
    r"colorized|extended|unrated|theatrical|directors\s*cut|director's\s*cut|uncut|"
    r"alternative\s*edition|redux|fanedit|fan\s*edit|the\s*complete\s*saga|complete\s*saga|"
    r"special\s*edition|tv\s*version|vimeo|flac|subs|despecialized|4k77|4k80|4k83|"
    r"full\s*movie|full\s*hd|hd\s*online|online|watch|movie|film|subtitles|subbed|dubbed|"
    r"eng|english|multi|dual\s*audio|original\s*version|"
    r"streaming(?:\s+gratis)?|stream|regarder|en\s+fran[cç]ais|french|italiano|ita|vf|vo|vost(?:fr|uk)?|"
    r"xclu|liens|avec\s+[a-z\u00C0-\u017F]+|"
    r"yify|yts|rarbg|galaxyrg|galaxy-rg|etrg|sparks|fgt|evo|bone|sartre|anoxmous|juggs|"
    r"shaanig|mkvcage|pahe|psa|criterion|complete\s*series|complete\s*season|tv\s*series|"
    r"the\s*original\s*series|original\s*series|tos|no\s*subs|widescreen|fullscreen|"
    r"open\s*matte|imax|hybrid|remux|hdr|sdr|dolby|atmos"
    r")\b"
)

VARIANT_TAG_RE = re.compile(
    r"(?i)[\(\[]\s*("
    r"the\s+complete\s+novel|complete\s+novel|the\s+complete\s+saga|complete\s+saga|"
    r"alternative\s+edition(?:\s+redux)?|redux|fanedit|fan\s+edit|special\s+edition|tv\s+version|"
    r"director'?s?\s*cut|theatrical\s*cut|theatrical|vimeo|mkv-flac-subs|despecialized|open\s+matte|imax|"
    r"extended\s*cut|extended|final\s*cut|workprint|unrated|uncut|tv\s*cut|us\s*cut|eu\s*cut|uk\s*cut|"
    r"restored|remastered|colorized|part\s*\d+|pt\.?\s*\d+|cd\s*\d+|disc\s*\d+"
    r")\s*[\)\]]"
)

EXTENDED_CUT_TAG_RE = re.compile(
    r"(?i)\b("
    r"redux|spicediver|extended|complete\s+saga|complete\s+novel|alternative\s+edition|"
    r"director'?s?\s*cut|final\s*cut|assembly\s*cut|workprint|rough\s*cut|ultimate\s*(?:cut|edition)|"
    r"tv\s*cut|tv\s*version|uncut|unrated|special\s+edition|fanedit|fan\s*edit|open\s+matte|imax|"
    r"despecialized|4k77|4k80|4k83|hybrid\s*(?:cut|edition)|integral\s*(?:cut|version)"
    r")\b"
)

WIDESCREEN_TAG_RE = re.compile(
    r"(?i)\b(widescreen|16x9|16_9|16-9|1080p|2160p|4k|720p|bluray|blu-ray|bdrip|brrip|web-dl|webdl|webrip|open[\s._-]*matte|imax)\b"
)

FULLSCREEN_4_3_TAG_RE = re.compile(
    r"(?i)\b(fullscreen|full[\s._-]*screen|4x3|4_3|4-3|pan[\s._-]*(?:and|&)[\s._-]*scan|vhs|vhdrip|laserdisc|ldrip)\b"
)

DUNE_1984_MARKER_RE = re.compile(
    r"(?i)\b(?:1984|lynch|redux|fanedit|complete[\s._-]*saga|alternative[\s._-]*edition)\b"
)

_ROMAN_OR_ARABIC_SEQ_MAP = {
    "i": 1, "1": 1,
    "ii": 2, "2": 2,
    "iii": 3, "3": 3,
    "iv": 4, "4": 4,
    "v": 5, "5": 5,
    "vi": 6, "6": 6,
    "vii": 7, "7": 7,
    "viii": 8, "8": 8,
    "ix": 9, "9": 9,
}

SEQUEL_TOKEN_RE = re.compile(
    r"(?i)(?:^|[\s._:\-/])(?:(?:episode|epizoda|part|chapter|vol|volume|slagalica\s+strave|saw)[\s._:\-]*)?(ix|viii|vii|vi|iv|v|iii|ii|[2-9])(?:$|[\s._:\-/])"
)

TMDB_MOVIE_GENRE_MAP = {
    37: "Vestern",
    27: "Horor",
    10752: "Ratni",
    878: "Sci-Fi klasici",
    80: "Krimi",
    53: "Triler i misterija",
    9648: "Triler i misterija",
    35: "Komedija",
    10749: "Romantični",
    28: "Akcija i avantura",
    12: "Akcija i avantura",
    18: "Drama",
    36: "Drama"
}


_STRICT_BANNED_LANGS = {
    "ko", "zh", "cn", "hi", "ta", "te", "ml", "kn", "bn", "mr", "pa", "ur",
    "ms", "id", "tl", "th", "vi", "ar", "fa", "tr", "el", "ru", "uk", "ro"
}
_STRICT_BANNED_COUNTRIES = {
    "KR", "CN", "TW", "HK", "IN", "MY", "ID", "PH", "TH", "VN", "SA", "AE", "EG", "TR", "GR", "RU", "RO"
}

CURATED_CANON_DIRECTORS = {
    "akira kurosawa", "takeshi kitano", "andrei tarkovsky", "alejandro jodorowsky",
    "alejandro gonzález iñárritu", "krzysztof kieślowski", "roman polanski",
    "ingmar bergman", "federico fellini", "sergio leone", "pier paolo pasolini",
    "francois truffaut", "françois truffaut", "jean-luc godard", "werner herzog",
    "wim wenders", "lars von trier", "michael haneke", "pedro almodóvar",
    "guillermo del toro", "alfonso cuarón", "hayao miyazaki", "isao takahata",
    "satoshi kon", "mamoru oshii", "katsuhiro otomo", "bong joon-ho", "park chan-wook",
    "wong kar-wai", "zhang yimou", "ang lee", "abbas kiarostami", "asghar farhadi",
    "ruggero deodato", "mario bava", "dario argento", "lucio fulci", "bernardo bertolucci",
    "giuseppe tornatore", "costa-gavras", "louis malle", "jacques rivette", "carl theodor dreyer",
    "gaspar noé", "leos carax", "sion sono", "takashi miike", "nobuhiko obayashi",
    "kenji mizoguchi", "yasujiro ozu", "masaki kobayashi",
    "ishirō honda", "ishiro honda", "jun fukuda", "kazuki ōmori", "kazuki omori",
    "nagisa ōshima", "nagisa oshima", "trần anh hùng", "tran anh hung",
    "ousmane sembène", "ousmane sembene", "lou ye", "sammo hung", "king hu",
    "nuri bilge ceylan", "yakov protazanov", "vsevolod pudovkin", "alexander dovzhenko", "boris barnet",
}



TALK_SHOW_OR_GAME_SHOW_RE = re.compile(
    r"(?i)(?:\b(?:late\s+show|tonight\s+show|late\s+night|late\s+late\s+show|kelly\s+clarkson\s+show|"
    r"the\s+view|hollywood\s+squares|colbert\s+report|daily\s+show|jimmy\s+kimmel|"
    r"conan(?!\s+(?:the\s+)?(?:adventurer|barbarian|destroyer))\b|"
    r"ellen\s+degeneres|oprah\s+winfrey|jay\s+leno|david\s+letterman|seth\s+meyers|james\s+corden|"
    r"stephen\s+colbert|jimmy\s+fallon|jeopardy|wheel\s+of\s+fortune|price\s+is\s+right|"
    r"family\s+feud|who\s+wants\s+to\s+be\s+a\s+millionaire|das!|talk\s+show|game\s+show|real\s+time\s+with\s+bill\s+maher|live\s+with\s+kelly|judge\s+judy|match\s+game|harald\s+schmidt|kapil\s+sharma|celebrity\s+juice|top\s+of\s+the\s+pops|big\s+brother|antiques\s+roadshow)\b)"
)

CURATED_CANON_ARCHIVE_SLUGS = (
    "dune-david-lynch-1984",
    "dune-1984-alternative-edition-redux",
    "dunethecompletesagavimeo",
    "hausu-1977-obayashi",
    "aelita-queen-of-mars-1924",
    "storm-over-asia-1928",
    "the-house-on-trubnaya-1928",
    "zvenigora.-1928",
    "max-and-ruby-dvd-collection",
    "vintage-vhs-scamper-the-penguin",
    "vintage-vhs-aladdin-and-his-magic-lamp",
    "the.-monkey.-king.-conquers.-the.-demon.-1985",
)

def is_allowed_mainstream_production(details):
    """Dopušta Hollywood (US/CA/AU/NZ/IE), cijelu EU produkciju (uklj. PL/CZ/HU), Ex-Yu
    te sve filmove kuriranih svjetskih autora i kultne svjetske klasike."""
    if not details:
        return False
    orig_lang = str(details.get("original_language") or "").lower().strip()
    countries = {str(c).upper().strip() for c in (details.get("countries") or []) if c}
    vote_cnt = int(details.get("vote_count") or 0)
    vote_avg = float(details.get("vote_average") or 0.0)

    if is_ex_yu_content(
        orig_lang,
        countries,
        details.get("orig_title") or "",
        details.get("hr_title") or "",
        details.get("overview_hr") or "",
    ):
        return True

    # Kurirani svjetski redatelji (Kurosawa, Kitano, Tarkovski, Jodorowsky, Kieślowski, Polanski, Iñárritu, Obayashi...)
    directors_low = {str(d).strip().lower() for d in (details.get("directors") or []) if d}
    if directors_low & CURATED_CANON_DIRECTORS:
        return True

    # Kultni svjetski klasici (npr. Stalker / Zona, Hausu / Kuća, Seven Samurai, Rashomon, Amélie...)
    if (vote_avg >= 7.4 and vote_cnt >= 350) or (vote_avg >= 7.0 and vote_cnt >= 1200):
        return True

    # Isključi brazilski portugalac (BR bez PT) osim ako je riječ o gore odobrenom klasiku/autoru
    if orig_lang == "pt" and "BR" in countries and "PT" not in countries:
        return False

    g_ids = set(details.get("genre_ids") or [])
    # Za crtiće / anime (16) dopuštamo priznatu japansku (ja/JP) i srednjoeuropsku animaciju (hu/cs/pl) uz >= 10 glasova
    if 16 in g_ids and orig_lang in {"ja", "hu", "cs", "pl"} and vote_cnt >= 10:
        return True

    is_mainstream_lang = orig_lang in MAINSTREAM_PRODUCTION_LANGS
    is_mainstream_country = bool(countries & MAINSTREAM_PRODUCTION_COUNTRIES)

    # Koprodukcije poput US,KR ili GB,IT (latinski/nepoznat jezik) prolaze ako je glavna zemlja Hollywood ili EU
    if orig_lang in _STRICT_BANNED_LANGS:
        return False
    if bool(countries & _STRICT_BANNED_COUNTRIES) and not (is_mainstream_lang and is_mainstream_country):
        return False

    title_blob_low = f"{details.get('orig_title') or ''} {details.get('hr_title') or ''}".lower()
    if "godzilla" in title_blob_low or "gojira" in title_blob_low:
        return True

    is_kids_or_anim = bool(g_ids & {16, 10751}) or bool(KIDS_AND_ANIMATED_SERIES_RE.search(title_blob_low))
    min_votes_req = 0 if is_kids_or_anim else 1

    if is_mainstream_lang and (not countries or is_mainstream_country):
        return vote_cnt >= min_votes_req

    if is_mainstream_country and (not orig_lang or orig_lang in {"xx", "und", "la", "yi", "eo"}):
        return vote_cnt >= min_votes_req

    # Klasici nijemog filma (1915-1929) za Vremeplov -> Nijemi film
    rel_y = extract_year_from_text(details.get("release_date") or "")
    if 1915 <= rel_y <= 1929 and vote_cnt >= 35 and vote_avg >= 6.5:
        return True

    if any(k in title_blob_low for k in ("hausu", "aelita", "storm over asia", "house on trubnaya", "zvenigora", "about dry grasses", "o suhim travama")):
        return True

    return False


def sanitize_tmdb_rating(details):
    if not details:
        return 0.0
    vote_avg = float(details.get("vote_average") or 0.0)
    vote_cnt = int(details.get("vote_count") or 0)
    if vote_cnt <= 0 or vote_avg <= 0.0:
        return 0.0
    return round(vote_avg, 1)


def compute_hollywood_popularity_score(details, rel_year, q_score):
    tmdb_pop = float(details.get("popularity") or 0.0)
    vote_avg = float(details.get("vote_average") or 0.0)
    vote_cnt = int(details.get("vote_count") or 0)
    orig_lang = str(details.get("original_language") or "").lower()
    yr = int(rel_year or 0)
    is_mainstream = (not orig_lang) or (orig_lang in MAINSTREAM_PRODUCTION_LANGS)

    if vote_cnt < 300:
        return 50.0
    if not is_mainstream and (vote_cnt < 3500 or vote_avg < 7.8):
        return 50.0

    if yr >= 2010:
        era_bonus = 3500.0
    elif yr >= 2000:
        era_bonus = 3000.0
    elif yr >= 1990:
        era_bonus = 2200.0
    elif yr >= 1980:
        era_bonus = 1600.0
    elif yr >= 1960:
        era_bonus = 700.0
    else:
        era_bonus = 250.0

    if vote_avg >= 6.5:
        rating_bonus = vote_avg * 170.0
    else:
        rating_bonus = vote_avg * 90.0

    pop_component = min(tmdb_pop * 120.0, 9000.0)
    votes_component = min(vote_cnt * 0.4, 2500.0)
    if orig_lang == "en":
        lang_bonus = 1400.0
    elif orig_lang in MAINSTREAM_PRODUCTION_LANGS:
        lang_bonus = 950.0
    else:
        lang_bonus = -1800.0
    backdrop_bonus = 400.0 if details.get("backdrop_path") else 0.0

    return round(
        max(
            200.0,
            era_bonus
            + rating_bonus
            + pop_component
            + votes_component
            + lang_bonus
            + backdrop_bonus
            + (float(q_score or 0) * 10.0)
            + max(0, yr - 1930) * 4.0,
        ),
        2,
    )


def has_animation_live_action_mismatch(is_tmdb_animated, archive_md, *texts):
    parts = [str(t) for t in texts if t]
    if isinstance(archive_md, dict):
        for field in ("title", "subject", "collection", "description"):
            val = archive_md.get(field)
            if isinstance(val, list):
                parts.extend(str(x) for x in val)
            elif val:
                parts.append(str(val))
    blob = urllib.parse.unquote(" ".join(parts))

    if not is_tmdb_animated:
        return bool(ANIMATION_SOURCE_MARKER_RE.search(blob))
    return bool(LIVE_ACTION_SOURCE_MARKER_RE.search(blob))


def extract_sequel_numbers(text):
    if not text:
        return set()
    cleaned = urllib.parse.unquote(str(text))
    cleaned = re.sub(r"(?i)\by[\s._-]*2[\s._-]*mate(?:\.is)?\b", " ", cleaned)
    cleaned = re.sub(r"^\s*(?:19\d{2}|20\d{2})\s*[-_.]\s*(?:\d{1,2}\.\s*)?", " ", cleaned)
    cleaned = re.sub(r"^\s*\d{1,2}\s+(?=[A-ZČĆŽŠĐ])", " ", cleaned)
    cleaned = re.split(
        r"(?i)(?:\b(?:19\d{2}|20\d{2})\b|\b(?:1080p|2160p|720p|480p|360p|4k\d*|bluray|blu-ray|bdrip|brrip|webrip|web-dl|dvdrip|hdtv|x264|x265|h264|h265|hevc|dts|ddp?|aac|ac3|truehd|atmos|10bit|8bit|remastered|restored|extended|unrated|redux|criterion)\b)",
        cleaned,
        maxsplit=1
    )[0]
    cleaned = re.sub(r"(?i)\b(?:5|7|2)[\s._-]*1\b|\b2[\s._-]*0\b|\bv\.?\s*f\.?\b|\b3d\b", " ", cleaned)

    nums = set()
    for m in SEQUEL_TOKEN_RE.finditer(cleaned):
        tok = m.group(1).lower()
        val = _ROMAN_OR_ARABIC_SEQ_MAP.get(tok)
        if val:
            nums.add(val)
    return nums


def has_sequel_number_mismatch(expected_titles, *candidate_texts):
    expected_nums = set()
    for t in (expected_titles or []):
        expected_nums |= extract_sequel_numbers(t)

    all_blob = " ".join(str(x) for x in list(expected_titles or []) + list(candidate_texts)).lower()
    if "3d" in all_blob and 7 in expected_nums:
        return False

    cand_nums = set()
    for ct in candidate_texts:
        s = str(ct or "").strip()
        if not s:
            continue
        if s.startswith("http"):
            cand_nums |= extract_sequel_numbers(os.path.basename(s))
        elif "/" in s and "," not in s:
            cand_nums |= extract_sequel_numbers(os.path.basename(s))

    if expected_nums and cand_nums and not (expected_nums & cand_nums):
        return True
    if not expected_nums and cand_nums:
        return True
    return False


def safe_get(url, params=None, timeout=8, max_bytes=3_500_000):
    is_ia = "archive.org" in str(url)
    req_timeout = (5.0, max(float(timeout or 8), 10.0)) if is_ia else (4.0, max(float(timeout or 8), 7.0))
    for attempt in range(3 if is_ia else 2):
        try:
            with session.get(url, params=params, timeout=req_timeout, stream=True) as r:
                if r.status_code == 200:
                    chunks = []
                    total = 0
                    for chunk in r.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            return None
                        chunks.append(chunk)
                    return json.loads(b"".join(chunks).decode("utf-8", errors="replace"))
                if r.status_code in (429, 500, 502, 503, 504):
                    time.sleep(1.2 * (attempt + 1))
                    continue
                return None
        except Exception:
            time.sleep(0.6 * (attempt + 1))
    return None


def is_text_untranslated_to_croatian(text):
    if not text or len(text.strip()) < 12:
        return False
    s = text.strip()
    if NON_LATIN_TITLE_RE.search(s):
        return True
    en_hits = len(ENGLISH_STOPWORDS_RE.findall(s))
    hr_hits = len(CROATIAN_MARKERS_RE.findall(s))
    has_hr_diacritics = bool(re.search(r"[čćžšđČĆŽŠĐ]", s))
    if en_hits >= 2 and hr_hits == 0 and not has_hr_diacritics:
        return True
    if en_hits >= 1 and hr_hits == 0 and not has_hr_diacritics and len(s) >= 22:
        return True
    return False


def translate_to_croatian(text):
    if not text or len(text.strip()) < 2:
        return text
    src = text.strip()[:1500]
    key = src[:300]
    with state_lock:
        if key in _translation_cache:
            return _translation_cache[key]

    for attempt in range(2):
        try:
            r = session.get(
                "https://translate.googleapis.com/translate_a/single",
                params={"client": "gtx", "sl": "auto", "tl": "hr", "dt": "t", "q": src},
                timeout=(2.5, 4.5),
            )
            if r.status_code == 200:
                data = r.json()
                translated = "".join(part[0] for part in (data[0] or []) if part and part[0]).strip()
                if translated and translated.lower() != src.lower() and not MYMEMORY_GARBAGE_RE.search(translated):
                    with state_lock:
                        _translation_cache[key] = translated
                    return translated
                break
            if r.status_code == 429 and attempt == 0:
                time.sleep(0.9)
        except Exception:
            if attempt == 0:
                time.sleep(0.4)

    if len(src.split()) >= 2:
        try:
            chunks = []
            current = ""
            for sentence in re.split(r"(?<=[.!?])\s+", src):
                if len(current) + len(sentence) + 1 <= 480:
                    current = f"{current} {sentence}".strip()
                else:
                    if current:
                        chunks.append(current)
                    current = sentence[:480]
            if current:
                chunks.append(current)

            translated_parts = []
            for ch in chunks[:3]:
                mr = session.get(
                    "https://api.mymemory.translated.net/get",
                    params={"q": ch, "langpair": "en|hr"},
                    timeout=(2.5, 4.5),
                )
                if mr.status_code == 200:
                    mdata = mr.json()
                    t_part = ((mdata.get("responseData") or {}).get("translatedText") or "").strip()
                    if t_part and not MYMEMORY_GARBAGE_RE.search(t_part):
                        translated_parts.append(t_part)
            if translated_parts:
                full_t = " ".join(translated_parts).strip()
                if full_t and full_t.lower() != src.lower() and not MYMEMORY_GARBAGE_RE.search(full_t):
                    with state_lock:
                        _translation_cache[key] = full_t
                    return full_t
        except Exception:
            pass

    return text


def verify_stream_url_playable(url):
    if not url or not url.startswith("http"):
        return False
    low = url.lower()
    if "archive.org/download/" in low and low.endswith((".mp4", ".m4v")):
        return True
    try:
        r = session.get(
            url,
            headers={"Range": "bytes=0-1"},
            allow_redirects=True,
            stream=True,
            timeout=(2.5, 4)
        )
        status = r.status_code
        ctype = (r.headers.get("Content-Type") or "").lower()
        r.close()
        if status in (200, 206) and "text/html" not in ctype:
            return True
    except Exception:
        pass
    return False


def _log_upserted_catalog_rows(saved_list, script_name, run_id):
    if not saved_list:
        return
    for item in saved_list:
        if not isinstance(item, dict):
            continue
        aid = str(item.get("archive_id") or "")
        if aid.startswith(("checkpoint:", "tv_queue:", "tv_queue_done:", "series_seed:", "bundle_checked:")):
            continue
        if float(item.get("popularity_score") or 0.0) <= -900.0 and not item.get("is_valid", True):
            continue
        record_catalog_audit(
            action="UPSERT",
            catalog_row_id=item.get("id"),
            archive_id=aid,
            tmdb_id=item.get("tmdb_id") or 0,
            title=item.get("title") or "",
            before_state=None,
            after_state={
                "archive_id": aid,
                "tmdb_id": item.get("tmdb_id") or 0,
                "title": item.get("title") or "",
                "media_type": item.get("media_type") or "",
                "genres": item.get("genres") or [],
                "is_valid": item.get("is_valid", True),
                "last_updated_by": f"{script_name} | {run_id}",
            },
        )


def supabase_upsert(table, rows, conflict_col):
    if not rows or not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return []
    script_name, run_id = get_active_script_context()
    conflict_cols = [c.strip() for c in conflict_col.split(",") if c.strip()]
    if conflict_cols:
        deduped_map = {}
        for row in rows:
            key = tuple(
                str(row.get(c)).strip().lower() if isinstance(row.get(c), str) else row.get(c)
                for c in conflict_cols
            )
            deduped_map[key] = row
        rows = list(deduped_map.values())

    if table == "catalog_items":
        stamped_rows = []
        for row in rows:
            r_copy = dict(row)
            aid_val = str(r_copy.get("archive_id") or "")
            s_url_val = str(r_copy.get("stream_url") or "")
            is_system_row = aid_val.startswith(("checkpoint:", "tv_queue:", "tv_queue_done:", "series_seed:", "bundle_checked:"))

            # Obvezno HEAD+TAIL čitanje kontejnera za svaki novi aktivni zapis sa stream_url-om
            if not is_system_row and r_copy.get("is_valid", True) and s_url_val.startswith("http"):
                # 1. Obvezan poster za sve filmove/serije s TMDB ID-em (bez praznih kartica u aplikaciji)
                if r_copy.get("media_type") in ("movie", "series") and int(r_copy.get("tmdb_id") or 0) > 0:
                    if not str(r_copy.get("poster_url") or "").strip().startswith("http"):
                        continue

                c_ht = read_stream_head_and_tail(s_url_val)
                if c_ht.get("confirmed_dead"):
                    continue

                # 2. Za multi-file pakete (,tmdb- ili ,f) ne puštamo nečitljive / zaključane streamove (io_inconclusive)
                is_multi_pkg_entry = (",tmdb-" in aid_val.lower()) or (",f" in aid_val.lower())
                if is_multi_pkg_entry and c_ht.get("io_inconclusive"):
                    continue

                f_sz_ht = int(c_ht.get("file_size") or 0)
                if c_ht.get("audio_count", 0) > 0 and c_ht.get("video_count", 0) == 0 and (0 < f_sz_ht < 220_000_000):
                    continue
                c_rt_ht = int(c_ht.get("container_runtime_min") or 0)
                if c_rt_ht > 0 and int(r_copy.get("archive_runtime") or 0) <= 0:
                    r_copy["archive_runtime"] = c_rt_ht

                # Provjera stvarnog trajanja iz kontejnera za filmove (uz zaštitu za Director's Cut / Extended / Redux)
                if r_copy.get("media_type") == "movie":
                    tmdb_rt_val = int(r_copy.get("tmdb_runtime") or 0)
                    g_low_set = {str(g).lower() for g in (r_copy.get("genres") or [])}
                    is_protected_niche = bool(g_low_set & {"18+ soft", "18+ hard", "18+", "klasični crtići", "disney kratki crtići", "dokumentarni"})
                    if not is_protected_niche and tmdb_rt_val >= 70 and c_rt_ht > 0:
                        is_ext = bool(EXTENDED_CUT_TAG_RE.search(f"{aid_val} {s_url_val} {r_copy.get('title') or ''}"))
                        min_rt_ok = int(tmdb_rt_val * (0.55 if is_ext else 0.68))
                        max_rt_ok = min(460, int(tmdb_rt_val * (2.45 if is_ext else 1.65)))
                        if c_rt_ht < min_rt_ok or c_rt_ht > max_rt_ok:
                            continue

                # Osiguraj hrvatski opis i latinični/hrvatski naslov ako je prazan ili na engleskom
                t_val = str(r_copy.get("title") or "").strip()
                if t_val and NON_LATIN_TITLE_RE.search(t_val):
                    tr_t = translate_to_croatian(t_val)
                    if tr_t and not NON_LATIN_TITLE_RE.search(tr_t):
                        r_copy["title"] = tr_t
                d_val = str(r_copy.get("description_hr") or "").strip()
                if d_val and is_text_untranslated_to_croatian(d_val):
                    r_copy["description_hr"] = translate_to_croatian(d_val)

            r_copy["last_updated_by"] = f"{script_name} | {run_id}"
            stamped_rows.append(r_copy)
        rows = stamped_rows
        if not rows:
            return []

    url = f"{SUPABASE_URL}/rest/v1/{table}?on_conflict={conflict_col}"
    try:
        r = session.post(url, headers=SB_HEADERS, json=rows, timeout=(3, 8))
        if r.status_code in (200, 201):
            res_json = r.json()
            if table == "catalog_items":
                _log_upserted_catalog_rows(res_json, script_name, run_id)
            return res_json
        if r.status_code == 400 and "last_updated_by" in str(r.text) and table == "catalog_items":
            rows = [{k: v for k, v in row.items() if k != "last_updated_by"} for row in rows]
            r_retry = session.post(url, headers=SB_HEADERS, json=rows, timeout=(3, 8))
            if r_retry.status_code in (200, 201):
                res_json = r_retry.json()
                _log_upserted_catalog_rows(res_json, script_name, run_id)
                return res_json
        print(
            f"[Supabase greška {table}] HTTP {r.status_code} (paket {len(rows)}): {r.text}",
            flush=True
        )
    except Exception as e:
        print(f"[Supabase iznimka {table}] {e}", flush=True)

    saved_rows = []
    for single in rows:
        try:
            r_one = session.post(url, headers=SB_HEADERS, json=[single], timeout=(3, 6))
            if r_one.status_code in (200, 201):
                one_json = r_one.json()
                if table == "catalog_items":
                    _log_upserted_catalog_rows(one_json, script_name, run_id)
                saved_rows.extend(one_json)
            else:
                ident = single.get("archive_id") or single.get("name") or single.get("id")
                title = single.get("title") or single.get("name") or ""
                tmdb = single.get("tmdb_id") or ""
                print(
                    f"  [ODBACEN ZAPIS {table}] title='{title}' | archive_id='{ident}' | tmdb_id={tmdb} | "
                    f"HTTP {r_one.status_code}: {r_one.text}",
                    flush=True
                )
        except Exception as e_one:
            print(f"  [IZNIMKA POJEDINACNOG ZAPISA {table}] {e_one}", flush=True)
    return saved_rows


def supabase_patch_row(table, row_id, payload):
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return
    script_name, run_id = get_active_script_context()
    before_row = None

    if table == "catalog_items":
        try:
            r_pre = session.get(
                f"{SUPABASE_URL}/rest/v1/catalog_items",
                headers=SB_HEADERS,
                params={
                    "select": "id,archive_id,tmdb_id,title,genres,is_valid,rating,popularity_score,original_language,production_countries",
                    "id": f"eq.{row_id}",
                    "limit": 1,
                },
                timeout=(3, 8),
            )
            if r_pre.status_code == 200:
                arr = r_pre.json() or []
                if arr:
                    before_row = arr[0]
        except Exception:
            pass

        # Zaštita kuriranih žanrova (18+, Ex-Yu, Disney, Božićni) od slučajnog pregažavanja općim skriptama
        if before_row and "genres" in payload and script_name not in (
            "categorize_adult_subcategories.py",
        ):
            old_g = list(before_row.get("genres") or [])
            protected_present = [g for g in old_g if str(g).lower() in CURATED_PROTECTED_GENRES]
            if protected_present:
                new_g = list(payload.get("genres") or [])
                merged_g = list(dict.fromkeys(protected_present + new_g))[:3]
                payload = dict(payload)
                payload["genres"] = merged_g

        payload = dict(payload)
        payload["last_updated_by"] = f"{script_name} | {run_id}"

    url = f"{SUPABASE_URL}/rest/v1/{table}?id=eq.{row_id}"
    for attempt in range(3):
        try:
            r = session.patch(url, headers=SB_HEADERS, json=payload, timeout=(4, 15))
            if r.status_code in (200, 204):
                if table == "catalog_items":
                    action_type = "UPDATE"
                    if "is_valid" in payload:
                        action_type = "DEACTIVATE" if payload["is_valid"] is False else "RESTORE"
                    record_catalog_audit(
                        action=action_type,
                        catalog_row_id=row_id,
                        archive_id=(before_row or {}).get("archive_id", ""),
                        tmdb_id=(before_row or {}).get("tmdb_id", 0),
                        title=(before_row or {}).get("title", ""),
                        before_state=before_row,
                        after_state=payload,
                    )
                return
            if r.status_code == 400 and "last_updated_by" in str(r.text) and "last_updated_by" in payload:
                payload = {k: v for k, v in payload.items() if k != "last_updated_by"}
                continue
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
            print(f"[Supabase PATCH greška {table} id={row_id}] {r.status_code}: {r.text}", flush=True)
            return
        except Exception as e:
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
            else:
                print(f"[Supabase PATCH iznimka] {e}", flush=True)


def supabase_deactivate_archive_id(archive_id):
    if not archive_id or not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return
    encoded_id = urllib.parse.quote(str(archive_id), safe="")
    url = f"{SUPABASE_URL}/rest/v1/catalog_items?archive_id=eq.{encoded_id}"
    try:
        session.patch(url, headers=SB_HEADERS, json={"is_valid": False}, timeout=(3, 6))
    except Exception:
        pass


def supabase_delete_author_movies(author_db_id):
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return
    url = f"{SUPABASE_URL}/rest/v1/author_movies?author_id=eq.{author_db_id}"
    try:
        session.delete(url, headers=SB_HEADERS, timeout=(3, 6))
    except Exception as e:
        print(f"[Supabase DELETE author_movies] {e}", flush=True)


_CATALOG_ALL_ROWS_CACHE = None


def fetch_existing_catalog_state(media_type_filter=None, force_refresh=False):
    global _CATALOG_ALL_ROWS_CACHE
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return set(), set(), set(), []

    if _CATALOG_ALL_ROWS_CACHE is None or force_refresh:
        all_rows = []
        # 1) Aktivni zapisi (is_valid=eq.true) — bez teških description_hr opisa za filmove/koncerte; episodes samo za serije
        for mtype, cols in [
            ("movie", "id,archive_id,tmdb_id,title,media_type,release_year,popularity_score,genres,stream_url,tmdb_runtime,archive_runtime,is_valid"),
            ("concert", "id,archive_id,tmdb_id,title,media_type,release_year,popularity_score,genres,stream_url,tmdb_runtime,archive_runtime,is_valid"),
            ("series", "id,archive_id,tmdb_id,title,media_type,release_year,popularity_score,genres,description_hr,stream_url,episodes,is_valid"),
        ]:
            offset = 0
            page_size = 400
            while True:
                headers = dict(SB_HEADERS)
                headers["Range"] = f"{offset}-{offset + page_size - 1}"
                query_url = (
                    f"{SUPABASE_URL}/rest/v1/catalog_items"
                    f"?select={cols}&media_type=eq.{mtype}&is_valid=eq.true&order=id.asc"
                )
                batch = None
                for attempt in range(3):
                    try:
                        r = session.get(query_url, headers=headers, timeout=(5, 20))
                        if r.status_code in (200, 206):
                            batch = r.json()
                            break
                        if r.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                            time.sleep(1.2 * (attempt + 1))
                    except Exception:
                        if attempt < 2:
                            time.sleep(1.2 * (attempt + 1))
                if not batch:
                    break
                all_rows.extend(batch)
                if len(batch) < page_size:
                    break
                offset += page_size

        # 2) Neaktivni zapisi (is_valid=eq.false) — ultra-lagani upit samo za archive_id i staging serije/crtiće
        offset = 0
        page_size = 1000
        while True:
            headers = dict(SB_HEADERS)
            headers["Range"] = f"{offset}-{offset + page_size - 1}"
            query_url = (
                f"{SUPABASE_URL}/rest/v1/catalog_items"
                f"?select=id,archive_id,tmdb_id,title,media_type,release_year,popularity_score,genres,stream_url,archive_runtime,is_valid"
                f"&is_valid=eq.false&order=id.asc"
            )
            try:
                r = session.get(query_url, headers=headers, timeout=(4, 12))
                if r.status_code not in (200, 206):
                    break
                batch = r.json()
                if not batch:
                    break
                all_rows.extend(batch)
                if len(batch) < page_size:
                    break
                offset += page_size
            except Exception:
                break

        _CATALOG_ALL_ROWS_CACHE = all_rows

    existing_archive_ids = set()
    seen_tmdb_ids = set()
    seen_title_years = set()
    filtered_rows = []

    for row in _CATALOG_ALL_ROWS_CACHE:
        ident = row.get("archive_id") or ""
        if ident:
            existing_archive_ids.add(ident)
        if not media_type_filter or row.get("media_type") == media_type_filter:
            filtered_rows.append(row)

    for row in filtered_rows:
        ident = row.get("archive_id") or ""
        if not row.get("is_valid", True):
            continue
        row_genres = [str(g).lower() for g in (row.get("genres") or [])]
        is_categorized_adult = any(g in ("18+ soft", "18+ hard") for g in row_genres)

        if (not is_categorized_adult and contains_hentai_or_adult(row.get("title"), row.get("description_hr"), ident)) or \
           contains_blocked_regional_or_arabic(row.get("title"), row.get("description_hr"), ident) or \
           PRO_WRESTLING_AND_PPV_RE.search(f"{row.get('title') or ''} {ident} {row.get('description_hr') or ''}"):
            supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
            continue

        tmdb_id = row.get("tmdb_id") or 0
        if tmdb_id > 0:
            seen_tmdb_ids.add(tmdb_id)
        norm_t = normalize_for_exact_title_compare(row.get("title") or "")
        if norm_t:
            seen_title_years.add((norm_t, row.get("release_year") or 0))

    return existing_archive_ids, seen_tmdb_ids, seen_title_years, filtered_rows


def is_ex_yu_content(orig_lang="", countries=None, *texts):
    blob = " ".join(str(t) for t in texts if t).lower()
    if re.search(
        r"(?i)(?:leon\s+profesionalac|l[eé]on:?\s+the\s+professional|pod\s+zelenim\s+zastavama|under\s+ten\s+flags|"
        r"the\s+she\s+beast|thor\s+i\s+amazonke|the\s+one\s+eyed\s+soldiers|samsonov\s+sin|the\s+magic\s+snowman|robin\s+hood)",
        blob,
    ):
        return False
    ol = (orig_lang or "").lower().strip()
    if ol in EX_YU_LANGUAGES:
        return True
    if ol and ol not in EX_YU_LANGUAGES and ol not in {"xx", "und"}:
        return False
    if countries:
        for c in countries:
            if str(c).upper() in EX_YU_COUNTRIES:
                return True
    return any(kw in blob for kw in EX_YU_KEYWORDS) or bool(re.search(r"(?i)^\s*profesionalac\b", blob))


def contains_hentai_or_adult(*texts, genre_ids=None):
    blob = " ".join(str(t) for t in texts if t).lower()
    if genre_ids and (set(genre_ids) & NON_ADULT_GENRE_OVERRIDE_IDS):
        if not re.search(r"\b(?:hentai|xxx|porn|porno|pornography|softcore|hardcore|nsfw|satanic\s+sluts|ultimate\s+sexual\s+massage|pianeta\s+eros|la putiza|putiza|jotos|maricones|chichifos|analife|puss bucket)\b", blob):
            return False
    return any(kw in blob for kw in HENTAI_AND_ADULT_KEYWORDS)


def contains_blocked_regional_or_arabic(*texts, orig_lang=""):
    if orig_lang and orig_lang.lower() in BLOCKED_ORIGINAL_LANGS:
        return True
    blob = " ".join(str(t) for t in texts if t)
    if ARABIC_OR_INDIC_SCRIPT_RE.search(blob):
        return True
    blob_lower = blob.lower()
    return any(re.search(rf"\b{re.escape(kw)}\b", blob_lower) for kw in BLOCKED_REGIONAL_AND_ARABIC_KEYWORDS)


_CONTAINER_INSPECT_CACHE = {}
_TMDB_FOREIGN_TITLES_CACHE = {}

HARDCODED_SUBS_RE = re.compile(
    r"(?i)(?:^|[\W_])(?:"
    r"subtitulado|sub[\s._-]*espa[nñ]ol|sub[\s._-]*esp|sub[\s._-]*lat|vostfr|"
    r"hardsub\w*|hard[\s._-]*sub\w*|napisy[\s._-]*pl|"
    r"sub[\s._-]*ita|sub[\s._-]*ger|sub[\s._-]*por|sub[\s._-]*fra|"
    r"embedded[\s._-]*subs?|burnt[\s._-]*in[\s._-]*subs?"
    r")(?:$|[\W_])"
)

FOREIGN_TRACK_NAME_RE = re.compile(
    r"(?i)(?:^|[\W_])(?:"
    r"portugu[eê]s|portuguese|espa[nñ]ol|spanish|castellano|latino|catal[aà]|catalan|"
    r"fran[cç]ais|french|truefrench|vf|vff|vfq|deutsch|german|italiano|italian|"
    r"русский|russian|dublado|doblado|lektor|ozvuchka|дубляж|polski|polish|t[uü]rk[cç]e|turkish"
    r")(?:$|[\W_])"
)

ENGLISH_OR_ORIG_TRACK_NAME_RE = re.compile(
    r"(?i)(?:^|[\W_])(?:eng|english|original|orig|hrv|hrvatski|srp|srpski|bos|bosanski|slv|slovenski)(?:$|[\W_])"
)


def get_tmdb_foreign_translations(tmdb_id, orig_lang="en", media_type="movie", extra_native_titles=None):
    """Dohvaća službene strane prijevode naslova s TMDB-a (za filmove i serije) radi otkrivanja neoznačenih sinkronizacija."""
    mid = int(tmdb_id or 0)
    if mid <= 0:
        return set()
    m_endpoint = "tv" if str(media_type or "").lower() in ("tv", "series") else "movie"
    cache_key = (m_endpoint, mid, (orig_lang or "").lower())
    with state_lock:
        cached = _TMDB_FOREIGN_TITLES_CACHE.get(cache_key)

    native_norms = set()
    for ext_t in (extra_native_titles or []):
        nt_ext = normalize_for_exact_title_compare(ext_t)
        if nt_ext:
            native_norms.add(nt_ext)

    if cached is not None:
        return {x for x in cached if x not in native_norms}

    data = safe_get(f"{TMDB_BASE}/{m_endpoint}/{mid}/translations", {"api_key": TMDB_API_KEY}, timeout=4)
    translations = (data or {}).get("translations") or []
    allowed_langs = {"en", "hr", "sr", "bs", "sl", "mk", "sh"}
    if orig_lang:
        allowed_langs.add(orig_lang.lower().strip())

    for tr in translations:
        iso_l = str(tr.get("iso_639_1") or "").lower().strip()
        if iso_l in allowed_langs:
            d_obj = tr.get("data") or {}
            t_val = (d_obj.get("title") or d_obj.get("name") or "").strip()
            nt = normalize_for_exact_title_compare(t_val)
            if nt:
                native_norms.add(nt)

    foreign_norms = set()
    for tr in translations:
        iso_l = str(tr.get("iso_639_1") or "").lower().strip()
        if not iso_l or iso_l in allowed_langs:
            continue
        d_obj = tr.get("data") or {}
        t_val = (d_obj.get("title") or d_obj.get("name") or "").strip()
        nt = normalize_for_exact_title_compare(t_val)
        if nt and len(nt) >= 7 and nt not in native_norms:
            foreign_norms.add(nt)

    with state_lock:
        if len(_TMDB_FOREIGN_TITLES_CACHE) > 8000:
            _TMDB_FOREIGN_TITLES_CACHE.clear()
        _TMDB_FOREIGN_TITLES_CACHE[cache_key] = foreign_norms
    return {x for x in foreign_norms if x not in native_norms}


def _text_matches_foreign_translation(text_blob, foreign_norms):
    if not text_blob or not foreign_norms:
        return False
    norm_blob = normalize_for_exact_title_compare(text_blob)
    if not norm_blob or len(norm_blob) < 7:
        return False
    for fn in foreign_norms:
        if len(fn) >= 8 and fn in norm_blob:
            return True
    return False


def _parse_mkv_container_bytes(raw_bytes):
    audio_count = 0
    video_count = 0
    langs = set()
    track_names = []
    titles = []

    for m in re.finditer(b"\xae", raw_bytes):
        pos = m.start()
        chunk = raw_bytes[pos:pos + 280]
        if b"\x83\x81\x01" in chunk or b"\x83\x01" in chunk:
            video_count += 1
        elif b"\x83\x81\x02" in chunk or b"\x83\x02" in chunk:
            audio_count += 1
            found_lang = None
            lm = re.search(b"\x22\xb5\x9c[\x82-\x88]([a-zA-Z]{2,3})", chunk)
            if lm:
                found_lang = lm.group(1).decode("ascii", errors="ignore").lower()
            if not found_lang:
                lm_ietf = re.search(b"\x22\xb5\x9d[\x82-\x8a]([a-zA-Z]{2,3})(?:-[a-zA-Z0-9]+)?", chunk)
                if lm_ietf:
                    found_lang = lm_ietf.group(1).decode("ascii", errors="ignore").lower()
            langs.add(found_lang or "und")

            nm = re.search(b"\x53\x6e([\x81-\xfe])", chunk)
            if nm:
                slen = nm.group(1)[0] & 0x7F
                s_start = nm.end()
                val_b = chunk[s_start:s_start + slen]
                if len(val_b) == slen:
                    tname = val_b.decode("utf-8", errors="ignore").strip()
                    if tname and len(tname) >= 2:
                        track_names.append(tname)

    for m in re.finditer(b"\x7b\xa9", raw_bytes):
        pos = m.end()
        if pos < len(raw_bytes):
            vint = raw_bytes[pos]
            if 0x83 <= vint <= 0xFE:
                slen = vint & 0x7F
                val_bytes = raw_bytes[pos + 1:pos + 1 + slen]
                if len(val_bytes) == slen and all(32 <= b < 127 or b >= 0xC2 for b in val_bytes):
                    titles.append(val_bytes.decode("utf-8", errors="ignore").strip())
            elif 0x40 <= vint <= 0x7F and pos + 1 < len(raw_bytes):
                slen = ((vint & 0x3F) << 8) | raw_bytes[pos + 1]
                if 3 <= slen <= 200:
                    val_bytes = raw_bytes[pos + 2:pos + 2 + slen]
                    if len(val_bytes) == slen and all(32 <= b < 127 or b >= 0xC2 for b in val_bytes):
                        titles.append(val_bytes.decode("utf-8", errors="ignore").strip())

    return {
        "audio_count": audio_count,
        "video_count": video_count,
        "langs": langs,
        "track_names": track_names,
        "titles": titles,
    }


def _parse_mp4_container_bytes(raw_bytes):
    audio_count = 0
    video_count = len(re.findall(b"hdlr.{8}vide", raw_bytes, flags=re.DOTALL))
    langs = set()
    track_names = []
    titles = []

    for m in re.finditer(b"hdlr.{8}soun", raw_bytes, flags=re.DOTALL):
        start = max(0, m.start() - 260)
        end = min(len(raw_bytes), m.end() + 64)
        window = raw_bytes[start:end]
        audio_count += 1

        tail_hdlr = raw_bytes[m.end():min(len(raw_bytes), m.end() + 48)]
        nm_m = re.match(b"([A-Za-z\xc0-\xff0-9 ._()\-]{3,40})\x00?", tail_hdlr)
        if nm_m:
            tname = nm_m.group(1).decode("utf-8", errors="ignore").strip()
            if tname and not re.match(r"^(?:SoundHandler|IsoMedia|GPAC|Core Media Audio)$", tname, re.I):
                track_names.append(tname)

        md = re.search(b"mdhd(.{20,32})", window, flags=re.DOTALL)
        if md:
            body = md.group(1)
            ver = body[0]
            lang_offset = 24 if ver == 1 else 12
            if len(body) >= lang_offset + 2:
                packed = struct.unpack(">H", body[lang_offset:lang_offset + 2])[0]
                c1 = ((packed >> 10) & 0x1F) + 0x60
                c2 = ((packed >> 5) & 0x1F) + 0x60
                c3 = (packed & 0x1F) + 0x60
                if 97 <= c1 <= 122 and 97 <= c2 <= 122 and 97 <= c3 <= 122:
                    langs.add(chr(c1) + chr(c2) + chr(c3))
                    continue
        langs.add("und")

    for atom_tag in (b"\xa9nam", b"\xa9cmt"):
        for m in re.finditer(atom_tag, raw_bytes):
            pos = m.end()
            window = raw_bytes[pos:pos + 260]
            dm = re.search(b"data\x00\x00\x00[\x01\x15]\x00\x00\x00\x00([^\x00-\x1f]{3,160})", window)
            if dm:
                titles.append(dm.group(1).decode("utf-8", errors="ignore").strip())

    return {
        "audio_count": audio_count,
        "video_count": video_count,
        "langs": langs,
        "track_names": track_names,
        "titles": titles,
    }


def _parse_avi_container_bytes(raw_bytes):
    video_count = len(re.findall(b"strh.{4}vids", raw_bytes, flags=re.DOTALL))
    audio_count = len(re.findall(b"strh.{4}auds", raw_bytes, flags=re.DOTALL))
    langs = {"und"} if audio_count > 0 else set()
    titles = []
    for tag in (b"INAM", b"ICMT", b"ILNG"):
        for m in re.finditer(tag + b"(.{4})", raw_bytes, flags=re.DOTALL):
            slen = struct.unpack("<I", m.group(1))[0]
            if 2 <= slen <= 200:
                val = raw_bytes[m.end():m.end() + slen].rstrip(b"\x00 ").decode("utf-8", errors="ignore").strip()
                if val:
                    titles.append(val)
    return {
        "audio_count": audio_count,
        "video_count": video_count,
        "langs": langs,
        "track_names": [],
        "titles": titles,
    }


def _find_mp4_mdat_moov_offset(head_bytes):
    """Ako veliki MP4 ima mdat na početku, izračunava točan byte-offset gdje počinje moov atom."""
    pos = 0
    limit = min(len(head_bytes), 4096)
    while pos + 8 <= limit:
        size32 = struct.unpack(">I", head_bytes[pos:pos + 4])[0]
        box_type = head_bytes[pos + 4:pos + 8]
        if size32 == 1 and pos + 16 <= limit:
            box_size = struct.unpack(">Q", head_bytes[pos + 8:pos + 16])[0]
        elif size32 >= 8:
            box_size = size32
        else:
            break
        if box_type == b"mdat" and box_size > 1_000_000:
            return pos + box_size
        pos += box_size
    return 0


def inspect_media_container_full(stream_url, http_session=None):
    """Adaptivno čitanje početka (HEAD) i kraja (TAIL) kontejnera za sve veličine datoteka (MP4, M4V, MOV, MKV, WebM, AVI)."""
    empty_res = {
        "audio_count": 0,
        "video_count": 0,
        "langs": set(),
        "track_names": [],
        "titles": [],
        "imdb_id": "",
        "file_size": 0,
    }
    if not stream_url or not str(stream_url).startswith("http"):
        return empty_res

    with state_lock:
        if stream_url in _CONTAINER_INSPECT_CACHE:
            return _CONTAINER_INSPECT_CACHE[stream_url]

    sess = http_session or session
    low = stream_url.lower().split("?")[0]
    chunks = []
    total_file_size = 0

    head_bytes = b""
    try:
        r_head = sess.get(
            stream_url,
            headers={"Range": "bytes=0-262143", "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            allow_redirects=True,
            timeout=(3.5, 8),
        )
        if r_head.status_code in (200, 206):
            ctype = (r_head.headers.get("Content-Type") or "").lower()
            if "text/html" not in ctype and r_head.content:
                head_bytes = r_head.content
                chunks.append(head_bytes)
                cr = r_head.headers.get("Content-Range") or ""
                if "/" in cr:
                    try:
                        total_file_size = int(cr.split("/")[-1].strip())
                    except Exception:
                        total_file_size = 0
                if total_file_size <= 0 and r_head.status_code == 200:
                    total_file_size = len(head_bytes)
    except Exception:
        pass

    if total_file_size > 4_000_000_000:
        extra_head_end = 524_287
        tail_window = 1_572_864
    else:
        extra_head_end = 262_143
        tail_window = 786_432

    if head_bytes and len(head_bytes) >= 262144 and extra_head_end > 262143 and (total_file_size == 0 or total_file_size > extra_head_end):
        try:
            r_head2 = sess.get(
                stream_url,
                headers={"Range": f"bytes=262144-{extra_head_end}", "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                allow_redirects=True,
                timeout=(3.5, 9),
            )
            if r_head2.status_code == 206 and r_head2.content:
                head_bytes = head_bytes + r_head2.content
                chunks[0] = head_bytes
        except Exception:
            pass

    if head_bytes and (total_file_size == 0 or total_file_size > len(head_bytes)):
        try:
            r_tail = sess.get(
                stream_url,
                headers={"Range": f"bytes=-{tail_window}", "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                allow_redirects=True,
                timeout=(4.0, 12),
            )
            if r_tail.status_code in (200, 206) and r_tail.content:
                ctype_t = (r_tail.headers.get("Content-Type") or "").lower()
                if "text/html" not in ctype_t:
                    chunks.append(r_tail.content)
        except Exception:
            pass

    if not chunks:
        return empty_res

    raw_bytes = b"\n".join(chunks)
    if low.endswith(".mkv") or low.endswith(".webm") or raw_bytes[:4] == b"\x1a\x45\xdf\xa3":
        parsed = _parse_mkv_container_bytes(raw_bytes)
    elif low.endswith(".avi") or raw_bytes[:4] == b"RIFF":
        parsed = _parse_avi_container_bytes(raw_bytes)
    else:
        parsed = _parse_mp4_container_bytes(raw_bytes)
        if parsed["audio_count"] == 0 and parsed["video_count"] == 0 and head_bytes:
            moov_offset = _find_mp4_mdat_moov_offset(head_bytes)
            if moov_offset > 0 and (total_file_size == 0 or moov_offset < total_file_size):
                try:
                    r_seek = sess.get(
                        stream_url,
                        headers={
                            "Range": f"bytes={moov_offset}-{moov_offset + 1_572_863}",
                            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                        },
                        allow_redirects=True,
                        timeout=(4.0, 12),
                    )
                    if r_seek.status_code in (200, 206) and r_seek.content:
                        raw_bytes = raw_bytes + b"\n" + r_seek.content
                        parsed = _parse_mp4_container_bytes(raw_bytes)
                except Exception:
                    pass

    imdb_m = re.search(b"\b(tt\d{7,8})\b", raw_bytes)
    imdb_id = imdb_m.group(1).decode("ascii", errors="ignore").lower() if imdb_m else ""

    res = {
        "audio_count": parsed["audio_count"],
        "video_count": parsed["video_count"],
        "langs": parsed["langs"],
        "track_names": parsed["track_names"],
        "titles": parsed["titles"],
        "imdb_id": imdb_id,
        "file_size": total_file_size,
    }
    with state_lock:
        if len(_CONTAINER_INSPECT_CACHE) > 8000:
            _CONTAINER_INSPECT_CACHE.clear()
        _CONTAINER_INSPECT_CACHE[stream_url] = res
    return res



def _sc_parse_mp4_mvhd_minutes(buf):
    if not buf:
        return 0
    idx = buf.find(b"mvhd")
    if idx < 0 or idx + 24 >= len(buf):
        return 0
    try:
        ver = buf[idx + 4]
        if ver == 0 and idx + 24 <= len(buf):
            ts, dur = struct.unpack(">II", buf[idx + 16:idx + 24])
            if ts > 0 and dur > 0:
                m = int(round((dur / float(ts)) / 60.0))
                if 1 <= m <= 600:
                    return m
        elif ver == 1 and idx + 36 <= len(buf):
            ts, dur = struct.unpack(">IQ", buf[idx + 24:idx + 36])
            if ts > 0 and dur > 0:
                m = int(round((dur / float(ts)) / 60.0))
                if 1 <= m <= 600:
                    return m
    except Exception:
        pass
    return 0


def _sc_parse_mkv_duration_minutes(buf):
    if not buf or b"\x1a\x45\xdf\xa3" not in buf[:64]:
        return 0
    try:
        ts_scale = 1000000
        ts_idx = buf.find(b"\x2a\xd7\xb1")
        if 0 <= ts_idx and ts_idx + 8 < len(buf):
            sz_b = buf[ts_idx + 3]
            if sz_b & 0x80:
                sz = sz_b & 0x7F
                if 1 <= sz <= 8 and ts_idx + 4 + sz <= len(buf):
                    val = int.from_bytes(buf[ts_idx + 4:ts_idx + 4 + sz], "big")
                    if val > 0:
                        ts_scale = val
        dur_idx = buf.find(b"\x44\x89")
        if 0 <= dur_idx and dur_idx + 7 < len(buf):
            sz_b = buf[dur_idx + 2]
            if sz_b == 0x84 and dur_idx + 7 <= len(buf):
                ticks = struct.unpack(">f", buf[dur_idx + 3:dur_idx + 7])[0]
                m = int(round(((ticks * ts_scale) / 1e9) / 60.0))
                if 1 <= m <= 600:
                    return m
            elif sz_b == 0x88 and dur_idx + 11 <= len(buf):
                ticks = struct.unpack(">d", buf[dur_idx + 3:dur_idx + 11])[0]
                m = int(round(((ticks * ts_scale) / 1e9) / 60.0))
                if 1 <= m <= 600:
                    return m
    except Exception:
        pass
    return 0


def read_stream_head_and_tail(stream_url, http_session=None):
    """Obavezno čitanje početka (HEAD 0-256KB) i kraja (TAIL zadnjih 512KB) kontejnera."""
    c_info = inspect_media_container_full(stream_url, http_session=http_session)
    f_size = int(c_info.get("file_size") or 0)
    c_info = dict(c_info)
    c_info["container_runtime_min"] = 0
    c_info["io_inconclusive"] = False
    c_info["confirmed_dead"] = False
    if not stream_url or not str(stream_url).startswith("http"):
        c_info["confirmed_dead"] = True
        return c_info

    sess = http_session or session
    try:
        r_head = sess.get(
            stream_url,
            headers={"Range": "bytes=0-262143"},
            allow_redirects=True,
            timeout=(6.0, 15.0),
        )
        if r_head.status_code in (200, 206):
            buf_h = r_head.content or b""
            if f_size <= 0:
                cr = r_head.headers.get("Content-Range") or ""
                if "/" in cr:
                    try:
                        f_size = int(cr.split("/")[-1].strip())
                        c_info["file_size"] = f_size
                    except Exception:
                        pass
            rt_h = _sc_parse_mp4_mvhd_minutes(buf_h) or _sc_parse_mkv_duration_minutes(buf_h)
            if rt_h > 0:
                c_info["container_runtime_min"] = rt_h
        elif r_head.status_code in (429, 500, 502, 503, 504):
            c_info["io_inconclusive"] = True
            return c_info
        elif r_head.status_code in (403, 404, 410, 451):
            c_info["confirmed_dead"] = True
            return c_info
    except Exception:
        if f_size <= 0:
            c_info["io_inconclusive"] = True
            return c_info

    if f_size > 524288 and c_info["container_runtime_min"] == 0:
        try:
            tail_start = max(0, f_size - 524288)
            r_tail = sess.get(
                stream_url,
                headers={"Range": f"bytes={tail_start}-{f_size - 1}"},
                allow_redirects=True,
                timeout=(6.0, 15.0),
            )
            if r_tail.status_code in (200, 206):
                buf_t = r_tail.content or b""
                rt_t = _sc_parse_mp4_mvhd_minutes(buf_t) or _sc_parse_mkv_duration_minutes(buf_t)
                if rt_t > 0:
                    c_info["container_runtime_min"] = rt_t
            elif r_tail.status_code in (429, 500, 502, 503, 504):
                c_info["io_inconclusive"] = True
        except Exception:
            pass

    return c_info


def inspect_stream_audio_tracks(stream_url):
    info = inspect_media_container_full(stream_url)
    return info["audio_count"], info["langs"]


def validate_media_container_and_authenticity(
    stream_url,
    media_type="movie",
    archive_md=None,
    identifier="",
    filename="",
    orig_lang="",
    tmdb_details=None,
    genre_ids=None,
    is_ex_yu=False,
):
    """Jedinstvena centralna provjera kontejnera i autentičnosti za sve niše (movie, animation, series, concert, adult, Ex-Yu)."""
    archive_md = archive_md if isinstance(archive_md, dict) else {}
    mtype = str(media_type or "movie").lower().strip()
    g_set = set(genre_ids or (tmdb_details or {}).get("genre_ids") or [])
    is_animated = (16 in g_set)

    c_info = None
    if stream_url and str(stream_url).startswith("http"):
        c_info = inspect_media_container_full(stream_url)
        # 1) Za SVE vrste sadržaja: ako je mala datoteka (<220 MB) i ima audio traku, a 0 video traka -> audio-only!
        f_sz = int(c_info.get("file_size") or 0)
        if c_info["audio_count"] > 0 and c_info["video_count"] == 0 and (0 < f_sz < 220_000_000):
            return False, "audio_only_container_no_video_track"

    # 2) Koncerti: ne blokiramo strane jezike/gradove u naslovima koncerata; provjera video trake je već obavljena gore
    if mtype == "concert":
        return True, "ok_concert"

    # 3) 18+ sadržaj: europska erotika ima izvorne strane jezike (fr/it/de/sv/es); dovoljno je da ima video traku
    if mtype == "adult":
        return True, "ok_adult"

    # 4) Ex-Yu filmovi i crtići: povlaštena niša (dopušta domaće naslove i domaće sinkronizacije crtića)
    if is_ex_yu or (orig_lang and orig_lang.lower() in EX_YU_LANGUAGES):
        return True, "ok_exyu"

    # 5) Filmovi, animirani filmovi, serije i crtane serije -> stroga jezična i kontejnerska validacija
    check_target = stream_url if (stream_url and str(stream_url).startswith("http")) else filename
    if is_foreign_dub_without_english(
        archive_md,
        identifier,
        check_target,
        orig_lang=orig_lang,
        tmdb_details=tmdb_details,
        media_type=("tv" if mtype == "series" else "movie"),
        force_strict_animation=is_animated,
    ):
        return False, "foreign_dub_or_translated_release"

    return True, "ok"


NATIVE_FULL_MOVIE_KEYWORDS_BY_LANG = {
    "it": {"film completo"},
    "pt": {"filme completo"},
    "es": {"pelicula completa", "película completa"},
    "fr": {"film complet"},
    "de": {"ganzer film"},
}


def has_foreign_explicit_dub_keyword(text_blob, orig_lang=""):
    low = str(text_blob or "").lower()
    if not low:
        return False
    native_allow = NATIVE_FULL_MOVIE_KEYWORDS_BY_LANG.get((orig_lang or "").strip().lower(), set())
    for kw in EXPLICIT_DUB_KEYWORDS:
        if kw in native_allow:
            continue
        if kw in low:
            return True
    return False


def is_foreign_dub_without_english(
    archive_md,
    identifier,
    filename="",
    orig_lang="",
    tmdb_details=None,
    media_type="movie",
    force_strict_animation=False,
):
    if orig_lang and orig_lang.lower() in EX_YU_LANGUAGES:
        return False

    rel_y_tmdb = extract_year_from_text((tmdb_details or {}).get("release_date") or "")
    arch_year = rel_y_tmdb or extract_year_from_text(f"{identifier} {archive_md.get('title') or ''} {archive_md.get('year') or ''} {filename}")
    if 1890 <= arch_year <= 1929:
        return False

    fn_base = os.path.basename(str(filename or ""))
    parts = [identifier, fn_base]
    for field in ["title", "language"]:
        val = archive_md.get(field)
        if isinstance(val, list):
            parts.extend(str(x) for x in val)
        elif val:
            parts.append(str(val))
    blob = urllib.parse.unquote(" ".join(parts)).lower()

    ex_yu_check_blob = blob + " " + urllib.parse.unquote(str(archive_md.get("description") or "")).lower()
    if EX_YU_DUB_ALLOW_RE.search(ex_yu_check_blob):
        return False

    file_id_blob = urllib.parse.unquote(f"{identifier} {fn_base}").lower()
    has_filename_eng_or_multi_tag = bool(
        re.search(r"(?i)(?:^|[\W_])(eng|english|dual|multi|2audio|3audio|orig|original)(?:$|[\W_])", file_id_blob)
    )

    allowed_iso = {"eng", "und", "zxx"} | EX_YU_ISO_639_2 | ISO_639_1_TO_2.get((orig_lang or "").lower(), set())
    container_confirmed_allowed = False
    container_titles = []
    container_track_names = []

    if filename and filename.startswith("http"):
        c_info = inspect_media_container_full(filename)
        f_sz2 = int(c_info.get("file_size") or 0)
        if c_info["audio_count"] > 0 and c_info["video_count"] == 0 and (0 < f_sz2 < 220_000_000):
            return True

        track_cnt = c_info["audio_count"]
        track_langs = c_info["langs"]
        container_titles = c_info.get("titles") or []
        container_track_names = c_info.get("track_names") or []

        if container_track_names:
            has_allowed_tname = any(ENGLISH_OR_ORIG_TRACK_NAME_RE.search(tn) for tn in container_track_names)
            has_foreign_tname = any(FOREIGN_TRACK_NAME_RE.search(tn) for tn in container_track_names)
            if has_foreign_tname and not has_allowed_tname:
                return True
            if has_allowed_tname:
                container_confirmed_allowed = True

        if track_cnt >= 2:
            if track_langs & (allowed_iso - {"und", "zxx"}):
                container_confirmed_allowed = True
                return False
            if has_filename_eng_or_multi_tag and (track_langs & {"und", "zxx"}):
                container_confirmed_allowed = True
                return False
            if track_langs and not (track_langs & {"und", "zxx"}):
                return True
        elif track_cnt == 1 and track_langs:
            single_lang = next(iter(track_langs))
            if single_lang not in ("und", "zxx"):
                if single_lang not in allowed_iso:
                    return True
                container_confirmed_allowed = True
                return False

    if has_filename_eng_or_multi_tag:
        return False

    if HARDCODED_SUBS_RE.search(file_id_blob) and not container_confirmed_allowed:
        return True

    if has_foreign_explicit_dub_keyword(blob, orig_lang):
        return True

    tmdb_mid = int((tmdb_details or {}).get("tmdb_id") or (tmdb_details or {}).get("id") or 0)
    g_ids_det = set((tmdb_details or {}).get("genre_ids") or [])
    is_anim_item = force_strict_animation or (16 in g_ids_det)

    # TMDB prijevod naslova provjeravamo SAMO za animaciju ili kada naziv datoteke ne sadrži izvorni/engleski naslov
    if tmdb_mid > 0 and (not container_confirmed_allowed or is_anim_item):
        native_candidates = [
            (tmdb_details or {}).get("orig_title") or "",
            (tmdb_details or {}).get("en_title") or "",
            (tmdb_details or {}).get("hr_title") or "",
            (tmdb_details or {}).get("original_name") or "",
            (tmdb_details or {}).get("name") or "",
        ]
        check_title_blob = urllib.parse.unquote(f"{identifier} {fn_base}")
        norm_check_blob = normalize_for_exact_title_compare(check_title_blob)
        has_native_in_blob = any(
            len(normalize_for_exact_title_compare(nt)) >= 4
            and normalize_for_exact_title_compare(nt) in norm_check_blob
            for nt in native_candidates if nt
        )
        if is_anim_item or not has_native_in_blob:
            foreign_norms = get_tmdb_foreign_translations(
                tmdb_mid, orig_lang or "en", media_type=media_type, extra_native_titles=native_candidates
            )
            if foreign_norms and not has_native_in_blob and _text_matches_foreign_translation(check_title_blob, foreign_norms):
                return True

    if orig_lang == "en" or is_anim_item:
        lang_field = archive_md.get("language")
        lang_list = lang_field if isinstance(lang_field, list) else ([lang_field] if lang_field else [])
        lang_tokens = {
            tok for item in lang_list for tok in re.split(r"[^a-zA-Zčćžšđãõáéíóúñàèìòù]+", str(item).lower()) if tok
        }
        if lang_tokens and not (lang_tokens & {"eng", "english", "hrv", "srp", "bos", "slv", "croatian", "serbian"}) and (lang_tokens & NON_ENGLISH_LANG_TOKENS):
            return True

        words = set(re.split(r"[^a-zA-Zčćžšđãõáéíóúñàèìòù]+", file_id_blob))
        if words & NON_ENGLISH_LANG_TOKENS:
            return True

    if has_filename_eng_or_multi_tag and container_confirmed_allowed:
        return False

    lang_field = archive_md.get("language")
    if isinstance(lang_field, list) and len(lang_field) >= 2 and container_confirmed_allowed:
        return False

    return False


def compute_aspect_tier(filename, width=0, height=0):
    if width > 0 and height > 0:
        if height < 540:
            return 0
        ratio = width / float(height)
        if ratio >= 1.55 and height >= 700:
            return 2
        if ratio < 1.48:
            return 0
        return 1

    lower = (filename or "").lower()
    if FULLSCREEN_4_3_TAG_RE.search(lower):
        return 0
    if WIDESCREEN_TAG_RE.search(lower):
        return 2
    return 1


def compute_true_quality_score(
    filename,
    size_mb=0.0,
    duration_mins=0,
    width=0,
    height=0,
    is_derivative=False,
    is_multi_audio=False,
):
    fname_lower = urllib.parse.unquote(str(filename or "")).lower()
    score = 0

    if fname_lower.endswith((".mp4", ".m4v")):
        score += 30 if not is_derivative else 22
    elif fname_lower.endswith(".mkv"):
        score += 12
    else:
        score += 4

    if is_multi_audio or re.search(r"(?i)(?:^|[\W_])(?:dual[\s._-]*audio|multi[\s._-]*audio|2audio|3audio|dual|multi)(?:$|[\W_])", fname_lower):
        score += 18

    if height > 0:
        if height >= 1000:
            score += 42
        elif height >= 700:
            score += 30
        elif height >= 540:
            score += 14
        else:
            score -= 10
    else:
        if re.search(r"\b(?:2160p|4k|1080p)\b", fname_lower):
            score += 22
        elif re.search(r"\b720p\b", fname_lower):
            score += 15
        elif re.search(r"\b(?:480p|360p|vhs|vhdrip|cam|ts)\b", fname_lower):
            score -= 8
        else:
            score += 8

    if re.search(r"\b(?:bluray|blu[\s._-]*ray|bdrip|brrip|web[\s._-]*dl|webdl|criterion|arrow|eureka|kino[\s._-]*lorber|remastered|restored)\b", fname_lower):
        score += 15
    elif re.search(r"\b(?:webrip|hdrip|yts|yify|rarbg)\b", fname_lower):
        score += 10

    if re.search(r"\b(?:vhs|vhdrip|tvrip|cam|hdcam|ts|telesync|telecine|screener)\b", fname_lower):
        score -= 25

    mb = float(size_mb or 0)
    if duration_mins > 0 and mb > 0:
        mb_per_min = mb / float(duration_mins)
        if 12.0 <= mb_per_min <= 65.0:
            score += 15
        elif 7.0 <= mb_per_min < 12.0:
            score += 8
        elif mb_per_min > 85.0:
            score -= 5
    elif 1200 <= mb <= 6500:
        score += 12
    elif 650 <= mb < 1200:
        score += 6

    return max(0, min(135, int(score)))


def pick_best_video_file(video_files):
    def sort_key(f):
        q_score = f.get("quality_score")
        if q_score is None:
            q_score = compute_true_quality_score(
                f.get("filename", ""),
                f.get("size_mb", 0),
                f.get("duration_mins", 0),
                f.get("width", 0),
                f.get("height", 0),
                f.get("is_derivative", False),
            )
        aspect_tier = f.get("aspect_tier", compute_aspect_tier(f.get("filename", ""), f.get("width", 0), f.get("height", 0)))
        return (-q_score, -aspect_tier, -float(f.get("size_mb") or 0))

    ordered = sorted(video_files, key=sort_key)
    for candidate in ordered:
        if verify_stream_url_playable(candidate["stream_url"]):
            return candidate
    return ordered[0]


def pick_best_mp4_alternative(video_files, exclude_url=""):
    mp4_candidates = [
        f for f in video_files
        if f.get("filename", "").lower().endswith((".mp4", ".m4v"))
        and f.get("stream_url") != exclude_url
    ]
    if not mp4_candidates:
        return None
    return pick_best_video_file(mp4_candidates)


def _resolve_time_machine_decade(rel_year):
    yr = int(rel_year or 0)
    if yr >= 1960:
        return "60-e"
    if yr >= 1950:
        return "50-e"
    if yr >= 1940:
        return "40-e"
    if yr >= 1930:
        return "30-e"
    return "Nijemi film"


def determine_primary_genres(
    genre_ids,
    companies,
    orig_title,
    hr_title,
    overview,
    hint_genre=None,
    orig_lang="",
    countries=None,
    rel_year=0,
    vote_average=0.0,
    has_backdrop=True,
    tmdb_id=0,
):
    company_blob = " ".join(str(c).lower() for c in companies)
    ex_yu_flag = (
        hint_genre in ("Ex-Yu filmovi", "Ex-Yu crtići")
        or is_ex_yu_content(orig_lang, countries, orig_title, hr_title, overview, company_blob)
    )

    title_check = f"{orig_title} {hr_title}"
    is_kids_animated = (
        16 in genre_ids
        or (
            KIDS_AND_ANIMATED_SERIES_RE.search(title_check)
            and not re.search(r"(?i)\bbarney\s+miller\b", title_check)
        )
        or (
            re.search(r"(?i)^heavy\s+metal(?:\s*2000)?\b", title_check.strip())
            and not re.search(r"(?i)\b(?:live|concert|festival|tour)\b", title_check)
        )
    )

    if is_kids_animated:
        if ex_yu_flag:
            return ["Animirani klasici", "Ex-Yu crtići"]
        is_disney_or_pixar = (
            not re.search(
                r"(?i)(?:studio\s+ghibli|blue\s+sky\s+studios|20th\s+century\s+(?:fox|studios)\s+animation|"
                r"dreamworks|illumination|aardman|laika|cartoon\s+saloon|sony\s+pictures\s+animation|warner\s+bros)",
                company_blob,
            )
            and bool(
                re.search(
                    r"(?i)(?:walt\s+disney\s+pictures|walt\s+disney\s+animation|walt\s+disney\s+feature\s+animation|"
                    r"walt\s+disney\s+productions|pixar|disneytoon|disney\s+television\s+animation|disney\s+channel)",
                    company_blob,
                )
            )
        )
        sub_genre = "Disney i Pixar klasici" if is_disney_or_pixar else "Animirani filmovi"
        return ["Animirani klasici", sub_genre]

    g_set = set(genre_ids or [])
    skip_scifi = (
        99 in g_set
        or (18 in g_set and 10749 in g_set and not (g_set & {28, 12, 27}))
        or (27 in g_set and (float(vote_average or 0.0) < 6.2 or not has_backdrop))
    )
    has_scifi = 878 in g_set and not skip_scifi

    mapped_ordered = []
    if ex_yu_flag:
        mapped_ordered.append("Ex-Yu filmovi")

    for gid in genre_ids:
        if gid == 878 and skip_scifi:
            continue
        g_name = TMDB_MOVIE_GENRE_MAP.get(gid)
        if g_name == "Akcija i avantura" and has_scifi:
            continue
        if g_name and g_name not in mapped_ordered:
            mapped_ordered.append(g_name)

    if hint_genre and not (hint_genre == "Akcija i avantura" and has_scifi) and hint_genre not in mapped_ordered:
        mapped_ordered.append(hint_genre)

    if not mapped_ordered and 10402 in g_set:
        mapped_ordered = ["Koncerti"]

    if not mapped_ordered:
        mapped_ordered = ["Drama"]

    christmas_blob = f"{orig_title} {hr_title}".lower()
    is_family_christmas = (
        27 not in g_set
        and "Horor" not in mapped_ordered
        and not re.search(r"(?i)\b(?:die\s+hard|umri\s+muški|violent\s+night|divlja\s+noć|free\s+birds|purani\s+u\s+bijegu|deadpool|spider-?man|chihiro|ted)\b", christmas_blob)
        and re.search(
            r"(?i)\b(?:božić|bozic|božićn[aieou]?|bozicn[aieou]?|christmas|xmas|santa\s+claus|santa\s+clause|santa\s+buddies|santa\s+paws|djed\s+mraz|djed\s+božićnjak|grinch|home\s+alone|sam\s+u\s+kući|polar\s+express|jingle\s+all\s+the\s+way|miracle\s+on\s+34th|christmas\s+carol|it'?s\s+a\s+wonderful\s+life|scrooge|scrooged|the\s+holiday|love\s+actually|white\s+christmas|holiday\s+inn|klaus|arthur\s+christmas|rudolph|frosty\s+the\s+snowman|legend\s+of\s+frosty|jack\s+frost|deck\s+the\s+halls|four\s+christmases|noelle|fred\s+claus|prancer|nutcracker|nightmare\s+before\s+christmas|predbožićna\s+noćna\s+mora)\b",
            christmas_blob,
        )
    )
    if is_family_christmas and "Božićni" not in mapped_ordered:
        mapped_ordered.insert(0, "Božićni")

    if int(tmdb_id or 0) in CURATED_POVIJESNI_TMDB_IDS and "Povijesni" not in mapped_ordered:
        mapped_ordered.insert(0, "Povijesni")

    yr = int(rel_year or 0)
    if 0 < yr <= 1969:
        decade_tag = _resolve_time_machine_decade(yr)
        is_significant_classic = (
            ex_yu_flag
            or (
                7.7 <= float(vote_average or 0.0) <= 9.2
                and has_backdrop
                and len(str(overview or "").strip()) > 120
            )
        )
        if is_significant_classic:
            return ["Vremeplov", decade_tag] + mapped_ordered[:2]
        return ["Vremeplov", decade_tag]

    return mapped_ordered[:3]


def parse_duration_minutes(raw_val):
    if raw_val is None:
        return 0
    if isinstance(raw_val, list):
        raw_val = raw_val[0] if raw_val else ""
    s = str(raw_val).strip().lower()
    if not s:
        return 0
    if ":" in s:
        parts = [p for p in s.split(":") if p.replace(".", "", 1).isdigit()]
        try:
            if len(parts) == 3:
                return int(round(float(parts[0]) * 60 + float(parts[1]) + float(parts[2]) / 60.0))
            if len(parts) == 2:
                return int(round(float(parts[0]) + float(parts[1]) / 60.0))
        except ValueError:
            return 0
    m_min = re.search(r"(\d+(?:\.\d+)?)\s*min", s)
    if m_min:
        return int(round(float(m_min.group(1))))
    try:
        num = float(re.sub(r"[^\d.]", "", s))
        return int(round(num / 60.0)) if num > 300 else int(round(num))
    except ValueError:
        return 0


def format_duration_text(mins):
    if mins <= 0:
        return ""
    if mins >= 60:
        return f"{mins // 60}h {mins % 60:02d}m"
    return f"{mins} min"


def normalize_for_exact_title_compare(raw_title):
    s = re.sub(r"\.(mp4|mkv|avi|ogv|mov)$", "", str(raw_title), flags=re.IGNORECASE)
    s = re.sub(r"(?i)^popcornarchive[-_]+", "", s)
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    s = s.replace("&", " and ")
    s = re.sub(r"\[[^\]]*\]", " ", s)
    s = VARIANT_TAG_RE.sub(" ", s)
    s = re.sub(r"[._]+", " ", s)
    s = re.sub(r"(?i)^(?:walt\s+disney(?:'s|\s+pictures|\s+presents)?|disney(?:'s)?|pixar(?:'s)?|dreamworks(?:'s)?|studio\s+ghibli)\s*[-:]?\s*", "", s)
    s = re.sub(r"[\(\[\{]\s*(19\d{2}|20\d{2})\s*[\)\]\}]", " ", s)
    s = RELEASE_TAG_PATTERN.sub(" ", s)
    s = re.sub(r"\b(19\d{2}|20\d{2})\b\s*$", " ", s)
    s = re.sub(r"[^\w\s]", " ", s.lower())
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"^(the|a|an)\s+", "", s).strip()
    return s


def _expand_title_candidates(norm_candidates):
    expanded = set(norm_candidates)
    for cand in list(norm_candidates):
        m_ep = re.match(
            r"^(star\s+wars|star\s+trek|indiana\s+jones|mission\s+impossible)\s+(?:episode\s+(?:i|ii|iii|iv|v|vi|vii|viii|ix|[1-9])\s+)?(.+)$",
            cand
        )
        if m_ep:
            sub = m_ep.group(2).strip()
            if len(sub) >= 6:
                expanded.add(sub)
    return expanded


def titles_match_flexibly(arch_norm, norm_candidates):
    if not arch_norm or not norm_candidates:
        return False
    if has_sequel_number_mismatch(norm_candidates, arch_norm):
        return False
    expanded_candidates = _expand_title_candidates(norm_candidates)
    if arch_norm in expanded_candidates:
        return True
    for cand in expanded_candidates:
        if len(cand) >= 4 and (arch_norm.startswith(cand + " ") or arch_norm.endswith(" " + cand)):
            if arch_norm.startswith(cand + " "):
                extra_suffix = arch_norm[len(cand):].strip()
            else:
                extra_suffix = arch_norm[:-len(cand)].strip()
            if NON_MOVIE_SUBTITLE_SUFFIX_RE.search(extra_suffix) and not NON_MOVIE_SUBTITLE_SUFFIX_RE.search(cand):
                continue
            return True
    return False


def extract_year_from_text(text):
    m = re.search(r"\b(19\d{2}|20\d{2})\b", str(text))
    return int(m.group(1)) if m else 0


def clean_filename_to_title(filename, fallback_to_stem=False):
    base = filename.rsplit("/", 1)[-1]
    name = re.sub(r"\.(mp4|mkv|avi|ogv|mov)$", "", base, flags=re.IGNORECASE)
    name = re.sub(r"(?i)^popcornarchive[-_]+", "", name)
    name = re.sub(r"([a-z])([A-Z])", r"\1 \2", name)

    paren_year = re.search(r"[\(\[]\s*[^)\]]*?\b(19\d{2}|20\d{2})\b[^)\]]*?[\)\]]", name)
    lead_year = re.match(r"^\s*(19\d{2}|20\d{2})(?=[\s\-_.:])", name)
    all_years = re.findall(r"\b(19\d{2}|20\d{2})\b", name)

    if paren_year:
        year = int(paren_year.group(1))
    elif lead_year:
        year = int(lead_year.group(1))
    elif all_years:
        year = int(all_years[-1])
    else:
        year = 0

    clean = re.sub(r"\[[^\]]*\]", " ", name)
    clean = re.sub(r"\(\([^)]*\)\)", " ", clean)
    clean = VARIANT_TAG_RE.sub(" ", clean)
    clean = re.sub(r"\s*[\(\[]\s*(?:[1-9]|copy|kopija)\s*[\)\]]\s*$", "", clean, flags=re.IGNORECASE)
    clean = re.sub(r"[._]+", " ", clean)

    if year:
        clean = re.sub(rf"[\(\[]\s*[^)\]]*?\b{year}\b[^)\]]*?[\)\]]", " ", clean)
        clean = re.sub(rf"^\s*\(?\b{year}\b\)?[\s\-_.:)]*(?:\d{{1,2}}[\s\-_.:)]+)?(?=[A-Za-zČĆŽŠĐ])", " ", clean)
        clean = re.sub(rf"(?<=\S)\s+\b{year}\b\s*$", " ", clean)

    clean = RELEASE_TAG_PATTERN.sub(" ", clean)
    clean = re.sub(r"\(\s*(?:cut|version|edition|b&w|bw|color|hd|sd)?\s*\)|\[\s*\]", " ", clean, flags=re.IGNORECASE)
    clean = re.sub(r"^\s*\d{1,3}\s*[\.\-\)\]]+\s*", "", clean)
    clean = re.sub(r"^\s*[12]\s+(?=[A-ZČĆŽŠĐ])", "", clean)
    clean = re.sub(r"\s+", " ", clean).strip(" -–—.")
    if not clean and fallback_to_stem:
        clean = re.sub(r"[._]+", " ", name).strip()
    return clean.strip(), year


def _extract_popcorn_shotlist_videos(md, meta_runtime, min_size_mb, allow_mkv):
    shotlist_raw = md.get("shotlist")
    if not shotlist_raw:
        return []

    if isinstance(shotlist_raw, (dict, list)):
        shotlist_blob = json.dumps(shotlist_raw)
    else:
        shotlist_blob = str(shotlist_raw)

    allowed_exts = (".mp4", ".m4v", ".mkv") if allow_mkv else (".mp4", ".m4v")
    dur_match = re.search(r'"duration"\s*:\s*(\d+(?:\.\d+)?)', shotlist_blob)
    shotlist_mins = parse_duration_minutes(dur_match.group(1)) if dur_match else 0
    resolved_mins = shotlist_mins or meta_runtime

    extracted = []
    seen_urls = set()
    for raw_url in re.findall(r'https?://archive\.org/download/[^"\s\\]+', shotlist_blob):
        clean_raw = raw_url.strip()
        if not clean_raw.lower().endswith(allowed_exts):
            continue
        if any(skip in clean_raw.lower() for skip in ["trailer", "sample", "teaser", "preview", "promo"]):
            continue

        after_dl = clean_raw.split("/download/", 1)[-1]
        if "/" not in after_dl:
            continue
        ref_ident, ref_path = after_dl.split("/", 1)
        unquoted_path = urllib.parse.unquote(ref_path)
        encoded_path = "/".join(urllib.parse.quote(p) for p in unquoted_path.split("/"))
        encoded_url = f"https://archive.org/download/{ref_ident}/{encoded_path}"

        if encoded_url in seen_urls:
            continue
        seen_urls.add(encoded_url)

        ref_fname = unquoted_path.rsplit("/", 1)[-1]
        est_size_mb = max(min_size_mb + 200, 1400 if "1080p" in ref_fname.lower() else 850)
        w = 1920 if "1080p" in ref_fname.lower() else (1280 if "720p" in ref_fname.lower() else 0)
        h = 1080 if "1080p" in ref_fname.lower() else (720 if "720p" in ref_fname.lower() else 0)
        is_deriv = ".ia.mp4" in ref_fname.lower()
        extracted.append({
            "filename": ref_fname,
            "size_mb": est_size_mb,
            "duration_mins": resolved_mins,
            "stream_url": encoded_url,
            "is_derivative": is_deriv,
            "width": w,
            "height": h,
            "aspect_ratio": 1.778 if w > 0 else 0.0,
            "aspect_tier": compute_aspect_tier(ref_fname, w, h),
            "quality_score": compute_true_quality_score(ref_fname, est_size_mb, resolved_mins, w, h, is_deriv),
        })

    return extracted


CONTAINER_JUNK_TITLE_RE = re.compile(
    r"(?i)^(?:(?:video|movie|film|output|final|encode|title|track|disc|disk|dvd|cd|part|pt|file|chapter|vts|segment|feature|main|rip|stream)[\s._-]*\d*|"
    r"vts[\s._-]*\d+[\s._-]*\d*|dvd[\s._-]*video|screen[\s._-]*recording.*|"
    r"handbrake.*|ffmpeg.*|lavf\d+.*|mkvmerge.*|gpac.*|iso\s*media.*|mp4.*|matroska.*|"
    r"untitled.*|unknown.*|default.*|eng|english|und|n/a|none|test|sample|temp|tmp|clip\d*|vid_?\d*|img_?\d*|mov_?\d*|"
    r"[0-9a-f]{12,}|[a-z0-9]{10,})$"
)


def probe_video_container_title(stream_url, http_session=None):
    c_info = inspect_media_container_full(stream_url, http_session=http_session)
    if c_info.get("imdb_id"):
        return c_info["imdb_id"], 0
    for cand in c_info.get("titles") or []:
        cand_clean = re.sub(r"[\x00-\x1f]+", " ", str(cand)).strip()
        if not cand_clean or len(cand_clean) < 3 or len(cand_clean) > 140:
            continue
        if re.match(r"^tt\d{7,8}$", cand_clean, re.I):
            return cand_clean.lower(), 0
        if CONTAINER_JUNK_TITLE_RE.match(cand_clean):
            continue
        cleaned, yr = clean_filename_to_title(cand_clean, fallback_to_stem=False)
        if cleaned and len(cleaned) >= 3 and not CONTAINER_JUNK_TITLE_RE.match(cleaned):
            return cleaned, yr
    return "", 0


def get_archive_item_details(identifier, min_size_mb=35, allow_mkv=True):
    meta = safe_get(f"https://archive.org/metadata/{identifier}", timeout=10, max_bytes=4_000_000)
    if meta is None:
        return [], {"_transient_error": True}
    if not meta or meta.get("is_dark") or meta.get("is_restricted"):
        return [], {}

    md = meta.get("metadata") or {}
    if str(md.get("access-restricted-item") or "").lower() == "true":
        return [], {}

    meta_runtime = parse_duration_minutes(md.get("runtime"))
    files = meta.get("files", [])
    videos = []

    allowed_exts = (".mp4", ".m4v", ".mkv") if allow_mkv else (".mp4", ".m4v")

    for f in files:
        fname = f.get("name", "")
        if not fname.lower().endswith(allowed_exts):
            continue
        if any(skip in fname.lower() for skip in ["trailer", "sample", "teaser", "preview", "bestof", "superfans", "promo"]):
            continue
        try:
            size_mb = int(f.get("size", 0)) / (1024 * 1024)
        except ValueError:
            size_mb = 0
        if size_mb < min_size_mb:
            continue

        try:
            width = int(float(f.get("width") or 0))
        except (ValueError, TypeError):
            width = 0
        try:
            height = int(float(f.get("height") or 0))
        except (ValueError, TypeError):
            height = 0
        aspect_ratio = round(width / float(height), 3) if (width > 0 and height > 0) else 0.0
        is_deriv = ".ia.mp4" in fname.lower() or f.get("source") == "derivative"

        file_mins = parse_duration_minutes(f.get("length")) or meta_runtime
        encoded_name = "/".join(urllib.parse.quote(p) for p in fname.split("/"))
        stream_url = f"https://archive.org/download/{identifier}/{encoded_name}"
        videos.append({
            "filename": fname,
            "size_mb": size_mb,
            "duration_mins": file_mins,
            "stream_url": stream_url,
            "is_derivative": is_deriv,
            "width": width,
            "height": height,
            "aspect_ratio": aspect_ratio,
            "aspect_tier": compute_aspect_tier(fname, width, height),
            "quality_score": compute_true_quality_score(fname, size_mb, file_mins, width, height, is_deriv),
        })

    popcorn_videos = _extract_popcorn_shotlist_videos(md, meta_runtime, min_size_mb, allow_mkv)
    if popcorn_videos:
        existing_urls = {v["stream_url"] for v in videos}
        for pv in popcorn_videos:
            if pv["stream_url"] not in existing_urls:
                videos.append(pv)

    return videos, md


def get_tmdb_movie_details(tmdb_id):
    if not tmdb_id:
        return None
    data = safe_get(
        f"{TMDB_BASE}/movie/{tmdb_id}",
        {"api_key": TMDB_API_KEY, "language": "hr-HR", "append_to_response": "credits"}
    )
    if not data:
        return None

    credits = data.get("credits") or {}
    directors = [
        c.get("name", "") for c in credits.get("crew", [])
        if c.get("job") == "Director" and c.get("name")
    ]
    all_crew = [
        c.get("name", "") for c in credits.get("crew", [])
        if c.get("name")
    ]
    cast = [
        c.get("name", "") for c in (credits.get("cast") or [])[:12]
        if c.get("name")
    ]
    genre_ids = [g.get("id") for g in (data.get("genres") or []) if g.get("id")]
    companies = [c.get("name", "") for c in (data.get("production_companies") or []) if c.get("name")]
    countries = [c.get("iso_3166_1", "") for c in (data.get("production_countries") or []) if c.get("iso_3166_1")]

    en_data = None
    orig_lang = str(data.get("original_language") or "").lower()
    orig_title = str(data.get("original_title") or data.get("title") or "").strip()
    hr_title = str(data.get("title") or orig_title).strip()
    en_title = orig_title

    has_non_latin = bool(NON_LATIN_TITLE_RE.search(hr_title))
    is_foreign_untranslated = (
        orig_lang not in ({"en"} | EX_YU_LANGUAGES)
        and hr_title.lower() == orig_title.lower()
    )

    if has_non_latin or is_foreign_untranslated:
        en_data = safe_get(f"{TMDB_BASE}/movie/{tmdb_id}", {"api_key": TMDB_API_KEY, "language": "en-US"})
        fetched_en_title = str((en_data or {}).get("title") or "").strip()
        if fetched_en_title and not NON_LATIN_TITLE_RE.search(fetched_en_title):
            en_title = fetched_en_title
            if NON_LATIN_TITLE_RE.search(orig_title):
                orig_title = fetched_en_title

        base_for_tr = (
            fetched_en_title
            if (fetched_en_title and not NON_LATIN_TITLE_RE.search(fetched_en_title))
            else hr_title
        )
        word_count = len([w for w in re.split(r"[\s:–—-]+", base_for_tr) if w])
        if has_non_latin or word_count >= 2:
            translated_title = translate_to_croatian(base_for_tr)
            if translated_title and not NON_LATIN_TITLE_RE.search(translated_title):
                hr_title = translated_title
            elif fetched_en_title and not NON_LATIN_TITLE_RE.search(fetched_en_title):
                hr_title = fetched_en_title
        if NON_LATIN_TITLE_RE.search(hr_title) and fetched_en_title and not NON_LATIN_TITLE_RE.search(fetched_en_title):
            hr_title = fetched_en_title

    overview = (data.get("overview") or "").strip()
    if not overview or is_text_untranslated_to_croatian(overview):
        if en_data is None:
            en_data = safe_get(f"{TMDB_BASE}/movie/{tmdb_id}", {"api_key": TMDB_API_KEY, "language": "en-US"})
        en_overview = ((en_data or {}).get("overview") or "").strip()
        src_overview = en_overview or overview
        if src_overview:
            overview = translate_to_croatian(src_overview)

    if not overview:
        parts = []
        rel_y = extract_year_from_text(data.get("release_date") or "")
        if rel_y:
            parts.append(f"Godina: {rel_y}.")
        if directors:
            parts.append(f"Redatelj: {', '.join(directors)}.")
        if cast:
            parts.append(f"Uloge: {', '.join(cast[:4])}.")
        overview = " ".join(parts)

    return {
        "tmdb_id": tmdb_id,
        "imdb_id": str(data.get("imdb_id") or "").strip().lower(),
        "runtime": int(data.get("runtime") or 0),
        "status": str(data.get("status") or ""),
        "release_date": str(data.get("release_date") or ""),
        "orig_title": orig_title,
        "hr_title": hr_title,
        "en_title": en_title,
        "original_language": orig_lang,
        "overview_hr": overview,
        "poster_path": data.get("poster_path") or "",
        "backdrop_path": data.get("backdrop_path") or "",
        "vote_average": float(data.get("vote_average") or 0.0),
        "vote_count": int(data.get("vote_count") or 0),
        "popularity": float(data.get("popularity") or 10.0),
        "directors": directors,
        "all_crew": all_crew,
        "cast": cast,
        "genre_ids": genre_ids,
        "companies": companies,
        "countries": countries,
        "adult": bool(data.get("adult", False))
    }


def is_future_release(release_date_str):
    if not release_date_str or len(release_date_str) < 10:
        return False
    try:
        rel_dt = datetime.strptime(release_date_str[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return rel_dt > datetime.now(timezone.utc)
    except ValueError:
        return False


def has_multiple_tmdb_versions(orig_title):
    res = safe_get(f"{TMDB_BASE}/search/movie", {"api_key": TMDB_API_KEY, "query": orig_title, "language": "en-US"})
    target_norm = normalize_for_exact_title_compare(orig_title)
    years = set()
    for r in (res or {}).get("results", []):
        if normalize_for_exact_title_compare(r.get("original_title") or r.get("title") or "") == target_norm:
            y = extract_year_from_text(r.get("release_date") or "")
            if y > 0:
                years.add(y)
    return len(years) > 1


def has_multiple_tmdb_tv_versions(orig_name):
    res = safe_get(f"{TMDB_BASE}/search/tv", {"api_key": TMDB_API_KEY, "query": orig_name, "language": "en-US"})
    target_norm = normalize_for_exact_title_compare(orig_name)
    years = set()
    for r in (res or {}).get("results", []):
        if normalize_for_exact_title_compare(r.get("original_name") or r.get("name") or "") == target_norm:
            y = extract_year_from_text(r.get("first_air_date") or "")
            if y > 0:
                years.add(y)
    return len(years) > 1


def credits_match_archive_metadata(archive_md, identifier, directors, cast):
    parts = [identifier]
    for field in ["title", "description", "creator", "subject"]:
        val = archive_md.get(field)
        if isinstance(val, list):
            parts.extend(str(x) for x in val)
        elif val:
            parts.append(str(val))
    blob = re.sub(r"[^\w\s]", " ", " ".join(parts).lower())
    blob_words = set(blob.split())

    for person in (directors + cast):
        tokens = [t for t in re.sub(r"[^\w\s]", " ", person.lower()).split() if len(t) >= 4]
        if tokens and tokens[-1] in blob_words:
            return True
    return False


def validate_movie_match(
    identifier,
    archive_md,
    archive_mins,
    tmdb_details,
    expected_titles,
    expected_year,
    require_credits=False,
    chosen_filename="",
    chosen_size_mb=0
):
    ident_lower = identifier.lower()
    if ident_lower.startswith(("youtube-", "yt-")):
        return False, "youtube_rip"

    raw_arch_title = archive_md.get("title") or ""
    if isinstance(raw_arch_title, list):
        raw_arch_title = raw_arch_title[0] if raw_arch_title else ""
    raw_arch_title = str(raw_arch_title)

    raw_arch_desc = archive_md.get("description") or ""
    if isinstance(raw_arch_desc, list):
        raw_arch_desc = " ".join(str(x) for x in raw_arch_desc)

    if MUSIC_CONCERT_SERIES_RE.search(f"{ident_lower} {raw_arch_title} {chosen_filename} {' '.join(expected_titles or [])}"):
        return False, "music_concert_series_belongs_to_concerts"

    if tmdb_details and tmdb_details.get("adult"):
        return False, "adult_flag"

    g_ids = set(tmdb_details.get("genre_ids") or []) if tmdb_details else set()
    if contains_hentai_or_adult(ident_lower, raw_arch_title, raw_arch_desc, *expected_titles, genre_ids=g_ids):
        return False, "hentai_or_adult_blocked"

    orig_lang = tmdb_details.get("original_language", "") if tmdb_details else ""
    if contains_blocked_regional_or_arabic(ident_lower, raw_arch_title, raw_arch_desc, *expected_titles, orig_lang=orig_lang):
        return False, "blocked_regional_or_arabic"

    if tmdb_details and not is_allowed_mainstream_production(tmdb_details):
        return False, "non_mainstream_country_or_obscure_title"

    if is_foreign_dub_without_english(archive_md, identifier, chosen_filename, orig_lang, tmdb_details=tmdb_details):
        return False, "foreign_dub_without_english"

    is_anim = 16 in g_ids
    is_doc = 99 in g_ids

    if tmdb_details and has_animation_live_action_mismatch(is_anim, archive_md, identifier, chosen_filename):
        return False, "animation_live_action_mismatch"

    full_wrestling_blob = f"{ident_lower} {raw_arch_title} {raw_arch_desc} {chosen_filename} {' '.join(expected_titles or [])}"
    if PRO_WRESTLING_AND_PPV_RE.search(full_wrestling_blob):
        return False, "pro_wrestling_ppv_blocked"

    title_and_id_meta = f"{ident_lower} {raw_arch_title.lower()} {chosen_filename.lower()}"
    if re.search(r"(?i)(?:roosterteeth-\d+|^20\d{2}[-_]\d{2}[-_]\d{2}[\s._-]+)", f"{identifier} {raw_arch_title} {chosen_filename}"):
        return False, "dated_review_or_commentary_upload"
    if not is_doc and any(kw in title_and_id_meta for kw in SPAM_OR_FAKE_KEYWORDS):
        return False, "spam_or_non_movie_keyword"

    if has_sequel_number_mismatch(expected_titles, identifier, raw_arch_title, chosen_filename):
        return False, "sequel_number_mismatch"

    tmdb_runtime = tmdb_details["runtime"] if tmdb_details else 0
    tmdb_status = tmdb_details["status"] if tmdb_details else ""
    tmdb_rel = tmdb_details["release_date"] if tmdb_details else ""

    if tmdb_status and tmdb_status != "Released":
        return False, f"unreleased_status ({tmdb_status})"

    if is_future_release(tmdb_rel):
        return False, f"future_release ({tmdb_rel})"

    tmdb_id_val = int(tmdb_details.get("tmdb_id") or 0) if tmdb_details else 0
    if tmdb_id_val in (438631, 693134) and DUNE_1984_MARKER_RE.search(
        f"{ident_lower} {raw_arch_title.lower()} {chosen_filename.lower()}"
    ):
        return False, "mismatched_modern_dune_1984_source"

    norm_candidates = {normalize_for_exact_title_compare(t) for t in expected_titles if t}
    norm_candidates.discard("")
    arch_norm_title = normalize_for_exact_title_compare(raw_arch_title or identifier)
    arch_norm_ident = normalize_for_exact_title_compare(identifier)

    if norm_candidates and (
        not titles_match_flexibly(arch_norm_title, norm_candidates)
        and not titles_match_flexibly(arch_norm_ident, norm_candidates)
    ):
        return False, f"title_mismatch ('{arch_norm_title}' != {list(norm_candidates)})"

    title_or_id_year = (
        extract_year_from_text(raw_arch_title)
        or extract_year_from_text(identifier)
        or extract_year_from_text(chosen_filename)
    )
    meta_year = extract_year_from_text(archive_md.get("year") or "")
    added_year = extract_year_from_text(archive_md.get("addeddate") or archive_md.get("publicdate") or "")
    arch_year = title_or_id_year or (meta_year if meta_year > 0 and meta_year != added_year else 0)

    if expected_year > 0 and arch_year > 0:
        max_diff = 0 if expected_year >= 2024 else 1
        if abs(arch_year - expected_year) > max_diff:
            return False, f"year_mismatch (archive={arch_year} vs tmdb={expected_year})"

    is_extended_cut = bool(EXTENDED_CUT_TAG_RE.search(f"{ident_lower} {raw_arch_title.lower()} {chosen_filename.lower()}"))

    if tmdb_runtime > 0:
        if archive_mins > 0:
            min_allowed = max(45, int(tmdb_runtime * (0.55 if is_extended_cut else 0.72)))
            max_multiplier = 2.45 if is_extended_cut else 1.45
            max_allowed = min(460, int(tmdb_runtime * max_multiplier))
            if archive_mins < min_allowed or archive_mins > max_allowed:
                return False, f"runtime_mismatch (archive={archive_mins}m vs tmdb={tmdb_runtime}m)"
        else:
            min_size_when_no_runtime = 90 if is_anim else 150
            if chosen_size_mb < min_size_when_no_runtime:
                return False, f"too_small_without_runtime ({chosen_size_mb:.0f}MB)"
    else:
        if archive_mins > 0 and (archive_mins < 45 or archive_mins > 275):
            return False, f"invalid_duration_no_tmdb_runtime ({archive_mins}m)"
        if archive_mins <= 0 and chosen_size_mb < 150:
            return False, f"too_small_no_runtime ({chosen_size_mb:.0f}MB)"

    year_confirmed = (expected_year > 0 and arch_year > 0 and abs(arch_year - expected_year) <= 1)
    must_check_credits = (require_credits and not year_confirmed) or (expected_year >= 2024)
    if must_check_credits and tmdb_details:
        if not credits_match_archive_metadata(
            archive_md, identifier, tmdb_details.get("directors", []), tmdb_details.get("cast", [])
        ):
            return False, "credits_not_verified_in_metadata"

    return True, "ok"

def _on_process_exit_flush():
    flush_audit_log(force=True)
    flush_run_history_journal()


atexit.register(_on_process_exit_flush)
