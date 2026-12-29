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
    PRO_WRESTLING_AND_PPV_RE,
    SB_HEADERS,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_API_KEY,
    TMDB_BASE,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    TMDB_MOVIE_GENRE_MAP,
    clean_filename_to_title,
    compute_aspect_tier,
    extract_year_from_text,
    get_archive_item_details,
    get_tmdb_movie_details,
    is_future_release,
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    pick_best_video_file,
    probe_video_container_title,
    session,
    supabase_upsert,
    translate_to_croatian,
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

MAX_MINE_DURATION_SECONDS = 48 * 60
TARGET_CANDIDATES_PER_RUN = 4500
MIN_MOVIE_YEAR = 1965
MAX_MOVIE_YEAR = 2026
MIN_HD_FILE_SIZE_MB = 380
MAX_HD_FILE_SIZE_MB = 8500
MIN_ITEM_SIZE_BYTES = 450_000_000
MAX_NESTED_FILES_PER_ITEM = 35
CHECKPOINT_ARCHIVE_ID = "checkpoint:adult_miner_monthly_v6"

SPECIFIC_ADULT_STUDIO_OR_SERIES_RE = re.compile(
    r"(?i)(?:\b(?:alpha[\s._-]*france|alphafrance|marc[\s._-]*dorcel|dorcel|"
    r"private[\s._-]*gold|private[\s._-]*media|private[\s._-]*film\w*|color[\s._-]*climax|"
    r"swedish[\s._-]*erotica|swedish[\s._-]*wildcats|swedish[\s._-]*classics|svensk[\s._-]*erotik\w*|"
    r"sechs[\s._-]*schwedinnen|svedsk\w*[\s._-]*erotik\w*|švedsk\w*[\s._-]*erotik\w*|šveđank\w*|svedjank\w*|"
    r"adult[\s._-]*vhs|adultvhs|vintage[\s._-]*porn|golden[\s._-]*age[\s._-]*porn|classic[\s._-]*xxx|"
    r"colmax|burdigala|mario[\s._-]*salieri|joe[\s._-]*d['’]?amato|lasse[\s._-]*braun|"
    r"g[eé]rard[\s._-]*kiko[iï]ne|francis[\s._-]*leroi|jean[\s._-]*rollin|"
    r"vivid[\s._-]*entertainment|brazzers|wicked[\s._-]*pictures|digital[\s._-]*playground|"
    r"naughty[\s._-]*america|reality[\s._-]*kings|evil[\s._-]*angel|bluebird[\s._-]*films|"
    r"new[\s._-]*sensations|vixen|tushy|blacked|deeper|jules[\s._-]*jordan|elegant[\s._-]*angel|"
    r"zero[\s._-]*tolerance|sweet[\s._-]*sinner|pure[\s._-]*taboo|girlfriends[\s._-]*films|"
    r"deep[\s._-]*throat|behind[\s._-]*the[\s._-]*green[\s._-]*door|"
    r"devil[\s._-]*in[\s._-]*miss[\s._-]*jones|insatiable|emmanuelle[\s._-]*in[\s._-]*america|"
    r"brigitte[\s._-]*lahaie|burd[\s._-]*tra[bn]baree|la[\s._-]*putiza|"
    r"ultimate[\s._-]*sexual[\s._-]*massage|arc[aá]njos[\s._-]*f[aá]licos|"
    r"bestials[\s._-]*in[\s._-]*celestial[\s._-]*rage|"
    r"teresa[\s._-]*orlowski|vto|magma[\s._-]*film|caballero[\s._-]*home[\s._-]*video|caballero[\s._-]*film\w*|vcx|alpha[\s._-]*blue|"
    r"marilyn[\s._-]*chambers|sekka|seka|john[\s._-]*holmes|ginger[\s._-]*lynn|"
    r"traci[\s._-]*lords|christy[\s._-]*canyon|amber[\s._-]*lynn|hyapatia[\s._-]*lee|"
    r"moana[\s._-]*pozzi|cicciolina|ilona[\s._-]*staller|rocco[\s._-]*siffredi|"
    r"taboo[\s._-]*[1-9ivx]*|talk[\s._-]*dirty[\s._-]*to[\s._-]*me)\b)"
)

HARDCORE_XXX_RE = re.compile(
    r"(?:\b(?:hardcore|hard[\s._-]*core|porno?|pornography|film[\s._-]*x|vietato[\s._-]*ai[\s._-]*minori|vm18|"
    r"blowjob|cumshot|gangbang|erotic[\s._-]*tales|bondage|bdsm|europorn|europe[\s._-]*porn|russian[\s._-]*institute)\b)|"
    + SPECIFIC_ADULT_STUDIO_OR_SERIES_RE.pattern.replace("(?i)", "", 1),
    re.IGNORECASE,
)

SOFT_EROTIC_MAINSTREAM_RE = re.compile(
    r"(?i)(?:\b(?:showgirls|basic[\s._-]*instinct|sirove[\s._-]*strasti|"
    r"9[\s½1/2]*weeks|nine[\s½1/2]*weeks|devet[\s._-]*i[\s._-]*pol[\s._-]*tjedana|"
    r"last[\s._-]*tango[\s._-]*in[\s._-]*paris|posljednji[\s._-]*tango|"
    r"emmanuelle|emanuela|caligula|kaligula|fifty[\s._-]*shades|pedeset[\s._-]*nijansi|"
    r"365[\s._-]*days|365[\s._-]*dana|belle[\s._-]*de[\s._-]*jour|ljepotica[\s._-]*dana|"
    r"sal[oò]|henry[\s&i]+june|realm[\s._-]*of[\s._-]*the[\s._-]*senses|carstvo[\s._-]*čula|"
    r"romance[\s._-]*x|anatomy[\s._-]*of[\s._-]*hell|jeune[\s&]+jolie|young[\s&]+beautiful|"
    r"below[\s._-]*her[\s._-]*mouth|room[\s._-]*in[\s._-]*rome|soba[\s._-]*u[\s._-]*rimu|"
    r"shortbus|brown[\s._-]*bunny|histoire[\s._-]*d['’]?o|story[\s._-]*of[\s._-]*o|priča[\s._-]*o[\s._-]*o|"
    r"lady[\s._-]*chatterley|ai[\s._-]*no[\s._-]*corrida|tinto[\s._-]*brass|"
    r"zalman[\s._-]*king|just[\s._-]*jaeckin|radley[\s._-]*metzger|jess[\s._-]*franco|"
    r"red[\s._-]*shoe[\s._-]*diaries|wild[\s._-]*orchid|divlja[\s._-]*orhideja|"
    r"body[\s._-]*heat|tjelesna[\s._-]*strast|unfaithful|nevjerna|eyes[\s._-]*wide[\s._-]*shut|oči[\s._-]*širom[\s._-]*zatvorene|"
    r"nymphomaniac|nimfomanka|blue[\s._-]*is[\s._-]*the[\s._-]*warmest|"
    r"mal[eè]na|y[\s._-]*tu[\s._-]*mam[aá][\s._-]*tambi[eé]n|the[\s._-]*dreamers|sanjari|"
    r"l['’]amant|ljubavnik|bitter[\s._-]*moon|gorki[\s._-]*mjesec|poison[\s._-]*ivy|"
    r"sliver|color[\s._-]*of[\s._-]*night|boja[\s._-]*noći|wild[\s._-]*things|divlja[\s._-]*igra|"
    r"flesh[\s._-]*gordon|sins[\s._-]*of[\s._-]*desire|bijou|hollywood[\s._-]*babylon|"
    r"vivamax|kekko[\s._-]*kamen|pinku|school[\s._-]*of[\s._-]*the[\s._-]*holy[\s._-]*beast)\b)"
)

BLOCKED_MALE_GAY_RE = re.compile(
    r"(?i)(?:\b(?:gay|gays|gej|gejevi|gejeva|homoseksual\w*|homosexual\w*|queer|lgbt\w*|all[\s._-]*male|"
    r"male[\s._-]*gay|men[\s._-]*on[\s._-]*men|man[\s._-]*on[\s._-]*man|boy[\s._-]*love|yaoi|bara|"
    r"twinks?|bareback\w*|naked[\s._-]*highway|hustler[\s._-]*white|new[\s._-]*york[\s._-]*city[\s._-]*inferno|hologram[\s._-]*1993|"
    r"christopher[\s._-]*rage|dream[\s._-]*boys[\s._-]*revue|female[\s._-]*impersonator\w*|drag[\s._-]*queen\w*|ženskih[\s._-]*imitatora|"
    r"bruce[\s._-]*labruce|tom[\s._-]*of[\s._-]*finland|bel[\s._-]*ami|corbin[\s._-]*fisher|"
    r"sean[\s._-]*cody|men\.com|cockyboys|lucas[\s._-]*entertainment|falcon[\s._-]*studios|"
    r"titan[\s._-]*men|raging[\s._-]*stallion|hot[\s._-]*house|kristen[\s._-]*bjorn|cazzo[\s._-]*film|"
    r"900[\s._-]*number[\s._-]*adult[\s._-]*wakeup|wakeup[\s._-]*service|d\.[\s._-]*d\.[\s._-]*teoli|"
    r"conseil[\s._-]*scientifique|emmanuelle[\s._-]*darles|emmanuelle[\s._-]*tognoli|patrick[\s._-]*provost|"
    r"banned[\s._-]*from[\s._-]*television|israels[\s._-]*bomb|radioactive[\s._-]*taboo|"
    r"a[\s._-]*nau[\s._-]*dos[\s._-]*loucos|terrorists[\s._-]*killers[\s._-]*and[\s._-]*middle[\s._-]*east|"
    r"bumfights|looking[\s._-]*for[\s._-]*an[\s._-]*angel|crowbar[\s._-]*crew|"
    r"sacanagens[\s._-]*bestiais|arcanjos[\s._-]*f[aá]licos|"
    r"merry[\s._-]*christmas,?\s*mr\.?\s*lawrence|srpski[\s._-]*film|trilogy[\s._-]*of[\s._-]*terror|"
    r"hard[\s._-]*core[\s._-]*logo|hotel[\s._-]*hell|cannibal[\s._-]*orgy|gangsta[\s._-]*rap|"
    r"todd[\s._-]*verow|bare_whore24|kodoku(?:[\s._-]*\d+)?|frank[\s._-]*moore|sfartinstitute|kusf[\s._-]*rampage|adobe[\s._-]*books|bobmadigan|porn[\s._-]*of[\s._-]*the[\s._-]*dead|blue[\s._-]*angel[\s._-]*cafe|japanese[\s._-]*joe[\s._-]*d[\'’]?amato)\b)"
)

TRUSTED_ADULT_COLLECTIONS = {
    "adultvhs",
    "mensmagazines_post70s",
    "vintage-erotica",
    "classic_adult_films",
    "stag_films",
    "exploitation_cinema",
    "grindhouse_trailers_and_movies",
}


def fetch_movie_ids_without_disabling():
    """Učitava postojeće ID-jeve filmova bez automatskog gašenja 18+ naslova."""
    existing_archive_ids = set()
    seen_tmdb_ids = set()
    seen_title_years = set()
    offset = 0
    page_size = 1000
    while True:
        headers = dict(SB_HEADERS)
        headers["Range"] = f"{offset}-{offset + page_size - 1}"
        url = (
            f"{SUPABASE_URL}/rest/v1/catalog_items"
            f"?select=archive_id,tmdb_id,title,release_year,is_valid"
            f"&media_type=eq.movie&order=id.asc"
        )
        try:
            r = session.get(url, headers=headers, timeout=(4, 15))
            if r.status_code not in (200, 206):
                break
            batch = r.json() or []
            if not batch:
                break
            for row in batch:
                ident = row.get("archive_id") or ""
                if ident:
                    existing_archive_ids.add(ident)
                if not row.get("is_valid", True):
                    continue
                mid = int(row.get("tmdb_id") or 0)
                if mid > 0:
                    seen_tmdb_ids.add(mid)
                nt = normalize_for_exact_title_compare(row.get("title") or "")
                if nt:
                    seen_title_years.add((nt, int(row.get("release_year") or 0)))
            if len(batch) < page_size:
                break
            offset += page_size
        except Exception:
            break
    return existing_archive_ids, seen_tmdb_ids, seen_title_years


def resolve_adult_genres(details, ident, arch_md, final_title):
    """Određuje podkategoriju ('18+ Soft' ili '18+ Hard') i dodaje sekundarni TMDB žanr za Soft filmove."""
    details = details if isinstance(details, dict) else {}
    arch_md = arch_md if isinstance(arch_md, dict) else {}
    g_ids = set(details.get("genre_ids") or [])
    desc = str(details.get("overview_hr") or "")
    arch_desc = str(arch_md.get("description") or "")
    arch_subj = str(arch_md.get("subject") or "")
    blob = f"{final_title} {details.get('orig_title', '')} {ident} {desc} {arch_desc} {arch_subj}"

    if SOFT_EROTIC_MAINSTREAM_RE.search(blob):
        primary_sub = "18+ Soft"
    elif HARDCORE_XXX_RE.search(f"{final_title} {details.get('orig_title', '')} {ident} {arch_subj}"):
        primary_sub = "18+ Hard"
    elif g_ids & {99, 53, 35, 9648, 10749}:
        primary_sub = "18+ Soft"
    else:
        primary_sub = "18+ Hard"

    genres = [primary_sub]
    if primary_sub == "18+ Soft":
        if 99 in g_ids:
            genres.append("Dokumentarni")
        for gid in details.get("genre_ids") or []:
            mapped = TMDB_MOVIE_GENRE_MAP.get(gid)
            if mapped and mapped not in genres:
                genres.append(mapped)
                break
    return genres


def build_monthly_windows():
    """Svi mjeseci uploada od 2026-12 unatrag do 2006-01."""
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
    '(collection:adultvhs OR collection:mensmagazines_post70s '
    'OR collection:opensource_movies OR collection:additional_collections_video '
    'OR collection:community_media OR collection:moviesandfilms '
    'OR collection:feature_films OR collection:feature_films_unsorted '
    'OR collection:dvdtray OR collection:dvdtray_inbox '
    'OR collection:vhsvault)'
)

ADULT_SIGNAL_FILTER = (
    '(collection:adultvhs OR XXX OR Porn OR Porno OR Erotica OR Erotic OR Softcore OR "Soft Core" '
    'OR "Adult Film" OR "Adult Movie" OR "Adult Video" OR "Erotic Thriller" OR "Playboy TV" OR "Playboy" '
    'OR "Alpha France" OR "Marc Dorcel" OR Dorcel OR "Mario Salieri" OR "Joe D\'Amato" OR "Lasse Braun" '
    'OR "Gerard Kikoine" OR "Francis Leroi" OR Colmax OR Burdigala OR "Film X" OR "Vintage French" OR "Vintage Italian" '
    'OR "Classic XXX" OR Emmanuelle OR Emanuelle OR Vivamax OR "Andrew Blake" OR "Zalman King" OR "Tinto Brass" '
    'OR "Russ Meyer" OR "Doris Wishman" OR "Radley Metzger" OR "Jean Rollin" OR "Jess Franco" OR "Gregory Dark" '
    'OR "Vivid Entertainment" OR "Private Media" OR Brazzers '
    'OR "Wicked Pictures" OR "Digital Playground" OR "Naughty America" OR "Reality Kings" '
    'OR "Evil Angel" OR Hustler OR "Bluebird Films" OR "New Sensations" OR "Vixen" OR "Tushy" '
    'OR "Blacked" OR "Jules Jordan" OR "Elegant Angel" OR "Zero Tolerance" '
    'OR "Adam & Eve" OR "Sweet Sinner" OR "Girlfriends Films" OR "Kink.com")'
)

IMDB_ID_RE = re.compile(r"\b(tt\d{7,8})\b", re.IGNORECASE)
PART_NUM_RE = re.compile(r"(?i)(?:^|[\s._(\[-])(?:part|pt|disc|disk|cd|side)[\s._-]*([1-9])\b")
NOISE_RE = re.compile(
    r"(?i)(?:\b(?:trailer|sample|teaser|cam|hdcam|camrip|ts|hdts|telesync|compilation|pmv|"
    r"hentai|ecchi|yaoi|yuri|bara|anime|cartoon|crtić|crtic|3d\s*sfm|mmd|vr\s*180|oculus|gearvr|"
    r"podcast|lecture|sermon|medjugorje|međugorj\w*|commentaire|ukazanj\w*|molitv\w*|propovijed\w*|"
    r"wrestling|ecw|wwc|fmw|wwe|wwf|nwa|tna|roh|stardom|randy\s+savage|abdullah|"
    r"frontline|48\s+hours|holocaust\s+myth|behind\s+the\s+scenes|making\s+of|"
    r"conseil\s+scientifique|brain\s+coordination|elipss|quanti\s+fridays|"
    r"openpublica|civicclerk|swagit|granicus|legistar|council|meeting|commission|hearing|ministry|church|"
    r"twitch|rumble|rewatchables|screenrecorder|othervideos|you-cut|untitled|qualifiers|tournament|major-v|major-iv|"
    r"betty[\s._-]*boop|crayon[\s._-]*shin|road[\s._-]*runner|wile[\s._-]*e[\s._-]*coyote|"
    r"vintage[\s._-]*commercials|news|cnn|fox[\s._-]*news|msnbc|cspan|"
    r"concert|koncert|symphony|philharmonic|gameplay|walkthrough|speedrun|adult[\s._-]*swim|"
    r"star[\s._-]*trek|transformers|dragonball|dragon[\s._-]*ball|pok[eé]mon|nalle[\s._-]*puh|winnie[\s._-]*the[\s._-]*pooh|"
    r"bamse|tchoupi|planet[\s._-]*earth|ucberkeley|itunesu|webcast|round[\s._-]*table|reggae|chillout|"
    r"numismastic|numismatic|allmychildren|ator\b|cormack|buried[\s._-]*alive|endgame[\s._-]*bronx|"
    r"roman[\s._-]*polanski|giuseppe[\s._-]*tornatore|pier[\s._-]*paolo[\s._-]*pasolini|last[\s._-]*emperor|"
    r"e\.?\s*michael[\s._-]*jones|jew[\s._-]*taboo|palestine[\s._-]*taboo|columbia[\s._-]*college|"
    r"flushyourmeds|scott[\s._-]*barry|modern[\s._-]*day[\s._-]*neanderthals|"
    r"hardcore[\s._-]*homecoming|ryuji[\s._-]*ito|king[\s._-]*of[\s._-]*hardcore|bjw|czw|deathmatch|"
    r"htvod|howard[\s._-]*stern|penthouse[\s._-]*pet[\s._-]*pageant|banned[\s._-]*from[\s._-]*television|"
    r"horv[aá]th[\s._-]*martin|deeper[\s._-]*dive|velociraptor|sendung|scobel|daddy[\s._-]*ofive|"
    r"gdc2013|mortal[\s._-]*kombat[\s._-]*full[\s._-]*score|48[\s._-]*hours|steeper[\s._-]*and[\s._-]*deeper|"
    r"metomic[\s._-]*action|gakuen[\s._-]*hell[\s._-]*cat|vhsm|dv[\s._-]*-s|talk[\s._-]*overview|"
    r"couteau[\s._-]*sous[\s._-]*la[\s._-]*gorge|ellery[\s._-]*queen|bold[\s._-]*caballero|"
    r"slamdunk|sakuragi|revilla[\s._-]*at[\s._-]*sotto|br[\s._-]*at[\s._-]*vs|xxxtentacion|"
    r"italian\s*\+|spanish\s*\+|german\s*\+|french\s*\+|doblado|dublado|lektor|"
    r"s\d{1,2}e\d{1,3}|\b\d{1,2}x\d{2}\b|episode\s*\d+|season\s*\d+)\b|[\u4e00-\u9fff\u0600-\u06FF]|"
    r"^(?:openpublica-|youtube-|yt-|civicclerk-|swagit-|cablecast-|legistar-|filmography-|ana\d{4,}))"
)
GENERIC_STEM_RE = re.compile(
    r"(?i)^(?:(?:img|vid|mov|dsc|dcim|title|dvd|disc|disk|cd|part|pt|file|track|chapter|vts|segment|feature|main|rip|stream|video|movie|film|output|final|encode|tape)[\s._-]*\d*|"
    r"vts[\s._-]*\d+[\s._-]*\d*|dvd[\s._-]*video|screen[\s._-]*recording.*|"
    r"original|m4v\d+|nveexport|[a-z]\d+[\s._-]*t\d+|\d+[\s._-]*\d+|"
    r"[0-9a-f]{12,}|[a-z0-9]{10,})$"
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


DEEP_ADULT_DISCOVERY_SLICES = [
    (
        "disguised_non_movies_xxx",
        f'mediatype:(data OR texts OR software OR opensource OR web) '
        f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
        f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO 15000000000] '
        f'AND {ADULT_SIGNAL_FILTER} '
        f'AND -identifier:openpublica* AND -subject:government AND -subject:news AND -subject:wrestling '
        f'AND -subject:gay AND -subject:"gay porn" AND -subject:"gay men" AND -subject:twink',
    ),
    (
        "uncollected_movies_xxx",
        f'mediatype:movies AND NOT {ALLOWED_COLLECTION_FILTER} '
        f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
        f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO 15000000000] '
        f'AND {ADULT_SIGNAL_FILTER} '
        f'AND -identifier:openpublica* AND -subject:government AND -subject:news AND -subject:wrestling '
        f'AND -subject:gay AND -subject:"gay porn" AND -subject:"gay men" AND -subject:twink',
    ),
    (
        "vintage_stars_and_directors",
        f'mediatype:(movies OR data OR texts OR software OR opensource OR web) '
        f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
        f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO 15000000000] '
        f'AND ("Brigitte Lahaie" OR "Marilyn Chambers" OR "Teresa Orlowski" OR "Moana Pozzi" '
        f'OR "Cicciolina" OR "Ginger Lynn" OR "Traci Lords" OR "Seka" OR "Tinto Brass" '
        f'OR "Just Jaeckin" OR "Radley Metzger" OR "Jess Franco" OR "Zalman King" '
        f'OR "Jean Rollin" OR "Vivamax" OR "Taboo 1980" OR "Taboo II" OR "Taboo III" '
        f'OR "Kay Parker" OR "Swedish Erotica" OR "Alpha France" OR "Andrew Blake" '
        f'OR "Russ Meyer" OR "Doris Wishman" OR "Sylvia Kristel" OR "Laura Gemser" '
        f'OR "Serena Grandi" OR "Edwige Fenech" OR "Shannon Tweed" OR "Julie Strain" '
        f'OR "Nina Hartley" OR "Christy Canyon" OR "Amber Lynn" OR "John Leslie" OR "Paul Thomas") '
        f'AND -identifier:openpublica* AND -subject:news AND -subject:wrestling '
        f'AND -subject:gay AND -subject:"gay porn" AND -subject:"gay men" AND -subject:twink',
    ),
]


def load_miner_checkpoint():
    try:
        r = _HTTP_SESSION.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            params={
                "select": "description_hr",
                "archive_id": f"eq.{CHECKPOINT_ARCHIVE_ID}",
                "limit": 1,
            },
            headers={
                "apikey": SUPABASE_SERVICE_KEY,
                **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
            },
            timeout=(5, 20),
        )
        if r.status_code == 200:
            rows = r.json() or []
            if rows and rows[0].get("description_hr"):
                data = json.loads(rows[0]["description_hr"])
                return {
                    "completed_months": list(data.get("completed_months") or []),
                    "mined_uploaders": list(data.get("mined_uploaders") or []),
                    "slice_pages": dict(data.get("slice_pages") or {}),
                }
    except Exception:
        pass
    return {"completed_months": [], "mined_uploaders": [], "slice_pages": {}}


def save_miner_checkpoint(state):
    try:
        supabase_upsert(
            "catalog_items",
            [{
                "archive_id": CHECKPOINT_ARCHIVE_ID,
                "tmdb_id": 0,
                "title": "Adult Miner Monthly Checkpoint v5",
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


def lookup_tmdb_adult_by_imdb(imdb_id):
    if not imdb_id:
        return None
    res = direct_json_get(
        f"{TMDB_BASE}/find/{imdb_id.lower()}",
        params={"api_key": TMDB_API_KEY, "external_source": "imdb_id", "language": "en-US"},
    )
    hits = (res or {}).get("movie_results") or []
    for h in hits:
        if h.get("adult") is True:
            return h
    return None


def search_tmdb_adult_movie(title_candidates, parsed_y):
    cand_norms = {normalize_for_exact_title_compare(c) for c in title_candidates if c}
    cand_norms.discard("")

    for q in title_candidates[:3]:
        params = {
            "api_key": TMDB_API_KEY,
            "query": q,
            "language": "en-US",
            "include_adult": "true",
        }
        if parsed_y > 0:
            params["year"] = parsed_y
        data = direct_json_get(f"{TMDB_BASE}/search/movie", params=params)
        results = (data or {}).get("results") or []
        if not results and parsed_y > 0:
            params.pop("year", None)
            data = direct_json_get(f"{TMDB_BASE}/search/movie", params=params)
            results = (data or {}).get("results") or []

        for hit in results[:8]:
            if hit.get("adult") is not True:
                continue
            if is_future_release(hit.get("release_date") or ""):
                continue
            h_orig = hit.get("original_title") or ""
            h_title = hit.get("title") or ""
            hy = extract_year_from_text(hit.get("release_date") or "")
            if parsed_y > 0 and hy > 0 and abs(hy - parsed_y) > 2:
                continue
            n1 = normalize_for_exact_title_compare(h_orig)
            n2 = normalize_for_exact_title_compare(h_title)
            if cand_norms and (n1 in cand_norms or n2 in cand_norms):
                return hit
    return None


def split_item_into_movie_clusters(videos):
    valid_sized = [
        v for v in videos
        if MIN_HD_FILE_SIZE_MB <= float(v.get("size_mb") or 0) <= MAX_HD_FILE_SIZE_MB
        and not NOISE_RE.search(str(v.get("filename") or ""))
        and not BLOCKED_MALE_GAY_RE.search(str(v.get("filename") or ""))
    ]
    if not valid_sized:
        return []

    clusters = {}
    for v in valid_sized:
        fn = unquote(str(v.get("filename") or ""))
        base = os.path.splitext(fn.rsplit("/", 1)[-1])[0]
        base_no_part = PART_NUM_RE.sub(" ", base)
        cleaned, yr = clean_filename_to_title(base_no_part, fallback_to_stem=False)
        norm_key = normalize_for_exact_title_compare(cleaned)
        if not norm_key or len(norm_key) < 3:
            norm_key = "__single_item__"
        clusters.setdefault(norm_key, []).append(v)

    result_clusters = []
    for norm_key, group_vids in clusters.items():
        part_matches = []
        for gv in group_vids:
            m = PART_NUM_RE.search(unquote(str(gv.get("filename") or "")))
            part_matches.append((int(m.group(1)) if m else 0, gv))

        has_part_gt1 = any(p >= 2 for p, _ in part_matches)
        has_part_1 = any(p == 1 for p, _ in part_matches)
        if has_part_gt1 and not has_part_1:
            continue
        if has_part_1:
            group_vids = [gv for p, gv in part_matches if p in (0, 1)]

        result_clusters.append((norm_key, group_vids))

    result_clusters.sort(
        key=lambda item: max(float(v.get("size_mb") or 0) for v in item[1]),
        reverse=True,
    )
    return result_clusters[:MAX_NESTED_FILES_PER_ITEM]


def extract_title_candidates_for_cluster(ident, doc, cluster_videos, arch_md, is_multi_movie_item):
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
    imdb_id = ""
    if not is_multi_movie_item:
        imdb_match = IMDB_ID_RE.search(meta_blob)
        imdb_id = imdb_match.group(1).lower() if imdb_match else ""

    title_candidates = []
    detected_year = 0

    sorted_vids = sorted(cluster_videos, key=lambda v: float(v.get("size_mb") or 0), reverse=True)
    for v in sorted_vids[:3]:
        fn = unquote(str(v.get("filename") or ""))
        for part in reversed([p for p in fn.split("/") if p]):
            stem = PART_NUM_RE.sub(" ", os.path.splitext(part)[0])
            if GENERIC_STEM_RE.match(stem.strip()):
                continue
            cleaned, y = clean_filename_to_title(stem, fallback_to_stem=False)
            if cleaned and len(cleaned) >= 2 and not GENERIC_STEM_RE.match(cleaned):
                if cleaned.lower() not in {t.lower() for t in title_candidates}:
                    title_candidates.append(cleaned)
                if not detected_year and y:
                    detected_year = y

    if not is_multi_movie_item or not title_candidates:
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

    if not detected_year and not is_multi_movie_item:
        detected_year = extract_year_from_text(str(arch_md.get("year") or doc.get("year") or ""))

    return imdb_id, title_candidates, detected_year


def is_verified_non_tmdb_xxx(ident, doc, arch_md, title_candidates, arch_rt, best_file):
    """Put B: Stroga provjera pravih cjelovečernjih XXX/erotskih filmova bez TMDB-a."""
    if arch_rt < 48 or arch_rt > 180:
        return False, ""

    candidate_title = title_candidates[0] if title_candidates else ""
    if not candidate_title or len(candidate_title) < 4 or GENERIC_STEM_RE.match(candidate_title):
        return False, ""

    letters_only = re.sub(r"[^a-zA-ZčćžšđČĆŽŠĐ]", "", candidate_title)
    if len(letters_only) < 4:
        return False, ""

    colls = arch_md.get("collection") or doc.get("collection") or []
    if isinstance(colls, str):
        colls = [colls]
    coll_set = {str(c).strip().lower() for c in colls}

    subj = str(arch_md.get("subject") or doc.get("subject") or "")
    desc = str(arch_md.get("description") or doc.get("description") or "")
    arch_title = str(arch_md.get("title") or doc.get("title") or "")
    fn = str(best_file.get("filename") or "")
    signal_blob = f"{ident} {arch_title} {candidate_title} {subj} {fn}"

    full_check_blob = f"{signal_blob} {desc[:600]}"
    if NOISE_RE.search(full_check_blob) or BLOCKED_MALE_GAY_RE.search(full_check_blob) or PRO_WRESTLING_AND_PPV_RE.search(full_check_blob):
        return False, ""

    file_and_title_blob = f"{candidate_title} {fn}"
    if NOISE_RE.search(file_and_title_blob) or BLOCKED_MALE_GAY_RE.search(file_and_title_blob) or PRO_WRESTLING_AND_PPV_RE.search(file_and_title_blob):
        return False, ""

    in_adult_collection = bool(coll_set & TRUSTED_ADULT_COLLECTIONS)
    has_file_or_title_signal = bool(SPECIFIC_ADULT_STUDIO_OR_SERIES_RE.search(file_and_title_blob)) or bool(SOFT_EROTIC_MAINSTREAM_RE.search(file_and_title_blob))
    has_item_signal = bool(SPECIFIC_ADULT_STUDIO_OR_SERIES_RE.search(signal_blob)) or bool(SOFT_EROTIC_MAINSTREAM_RE.search(signal_blob))

    if not in_adult_collection and not has_item_signal:
        return False, ""
    if not in_adult_collection and not has_file_or_title_signal:
        if arch_rt < 55:
            return False, ""

    return True, candidate_title


def choose_streamable_video_file(videos):
    mp4_vids = [v for v in videos if str(v.get("filename") or "").lower().endswith((".mp4", ".m4v"))]
    if mp4_vids:
        best_mp4 = pick_best_video_file(mp4_vids)
        if best_mp4:
            return best_mp4
    return pick_best_video_file(videos)


def collect_all_pages_for_query(q, max_pages, existing_archive_ids, candidate_docs, deadline_ts):
    total_found = 0
    finished_all = True
    for page in range(1, max_pages + 1):
        if time.monotonic() > deadline_ts:
            finished_all = False
            break
        data = direct_json_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": q,
                "fl[]": ["identifier", "title", "year", "downloads", "description", "subject", "uploader", "collection"],
                "sort[]": "publicdate asc",
                "rows": 100,
                "page": page,
                "output": "json",
            },
        )
        if data is None:
            finished_all = False
            break
        resp = data.get("response") or {}
        if page == 1:
            total_found = int(resp.get("numFound") or 0)
        docs = resp.get("docs") or []
        if not docs:
            break
        for doc in docs:
            ident = (doc.get("identifier") or "").strip()
            if not ident or ident in existing_archive_ids or ident in candidate_docs:
                continue
            if ident.lower().startswith(("openpublica-", "youtube-", "yt-")):
                mark_rejected(ident, doc.get("title") or ident, 0, existing_archive_ids)
                continue
            blob = f"{ident} {doc.get('title') or ''} {doc.get('subject') or ''} {str(doc.get('description') or '')[:500]}"
            if NOISE_RE.search(blob) or BLOCKED_MALE_GAY_RE.search(blob):
                mark_rejected(ident, doc.get("title") or ident, 0, existing_archive_ids)
                continue
            candidate_docs[ident] = doc
        if page * 100 >= total_found:
            break
    return total_found, finished_all


def mine_adult_hd_movies():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_MINE_DURATION_SECONDS
    print(
        "=== [ADULT 18+ MINER v6.2] Dubinski lov (disguised data/texts/software + neindeksirani movies + zvijezde/redatelji) ===",
        flush=True,
    )

    existing_archive_ids, seen_tmdb_ids, seen_title_years = fetch_movie_ids_without_disabling()
    existing_archive_ids.update({
        CHECKPOINT_ARCHIVE_ID,
        "checkpoint:adult_miner_monthly_v4",
        "checkpoint:adult_miner_monthly_v3",
        "checkpoint:adult_miner_monthly_v2",
        "checkpoint:adult_miner_monthly_v1",
    })

    checkpoint = load_miner_checkpoint()
    completed_months = set(checkpoint["completed_months"])
    mined_uploaders = set(checkpoint["mined_uploaders"])
    slice_pages = dict(checkpoint.get("slice_pages") or {})

    all_months = build_monthly_windows()
    pending_months = [w for w in all_months if w[0] not in completed_months]

    print(
        f"  Dovršeno mjeseci (2006–2026): {len(completed_months)}/{len(all_months)}.",
        flush=True,
    )

    candidate_docs = {}
    newly_completed_months = []

    if not pending_months:
        completed_months.clear()
        pending_months = all_months

    print("1a/3 Dubinski lov izvan standardnih kolekcija (data/texts/software + uncollected movies + vintage zvijezde)...", flush=True)
    for slice_name, sq in DEEP_ADULT_DISCOVERY_SLICES:
        if len(candidate_docs) >= TARGET_CANDIDATES_PER_RUN or time.monotonic() > deadline_ts - 600:
            break
        spg = int(slice_pages.get(slice_name) or 1)
        epg = spg + 5
        before_s = len(candidate_docs)
        s_total = 0
        next_spg = spg
        sort_mode = "publicdate desc" if spg == 1 else "downloads desc"
        for pg in range(spg, epg + 1):
            if len(candidate_docs) >= TARGET_CANDIDATES_PER_RUN or time.monotonic() > deadline_ts - 600:
                break
            sdata = direct_json_get(
                "https://archive.org/advancedsearch.php",
                params={
                    "q": sq,
                    "fl[]": ["identifier", "title", "year", "downloads", "description", "subject", "uploader"],
                    "sort[]": sort_mode,
                    "rows": 100,
                    "page": pg,
                    "output": "json",
                },
            )
            if not sdata:
                break
            sresp = sdata.get("response") or {}
            s_total = int(sresp.get("numFound") or 0)
            sdocs = sresp.get("docs") or []
            next_spg = pg + 1
            if not sdocs:
                next_spg = 1
                break
            for doc in sdocs:
                ident = (doc.get("identifier") or "").strip()
                if not ident or ident in existing_archive_ids or ident in candidate_docs:
                    continue
                if ident.lower().startswith(("openpublica-", "youtube-", "yt-")):
                    mark_rejected(ident, doc.get("title") or ident, 0, existing_archive_ids)
                    continue
                blob = f"{ident} {doc.get('title') or ''} {doc.get('subject') or ''} {str(doc.get('description') or '')[:500]}"
                if NOISE_RE.search(blob) or BLOCKED_MALE_GAY_RE.search(blob):
                    mark_rejected(ident, doc.get("title") or ident, 0, existing_archive_ids)
                    continue
                candidate_docs[ident] = doc
            if pg * 100 >= s_total or pg >= 100:
                next_spg = 1
                break
        slice_pages[slice_name] = next_spg
        print(
            f"  · Dubinski sloj '{slice_name}' (str. {spg}->{max(spg, next_spg - 1)} / ukupno {s_total}): "
            f"+{len(candidate_docs) - before_s} novih kandidata.",
            flush=True,
        )

    def adult_month_priority(w):
        ym = w[0]
        yr = int(ym[:4])
        if yr >= 2023:
            return (3, ym)
        if 2017 <= yr <= 2020:
            return (2, ym)
        return (1, ym)

    prioritized_months = sorted(pending_months, key=adult_month_priority, reverse=True)
    print("1b/3 Pametno skakanje kroz najbogatije mjesece u svim kategorijama (movies/data/texts/software)...", flush=True)
    for m_label, d_from, d_to in prioritized_months[:24]:
        if len(candidate_docs) >= TARGET_CANDIDATES_PER_RUN or time.monotonic() > deadline_ts - 600:
            break
        q = (
            f'mediatype:(movies OR data OR texts OR software OR opensource OR web) '
            f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
            f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO *] '
            f'AND publicdate:[{d_from} TO {d_to}] '
            f'AND {ADULT_SIGNAL_FILTER} '
            f'AND -identifier:openpublica* AND -subject:government AND -subject:news AND -subject:wrestling '
            f'AND -subject:gay AND -subject:"gay porn" AND -subject:"gay men" AND -subject:twink'
        )
        before_cnt = len(candidate_docs)
        num_found, finished_all = collect_all_pages_for_query(
            q,
            max_pages=100,
            existing_archive_ids=existing_archive_ids,
            candidate_docs=candidate_docs,
            deadline_ts=deadline_ts,
        )
        if finished_all:
            newly_completed_months.append(m_label)
        print(
            f"  · Mjesec {m_label}: indeksirano {num_found} stavki -> "
            f"+{len(candidate_docs) - before_cnt} novih kandidata (ukupno: {len(candidate_docs)}).",
            flush=True,
        )

    flush_rejected(force=True)
    cand_list = sorted(
        candidate_docs.values(),
        key=lambda d: float(d.get("downloads") or 0),
        reverse=True,
    )

    print(f"2/3 Dubinska inspekcija {len(cand_list)} kandidata...", flush=True)
    added_count = [0]
    discovered_uploaders = set()

    def inspect_adult_candidate(doc):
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

        item_meta_blob = f"{ident} {raw_title} {arch_md.get('subject', '')} {str(arch_md.get('description') or '')[:600]}"
        if NOISE_RE.search(item_meta_blob) or BLOCKED_MALE_GAY_RE.search(item_meta_blob) or PRO_WRESTLING_AND_PPV_RE.search(item_meta_blob):
            mark_rejected(ident, raw_title, 0, existing_archive_ids)
            return

        clusters = split_item_into_movie_clusters(videos)
        if not clusters:
            mark_rejected(ident, raw_title, 0, existing_archive_ids)
            return

        is_multi_movie_item = len(clusters) > 1
        saved_any_in_item = False

        for idx, (_, cluster_vids) in enumerate(clusters):
            if time.monotonic() > deadline_ts:
                break

            best = choose_streamable_video_file(cluster_vids)
            if not best or float(best.get("size_mb") or 0) > MAX_HD_FILE_SIZE_MB:
                continue

            arch_rt = int(best.get("duration_mins") or 0)
            size_mb_val = float(best.get("size_mb") or 0)
            if 0 < arch_rt < 35:
                continue
            # Osigurač kad Archive.org nije indeksirao trajanje (arch_rt == 0): dopusti samo datoteke >= 550 MB
            if arch_rt <= 0 and size_mb_val < 550.0:
                continue

            imdb_id, title_candidates, parsed_y = extract_title_candidates_for_cluster(
                ident, doc, cluster_vids, arch_md, is_multi_movie_item
            )
            if not imdb_id and not title_candidates:
                c_title, c_year = probe_video_container_title(best.get("stream_url") or "", _HTTP_SESSION)
                if c_title:
                    if re.match(r"^tt\d{7,8}$", c_title, re.I):
                        imdb_id = c_title.lower()
                    else:
                        title_candidates = [c_title]
                    if not parsed_y and c_year:
                        parsed_y = c_year
            if not imdb_id and not title_candidates:
                continue

            chosen_hit = lookup_tmdb_adult_by_imdb(imdb_id) if imdb_id else None
            if chosen_hit is None and title_candidates:
                chosen_hit = search_tmdb_adult_movie(title_candidates, parsed_y)

            mid = 0
            final_title = ""
            rel_year = parsed_y
            tmdb_rt = 0
            poster_url = ""
            backdrop_url = ""
            desc = ""
            raw_tmdb_overview = ""
            rating = 0.0
            resolved_genres = []
            source_tag = ""

            if chosen_hit is not None and chosen_hit.get("adult") is True:
                raw_tmdb_overview = str(chosen_hit.get("overview") or "")
                cand_mid = int(chosen_hit["id"])
                with mem_lock:
                    if cand_mid in seen_tmdb_ids:
                        continue
                details = get_tmdb_movie_details(cand_mid)
                if details and details.get("poster_path"):
                    tmdb_rt = int(details.get("runtime") or 0)
                    if tmdb_rt >= 55 and arch_rt > 0 and (arch_rt < int(tmdb_rt * 0.72) or arch_rt > int(tmdb_rt * 1.35)):
                        continue
                    mid = cand_mid
                    final_title = details.get("orig_title") or details.get("hr_title") or title_candidates[0]
                    rel_year = extract_year_from_text(details.get("release_date") or "") or parsed_y
                    poster_url = f"{TMDB_IMG_POSTER}{details['poster_path']}"
                    backdrop_url = f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details.get("backdrop_path") else ""
                    desc = details.get("overview_hr") or str(arch_md.get("description") or "")[:400]
                    rating = round(float(details.get("vote_average") or 0.0), 1)
                    resolved_genres = resolve_adult_genres(details, ident, arch_md, final_title)
                    source_tag = f"TMDB:{mid}"

            if not resolved_genres:
                ok_non_tmdb, clean_non_tmdb_title = is_verified_non_tmdb_xxx(
                    ident, doc, arch_md, title_candidates, arch_rt, best
                )
                if not ok_non_tmdb:
                    continue
                mid = 0
                final_title = clean_non_tmdb_title
                rel_year = parsed_y if MIN_MOVIE_YEAR <= parsed_y <= MAX_MOVIE_YEAR else 0
                poster_url = f"https://archive.org/services/img/{ident}"
                backdrop_url = ""
                raw_desc = str(arch_md.get("description") or doc.get("description") or "")
                raw_desc = re.sub(r"<[^>]+>", " ", raw_desc).strip()[:450]
                desc = translate_to_croatian(raw_desc) if raw_desc else ""
                rating = 0.0
                resolved_genres = (
                    ["18+ Soft"]
                    if SOFT_EROTIC_MAINSTREAM_RE.search(f"{final_title} {best['filename']} {desc}")
                    else ["18+ Hard"]
                )
                source_tag = f"ARCHIVE-XXX:{arch_rt}m"

            full_final_blob = f"{ident} {final_title} {desc} {raw_tmdb_overview} {arch_md.get('subject', '')} {best['filename']}"
            if NOISE_RE.search(full_final_blob) or BLOCKED_MALE_GAY_RE.search(full_final_blob) or PRO_WRESTLING_AND_PPV_RE.search(full_final_blob):
                continue

            if mid > 0 and (rel_year < MIN_MOVIE_YEAR or rel_year > MAX_MOVIE_YEAR):
                continue

            if not verify_stream_url_playable(best["stream_url"]):
                continue

            db_arch_id = ident if not is_multi_movie_item else f"{ident},f{idx + 1}"
            norm_t = normalize_for_exact_title_compare(final_title)
            ty_key = (norm_t, rel_year)
            is_mp4_only = best["filename"].lower().endswith((".mp4", ".m4v"))
            tier = max(best.get("aspect_tier", 1), compute_aspect_tier(f"{ident} {best['filename']}"))

            with mem_lock:
                if (
                    db_arch_id in existing_archive_ids
                    or (mid > 0 and mid in seen_tmdb_ids)
                    or (norm_t and ty_key in seen_title_years)
                ):
                    continue
                existing_archive_ids.add(db_arch_id)
                if mid > 0:
                    seen_tmdb_ids.add(mid)
                if norm_t:
                    seen_title_years.add(ty_key)
                upl = doc.get("uploader") or arch_md.get("uploader") or ""
                if isinstance(upl, list):
                    upl = upl[0]
                upl = str(upl).strip()
                if upl and upl not in mined_uploaders:
                    discovered_uploaders.add(upl)

            base_pop = 1500.0 if mid > 0 else 950.0
            pop_score = base_pop + (rel_year * 2) + (300.0 if tier == 2 else 0.0)

            rows = [{
                "archive_id": db_arch_id,
                "tmdb_id": mid,
                "title": final_title[:180],
                "media_type": "movie",
                "genres": resolved_genres,
                "release_year": rel_year,
                "rating": rating,
                "popularity_score": pop_score,
                "description_hr": desc,
                "poster_url": poster_url,
                "backdrop_url": backdrop_url,
                "stream_url": best["stream_url"],
                "is_featured": False,
                "is_valid": True,
                "tmdb_runtime": tmdb_rt,
                "archive_runtime": arch_rt,
            }]

            if not is_mp4_only:
                mp4_alt = pick_best_mp4_alternative(cluster_vids, exclude_url=best["stream_url"])
                if mp4_alt and mp4_alt.get("stream_url") and f"{db_arch_id},mp4" not in existing_archive_ids:
                    with mem_lock:
                        existing_archive_ids.add(f"{db_arch_id},mp4")
                    rows.append({
                        "archive_id": f"{db_arch_id},mp4",
                        "tmdb_id": mid,
                        "title": final_title[:180],
                        "media_type": "movie",
                        "genres": resolved_genres,
                        "release_year": rel_year,
                        "rating": rating,
                        "popularity_score": pop_score - 150.0,
                        "description_hr": desc,
                        "poster_url": poster_url,
                        "backdrop_url": backdrop_url,
                        "stream_url": mp4_alt["stream_url"],
                        "is_featured": False,
                        "is_valid": True,
                        "tmdb_runtime": tmdb_rt,
                        "archive_runtime": mp4_alt.get("duration_mins") or arch_rt,
                    })

            supabase_upsert("catalog_items", rows, "archive_id")
            saved_any_in_item = True
            with mem_lock:
                added_count[0] += 1
            nested_badge = f" [nested #{idx + 1}/{len(clusters)}]" if is_multi_movie_item else ""
            print(
                f"  + [{resolved_genres[0]} | {int(best['size_mb'])}MB | {source_tag}]{nested_badge} "
                f"{final_title} ({rel_year})",
                flush=True,
            )

        if not saved_any_in_item:
            mark_rejected(ident, raw_title, 0, existing_archive_ids)

    def run_candidate_pool(items_to_inspect):
        pool = ThreadPoolExecutor(max_workers=6)
        try:
            for start_i in range(0, len(items_to_inspect), 12):
                if time.monotonic() > deadline_ts:
                    break
                chunk = items_to_inspect[start_i:start_i + 12]
                futs = [pool.submit(inspect_adult_candidate, d) for d in chunk]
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
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    run_candidate_pool(cand_list)

    if discovered_uploaders and time.monotonic() < deadline_ts - 120:
        target_upls = list(discovered_uploaders)[:12]
        print(f"3/3 Praćenje profila {len(target_upls)} otkrivenih 18+ uploadera...", flush=True)
        uploader_docs = {}
        for upl in target_upls:
            mined_uploaders.add(upl)
            uq = (
                f'mediatype:(movies OR data OR texts OR software OR opensource OR web) AND uploader:"{upl}" '
                f'AND format:("MPEG4" OR "Matroska" OR "h.264") '
                f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO *]'
            )
            collect_all_pages_for_query(
                uq,
                max_pages=20,
                existing_archive_ids=existing_archive_ids,
                candidate_docs=uploader_docs,
                deadline_ts=deadline_ts,
            )
        if uploader_docs:
            run_candidate_pool(list(uploader_docs.values())[:600])

    flush_rejected(force=True)
    completed_months.update(newly_completed_months)
    save_miner_checkpoint({
        "completed_months": sorted(completed_months),
        "mined_uploaders": sorted(mined_uploaders)[-500:],
        "slice_pages": slice_pages,
    })

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [ADULT 18+ MINER v6.2] Završeno za {elapsed:.1f} min! "
        f"Dodano {added_count[0]} potvrđenih naslova ('18+ Soft' & '18+ Hard') | Mjeseci: {len(completed_months)}/{len(all_months)}. ===",
        flush=True,
    )


if __name__ == "__main__":
    mine_adult_hd_movies()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
