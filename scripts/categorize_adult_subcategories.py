import os
import re
import socket
import sys
import time
from urllib.parse import unquote

import requests
import requests.api

socket.setdefaulttimeout(12)

_ORIG_SESSION_REQUEST = requests.Session.request
_ORIG_API_REQUEST = requests.api.request


def _fast_timeout_request(self, method, url, *args, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (5, 20)
        return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)
    kwargs["timeout"] = (3, 6)
    return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)


def _fast_api_request(method, url, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (5, 20)
        return _ORIG_API_REQUEST(method, url, **kwargs)
    kwargs["timeout"] = (3, 6)
    return _ORIG_API_REQUEST(method, url, **kwargs)


requests.Session.request = _fast_timeout_request
requests.api.request = _fast_api_request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sync_common import (
    PRO_WRESTLING_AND_PPV_RE,
    SB_HEADERS,
    SUPABASE_URL,
    TMDB_MOVIE_GENRE_MAP,
    clean_filename_to_title,
    compute_aspect_tier,
    get_archive_item_details,
    get_tmdb_movie_details,
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    pick_best_video_file,
    probe_video_container_title,
    session as _sc_session,
    supabase_patch_row,
    supabase_upsert,
    translate_to_croatian,
    verify_stream_url_playable,
)


_FAST_SESSION = requests.Session()
_FAST_ADAPTER = requests.adapters.HTTPAdapter(pool_connections=16, pool_maxsize=16, max_retries=0)
_FAST_SESSION.mount("https://", _FAST_ADAPTER)
_FAST_SESSION.mount("http://", _FAST_ADAPTER)

MAX_RUN_DURATION_SECONDS = 12 * 60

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
    r"taboo[\s._-]*[1-9ivx]*|talk[\s._-]*dirty[\s._-]*to[\s._-]*me|"
    r"collections?[\s._-]*priv[eé]es?)\b)"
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
    r"femmes[\s._-]*de[\s._-]*sade|thundercrack|resurrection[\s._-]*of[\s._-]*eve|first[\s._-]*nudie[\s._-]*musical|"
    r"flesh[\s._-]*gordon|sins[\s._-]*of[\s._-]*desire|bijou|"
    r"vivamax|viva[\s._-]*max|vmx|vmax|playboy|penthouse|hustler[\s._-]*(?:video|magazine|white|taboo)|"
    r"kekko[\s._-]*kamen|pinku|naturist|"
    r"frivolous[\s._-]*lola|all[\s._-]*ladies[\s._-]*do[\s._-]*it|cos[iì][\s._-]*fan[\s._-]*tutte|"
    r"la[\s._-]*chiave|the[\s._-]*key|l['’]uomo[\s._-]*che[\s._-]*guarda|the[\s._-]*voyeur|"
    r"salon[\s._-]*kitty|paprika[\s._-]*1991|monella|cheeky|trasgredire|senso[\s._-]*45|fermo[\s._-]*posta|"
    r"bikini[\s._-]*bistro|madame[\s._-]*claude|una[\s._-]*rajita[\s._-]*para[\s._-]*dos|"
    r"lina[\s._-]*romay|erotikill|les[\s._-]*aval[eé]es|female[\s._-]*vampire|eugenie|"
    r"ilsa|wicked[\s._-]*warden|la[\s._-]*nuit[\s._-]*des[\s._-]*traqu[eé]es|fascination|"
    r"les[\s._-]*cauchemars[\s._-]*naissent|nightmares[\s._-]*come[\s._-]*at[\s._-]*night|"
    r"tout[\s._-]*le[\s._-]*monde[\s._-]*il[\s._-]*en[\s._-]*a[\s._-]*deux|"
    r"emanuelle|emmanuelle[\s._-]*around[\s._-]*the[\s._-]*world|ultimi[\s._-]*cannibali|"
    r"michel[\s._-]*lemoine|max[\s._-]*p[eé]cas|ody[\s._-]*fraga|john[\s._-]*leslie|"
    r"alexandra[\s._-]*stewart|henry[\s._-]*de[\s._-]*la[\s._-]*falaise|ken[\s._-]*browns|"
    r"carstvo[\s._-]*osjetila|in[\s._-]*the[\s._-]*realm[\s._-]*of[\s._-]*the[\s._-]*senses|"
    r"adult[\s._-]*movies?|sexploitation|softcore|erotic|erotica|"
    r"nuits[\s._-]*brulantes|toque[\s._-]*de[\s._-]*sedu[cç][aã]o)\b)"
)

BLOCKED_NOISE_RE = re.compile(
    r"(?i)(?:\b(?:hentai|ecchi|yaoi|yuri|bara|anime|cartoon|crtić|crtic|"
    r"gay|gays|gej|homoseksual\w*|homosexual\w*|all[\s._-]*male|male[\s._-]*gay|men[\s._-]*on[\s._-]*men|twinks?|bareback|"
    r"bel[\s._-]*ami|corbin[\s._-]*fisher|sean[\s._-]*cody|cockyboys|falcon[\s._-]*studios|titan[\s._-]*men|raging[\s._-]*stallion|"
    r"twitch|rumble|rewatchables|betty[\s._-]*boop|crayon[\s._-]*shin|road[\s._-]*runner|wile[\s._-]*e[\s._-]*coyote|"
    r"vintage[\s._-]*commercials|news|cnn|fox[\s._-]*news|msnbc|cspan|sermon|church|prayer|medjugorje|međugorj\w*|"
    r"concert|koncert|symphony|philharmonic|podcast|gameplay|walkthrough|speedrun|adult[\s._-]*swim|"
    r"star[\s._-]*trek|transformers|dragonball|dragon[\s._-]*ball|pok[eé]mon|nalle[\s._-]*puh|winnie[\s._-]*the[\s._-]*pooh|"
    r"bamse|tchoupi|planet[\s._-]*earth|ucberkeley|itunesu|webcast|round[\s._-]*table|reggae|chillout|"
    r"numismastic|numismatic|allmychildren|ator\b|cormack|buried[\s._-]*alive|endgame[\s._-]*bronx|"
    r"roman[\s._-]*polanski|giuseppe[\s._-]*tornatore|pier[\s._-]*paolo[\s._-]*pasolini|last[\s._-]*emperor|"
    r"900[\s._-]*number[\s._-]*adult[\s._-]*wakeup|wakeup[\s._-]*service|d\.[\s._-]*d\.[\s._-]*teoli|"
    r"conseil[\s._-]*scientifique|emmanuelle[\s._-]*darles|emmanuelle[\s._-]*tognoli|patrick[\s._-]*provost|"
    r"banned[\s._-]*from[\s._-]*television|israels[\s._-]*bomb|radioactive[\s._-]*taboo|"
    r"a[\s._-]*nau[\s._-]*dos[\s._-]*loucos|terrorists[\s._-]*killers[\s._-]*and[\s._-]*middle[\s._-]*east|"
    r"bumfights|looking[\s._-]*for[\s._-]*an[\s._-]*angel|crowbar[\s._-]*crew|"
    r"sacanagens[\s._-]*bestiais|arcanjos[\s._-]*f[aá]licos|todd[\s._-]*verow|bare_whore24|kodoku(?:[\s._-]*\d+)?|frank[\s._-]*moore|sfartinstitute|kusf[\s._-]*rampage|adobe[\s._-]*books|bobmadigan|porn[\s._-]*of[\s._-]*the[\s._-]*dead|blue[\s._-]*angel[\s._-]*cafe|japanese[\s._-]*joe[\s._-]*d[\'’]?amato|outrageous[\s._-]*beauty[\s._-]*revue|intimate[\s._-]*playing[\s._-]*workshop|hotsexjam|aroundthehouse-199|"
    r"e\.?\s*michael[\s._-]*jones|jew[\s._-]*taboo|palestine[\s._-]*taboo|columbia[\s._-]*college|"
    r"flushyourmeds|scott[\s._-]*barry|modern[\s._-]*day[\s._-]*neanderthals|"
    r"hardcore[\s._-]*homecoming|ryuji[\s._-]*ito|king[\s._-]*of[\s._-]*hardcore|bjw|czw|deathmatch|"
    r"htvod|howard[\s._-]*stern|penthouse[\s._-]*pet[\s._-]*pageant|banned[\s._-]*from[\s._-]*television|"
    r"slamdunk|sakuragi|revilla[\s._-]*at[\s._-]*sotto|br[\s._-]*at[\s._-]*vs|xxxtentacion|"
    r"horv[aá]th[\s._-]*martin|deeper[\s._-]*dive|velociraptor|sendung|scobel|joax-tv|wideshow11pm|whydts|endgame_bronx|prastankan|death-smiles-on-a-murderer|buio.-omega|endgame-das-letzte-spiel|two-and-a-half-men|jrs-ld-s|20261021_20261021_1937|mortal-kombat-1995-musicvideos|andrewzarianshow|unterkinderschandernaplaceforpaedophiles|hugh-ross-flood|american-messiah|daddy[\s._-]*ofive|"
    r"gdc2013|mortal[\s._-]*kombat[\s._-]*full[\s._-]*score|48[\s._-]*hours|steeper[\s._-]*and[\s._-]*deeper|"
    r"metomic[\s._-]*action|gakuen[\s._-]*hell[\s._-]*cat|vhsm|dv[\s._-]*-s|talk[\s._-]*overview|"
    r"couteau[\s._-]*sous[\s._-]*la[\s._-]*gorge|"
    r"italian\s*\+|spanish\s*\+|german\s*\+|french\s*\+|doblado|dublado|lektor|"
    r"s\d{1,2}e\d{1,3}|\b\d{1,2}x\d{2}\b|episode\s*\d+|season\s*\d+)\b|[\u4e00-\u9fff\u0600-\u06FF]|"
    r"^(?:openpublica-|youtube-|yt-|civicclerk-|swagit-|cablecast-|legistar-|ana(?:\d{4,}|[\s._-]*dig))|"
    r"\b(?:\d+\s+europe\s+porn|lolcats|picha\s+de\s+hitler|true\s+hollywood\s+story|pstar\s+ginger\s+lynn|fast\s+food\s+1989)\b)"
)

SOFT_GENRE_MARKERS_RE = re.compile(
    r"(?i)\b(?:triler|thriller|komedija|comedy|dokumentar|documentary|drama|romanti|romance|misterij|mystery)\b"
)

PART_NUM_RE = re.compile(r"(?i)(?:^|[\s._(\[-])(?:part|pt|disc|disk|cd|side)[\s._-]*([1-9])\b")
GENERIC_STEM_RE = re.compile(
    r"(?i)^(?:img|vid|mov|dsc|dcim|title|dvd[\s._-]*video|video|screen[\s._-]*recording|"
    r"original|m4v\d+|nveexport|[a-z]\d+[\s._-]*t\d+|\d+[\s._-]*\d+|"
    r"[0-9a-f]{12,}|[a-z0-9]{10,}|movie|film|output|final|encode|tape|track\s*\d+)$"
)

TARGETED_ADULT_QUERIES = [
    'mediatype:movies AND ("Alpha France" OR alpha-france OR alphafrance OR "Brigitte Lahaie") AND item_size:[350000000 TO *]',
    'mediatype:movies AND ("Swedish Erotica" OR "Swedish Wildcats" OR "Swedish Classics" OR "Sechs Schwedinnen" OR "Svensk erotik") AND item_size:[350000000 TO *]',
    'mediatype:movies AND ("Marc Dorcel" OR "Private Gold" OR "Color Climax" OR "Lasse Braun" OR "Mario Salieri" OR "Joe D\'Amato") AND item_size:[350000000 TO *]',
    'mediatype:movies AND collection:adultvhs AND (france OR french OR swedish OR italian OR german OR vintage) AND item_size:[450000000 TO *]',
]


def _paged_get(url_filter):
    rows = []
    offset = 0
    page_size = 1000
    select_cols = (
        "id,archive_id,tmdb_id,title,media_type,genres,release_year,rating,popularity_score,"
        "description_hr,poster_url,backdrop_url,stream_url,is_valid,tmdb_runtime,archive_runtime"
    )
    while True:
        headers = dict(SB_HEADERS)
        headers["Range"] = f"{offset}-{offset + page_size - 1}"
        url = f"{SUPABASE_URL}/rest/v1/catalog_items?select={select_cols}&{url_filter}&order=id.asc"
        r = _FAST_SESSION.get(url, headers=headers, timeout=(5, 20))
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


def fetch_fast_adult_rows():
    by_id = {}
    for row in _paged_get("media_type=eq.movie&is_valid=eq.true"):
        by_id[row["id"]] = row

    # Povuci SVE neaktivne zapise koji u genres imaju 18+ Soft, 18+ Hard ili 18+
    for g_tag in ('{"18+ Soft"}', '{"18+ Hard"}', '{"18+"}'):
        for row in _paged_get(f"media_type=eq.movie&is_valid=eq.false&genres=cs.{g_tag}"):
            by_id[row["id"]] = row

    disabled_or = (
        "or=("
        "archive_id.ilike.*alpha*france*,"
        "title.ilike.*alpha*france*,"
        "archive_id.ilike.*swedish*erotica*,"
        "title.ilike.*swedish*erotica*,"
        "archive_id.ilike.*schwedinnen*,"
        "archive_id.ilike.*dorcel*,"
        "archive_id.ilike.*private*gold*,"
        "archive_id.ilike.*color*climax*,"
        "archive_id.ilike.*adultvhs*,"
        "archive_id.ilike.*kekko*,"
        "archive_id.ilike.*vivamax*"
        ")"
    )
    for row in _paged_get(f"media_type=eq.movie&is_valid=eq.false&{disabled_or}"):
        by_id[row["id"]] = row

    return list(by_id.values())



NON_ADULT_GENRE_OVERRIDES = [
    (re.compile(r"(?i)\bmerry[\s._-]*christmas,?\s*mr\.?\s*lawrence\b"), ["Drama", "Ratni"]),
    (re.compile(r"(?i)\bsrpski[\s._-]*film\b"), ["Ex-Yu filmovi", "Krimi", "Horor"]),
    (re.compile(r"(?i)^inserts$"), ["Drama", "Komedija"]),
    (re.compile(r"(?i)\btrilogy[\s._-]*of[\s._-]*terror\b"), ["Horor", "Triler i misterija"]),
    (re.compile(r"(?i)\bhard[\s._-]*core[\s._-]*logo\b"), ["Drama", "Komedija"]),
    (re.compile(r"(?i)\bhotel[\s._-]*hell\b"), ["Akcija i avantura", "Horor"]),
    (re.compile(r"(?i)\bcannibal[\s._-]*orgy\b"), ["Horor"]),
    (re.compile(r"(?i)\bgangsta[\s._-]*rap:?\s*the[\s._-]*glockumentary\b"), ["Komedija"]),
    (re.compile(r"(?i)\bvieni[\s._-]*avanti[\s._-]*cretino\b"), ["Komedija"]),
    (re.compile(r"(?i)\bw[\s._-]*la[\s._-]*foca\b"), ["Komedija"]),
    (re.compile(r"(?i)\bzombies?'?[\s._-]*lake\b"), ["Horor"]),
    (re.compile(r"(?i)\bellery\s+queen'?s\s+penthouse\s+mystery\b"), ["Krimi", "Triler i misterija"]),
    (re.compile(r"(?i)\bthe\s+bold\s+caballero\b"), ["Vestern", "Akcija i avantura"]),
    (re.compile(r"(?i)\bspun\b"), ["Drama", "Krimi"]),
    (re.compile(r"(?i)\ba\s+time\s+to\s+die\b"), ["Akcija i avantura", "Triler i misterija"]),
    (re.compile(r"(?i)\btehran\s+taboo\b|\bteheran\s+tabu\b"), ["Animirani", "Drama"]),
    (re.compile(r"(?i)\bblue\s+is\s+the\s+warmest\s+colo\w*\b|\bla\s+vie\s+d['’]ad[eè]le\b"), ["Drama", "Romantični"]),
    (re.compile(r"(?i)\bborder[\s._-]*caballero\b"), ["Vestern", "Vremeplov", "30-e"]),
    (re.compile(r"(?i)^(?:the[\s._-]*)?hustler(?:\s*\(1961\))?$"), ["Drama", "Vremeplov", "60-e"]),
    (re.compile(r"(?i)\bodissea\b.*(?:1991|roncato)"), ["Komedija"]),
]


def get_non_adult_genre_override(title, arch_id):
    blob = f"{title} {arch_id}"
    for rx, target_genres in NON_ADULT_GENRE_OVERRIDES:
        if rx.search(title.strip()) or rx.search(blob):
            return list(target_genres)
    return None


def has_genuine_adult_signal(title, arch_id, desc, genres, tmdb_details=None):
    if get_non_adult_genre_override(title, arch_id) is not None:
        return False
    blob = f"{title} {arch_id} {desc}"
    if SPECIFIC_ADULT_STUDIO_OR_SERIES_RE.search(blob) or SOFT_EROTIC_MAINSTREAM_RE.search(blob):
        return True
    if tmdb_details and tmdb_details.get("adult") is True:
        return True
    if HARDCORE_XXX_RE.search(f"{title} {arch_id}"):
        return True
    return False


def classify_adult_subcat(title, arch_id, desc, genres, tmdb_details=None):
    blob = f"{title} {arch_id} {desc} {' '.join(genres)}"

    if SOFT_EROTIC_MAINSTREAM_RE.search(blob):
        return "18+ Soft", []

    if HARDCORE_XXX_RE.search(f"{title} {arch_id} {desc}"):
        return "18+ Hard", []

    if tmdb_details:
        g_ids = set(tmdb_details.get("genre_ids") or [])
        extra_genres = []
        if 99 in g_ids:
            extra_genres.append("Dokumentarni")
        for gid in tmdb_details.get("genre_ids") or []:
            mapped = TMDB_MOVIE_GENRE_MAP.get(gid)
            if mapped and mapped not in extra_genres:
                extra_genres.append(mapped)
                break
        if tmdb_details.get("adult") is True and not (g_ids & {99, 35}):
            return "18+ Hard", []
        if g_ids & {99, 53, 35, 9648, 10749}:
            return "18+ Soft", extra_genres

    if SOFT_GENRE_MARKERS_RE.search(" ".join(genres)):
        return "18+ Soft", []

    return "18+ Hard", []


def split_nested_videos_into_clusters(videos):
    valid_sized = [
        v for v in videos
        if 250 <= float(v.get("size_mb") or 0) <= 9500
        and not BLOCKED_NOISE_RE.search(str(v.get("filename") or ""))
    ]
    if not valid_sized:
        return []

    clusters = {}
    for v in valid_sized:
        fn = unquote(str(v.get("filename") or ""))
        base = os.path.splitext(fn.rsplit("/", 1)[-1])[0]
        base_no_part = PART_NUM_RE.sub(" ", base)
        cleaned, yr = clean_filename_to_title(base_no_part, fallback_to_stem=True)
        norm_key = normalize_for_exact_title_compare(cleaned)
        if not norm_key or len(norm_key) < 3:
            norm_key = "__single_item__"
        clusters.setdefault(norm_key, []).append(v)

    result = []
    for norm_key, grp in clusters.items():
        part_matches = []
        for gv in grp:
            m = PART_NUM_RE.search(unquote(str(gv.get("filename") or "")))
            part_matches.append((int(m.group(1)) if m else 0, gv))
        if any(p >= 2 for p, _ in part_matches) and not any(p == 1 for p, _ in part_matches):
            continue
        if any(p == 1 for p, _ in part_matches):
            grp = [gv for p, gv in part_matches if p in (0, 1)]
        result.append((norm_key, grp))

    result.sort(key=lambda x: max(float(v.get("size_mb") or 0) for v in x[1]), reverse=True)
    return result[:40]


def unpack_adult_archive_item(base_ident, existing_archive_ids, seen_title_years, item_hint_title="", deadline_ts=None):
    if deadline_ts and time.monotonic() > deadline_ts:
        return 0
    if BLOCKED_NOISE_RE.search(f"{base_ident} {item_hint_title}"):
        return 0

    videos, arch_md = get_archive_item_details(base_ident, min_size_mb=250, allow_mkv=True)
    if not videos:
        return 0

    raw_item_title = arch_md.get("title") or item_hint_title or base_ident
    if isinstance(raw_item_title, list):
        raw_item_title = raw_item_title[0]
    subj = str(arch_md.get("subject") or "")
    raw_desc = str(arch_md.get("description") or "")
    raw_desc_clean = re.sub(r"<[^>]+>", " ", raw_desc).strip()[:450]

    item_blob = f"{base_ident} {raw_item_title} {subj} {raw_desc_clean}"
    if BLOCKED_NOISE_RE.search(item_blob) or PRO_WRESTLING_AND_PPV_RE.search(item_blob):
        return 0

    # Sam paket mora imati jasan 18+ signal prije raspakiravanja!
    if not has_genuine_adult_signal(str(raw_item_title), base_ident, f"{subj} {raw_desc_clean}", []):
        return 0

    clusters = split_nested_videos_into_clusters(videos)
    if not clusters:
        return 0

    is_multi = len(clusters) > 1
    added_hard = 0
    added_soft = 0

    for idx, (_, cluster_vids) in enumerate(clusters):
        if deadline_ts and time.monotonic() > deadline_ts:
            break

        mp4_vids = [v for v in cluster_vids if str(v.get("filename") or "").lower().endswith((".mp4", ".m4v"))]
        best = pick_best_video_file(mp4_vids) if mp4_vids else pick_best_video_file(cluster_vids)
        if not best:
            continue

        arch_rt = int(best.get("duration_mins") or 0)
        if 0 < arch_rt < 42:
            continue

        fn_stem = PART_NUM_RE.sub(" ", os.path.splitext(os.path.basename(unquote(best["filename"])))[0]).strip()
        clean_t, parsed_y = clean_filename_to_title(fn_stem, fallback_to_stem=True)
        if not clean_t or len(clean_t) < 3 or GENERIC_STEM_RE.match(clean_t):
            c_title, c_year = probe_video_container_title(best["stream_url"], http_session=_FAST_SESSION)
            if c_title and len(c_title) >= 3 and not GENERIC_STEM_RE.match(c_title):
                clean_t = c_title
                if not parsed_y and c_year:
                    parsed_y = c_year
            else:
                if is_multi:
                    continue
                clean_t, parsed_y2 = clean_filename_to_title(str(raw_item_title), fallback_to_stem=True)
                if not parsed_y:
                    parsed_y = parsed_y2
        if not clean_t or len(clean_t) < 3:
            continue

        if BLOCKED_NOISE_RE.search(f"{clean_t} {best['filename']}"):
            continue

        db_arch_id = base_ident if not is_multi else f"{base_ident},f{idx + 1}"
        rel_year = parsed_y if 1965 <= parsed_y <= 2026 else 0
        norm_t = normalize_for_exact_title_compare(clean_t)
        ty_key = (norm_t, rel_year)

        if db_arch_id in existing_archive_ids or (norm_t and ty_key in seen_title_years):
            continue

        low_s = str(best["stream_url"]).lower()
        if not ("archive.org/download/" in low_s and low_s.endswith((".mp4", ".m4v"))):
            if not verify_stream_url_playable(best["stream_url"]):
                continue

        subcat, _ = classify_adult_subcat(clean_t, f"{base_ident} {best['filename']}", f"{subj} {raw_desc_clean}", [])
        desc_hr = translate_to_croatian(raw_desc_clean) if raw_desc_clean else ""
        tier = max(best.get("aspect_tier", 1), compute_aspect_tier(f"{base_ident} {best['filename']}"))
        pop_score = 1350.0 + (rel_year * 2) + (300.0 if tier == 2 else 0.0)
        poster_url = f"https://archive.org/services/img/{base_ident}"

        rows = [{
            "archive_id": db_arch_id,
            "tmdb_id": 0,
            "title": clean_t[:180],
            "media_type": "movie",
            "genres": [subcat],
            "release_year": rel_year,
            "rating": 0.0,
            "popularity_score": pop_score,
            "description_hr": desc_hr,
            "poster_url": poster_url,
            "backdrop_url": "",
            "stream_url": best["stream_url"],
            "is_featured": False,
            "is_valid": True,
            "tmdb_runtime": 0,
            "archive_runtime": arch_rt,
        }]

        if not best["filename"].lower().endswith((".mp4", ".m4v")):
            mp4_alt = pick_best_mp4_alternative(cluster_vids, exclude_url=best["stream_url"])
            if mp4_alt and mp4_alt.get("stream_url") and f"{db_arch_id},mp4" not in existing_archive_ids:
                existing_archive_ids.add(f"{db_arch_id},mp4")
                rows.append({
                    "archive_id": f"{db_arch_id},mp4",
                    "tmdb_id": 0,
                    "title": clean_t[:180],
                    "media_type": "movie",
                    "genres": [subcat],
                    "release_year": rel_year,
                    "rating": 0.0,
                    "popularity_score": pop_score - 150.0,
                    "description_hr": desc_hr,
                    "poster_url": poster_url,
                    "backdrop_url": "",
                    "stream_url": mp4_alt["stream_url"],
                    "is_featured": False,
                    "is_valid": True,
                    "tmdb_runtime": 0,
                    "archive_runtime": mp4_alt.get("duration_mins") or arch_rt,
                })

        supabase_upsert("catalog_items", rows, "archive_id")
        existing_archive_ids.add(db_arch_id)
        if norm_t:
            seen_title_years.add(ty_key)
        added += 1
        if subcat == "18+ Hard":
            added_hard += 1
        else:
            added_soft += 1
        nested_tag = f" [nested #{idx + 1}/{len(clusters)}]" if is_multi else ""
        print(
            f"  + [VRAĆENO {subcat} | {int(best['size_mb'])}MB]{nested_tag} {clean_t} ({rel_year}) [{base_ident}]",
            flush=True,
        )

    return added_hard, added_soft



ARCHIVE_HEALTH_PROBES = [
    "https://archive.org/advancedsearch.php?q=identifier:prelinger&fl[]=identifier&rows=1&output=json",
    "https://archive.org/metadata/night_of_the_living_dead",
    "https://archive.org/metadata/his_girl_friday",
]


def verify_archive_org_healthy():
    ok = 0
    for url in ARCHIVE_HEALTH_PROBES:
        try:
            r = _FAST_SESSION.get(url, headers={"User-Agent": "MediaStudioHealthCheck/1.0"}, timeout=(4, 6))
            if r.status_code == 200 and len(r.text or "") > 20:
                ok += 1
        except Exception:
            pass
    print(f"  [ARCHIVE.ORG HEALTH CHECK] Uspješnih probnih upita: {ok}/{len(ARCHIVE_HEALTH_PROBES)}", flush=True)
    return ok >= 2


def run_categorize_adult():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_RUN_DURATION_SECONDS
    import sync_common as _sc_mod
    _sc_mod.session = _FAST_SESSION
    print("=== [18+ REVIZIJA & OBNOVA v4.7] Strogo čišćenje uljeza + Alpha France / Šveđanke kolekcije ===", flush=True)
    archive_healthy = verify_archive_org_healthy()
    if not archive_healthy:
        print("  ⚠ Archive.org je trenutno nedostupan — izvodim samo brzo čišćenje baze bez mrežnih provjera.", flush=True)
    all_rows = fetch_fast_adult_rows()
    print(f"  Učitano {len(all_rows)} relevantnih zapisa iz Supabasea.", flush=True)

    existing_archive_ids = set()
    seen_title_years = set()
    nested_candidates_to_unpack = {}

    for r in all_rows:
        aid = str(r.get("archive_id") or "").strip()
        if aid:
            existing_archive_ids.add(aid)
        if r.get("is_valid") is True:
            nt = normalize_for_exact_title_compare(r.get("title") or "")
            if nt:
                seen_title_years.add((nt, int(r.get("release_year") or 0)))

    hard_cnt = 0
    soft_cnt = 0
    restored_direct = 0
    cleaned_non_adult = 0
    disabled_junk = 0
    tmdb_cache = {}

    for row in all_rows:
        if time.monotonic() > deadline_ts:
            print("  ⏱ Dostignut vremenski limit u fazi revizije baze, prelazim na završetak...", flush=True)
            break

        row_id = row["id"]
        title = str(row.get("title") or "")
        arch_id = str(row.get("archive_id") or "")
        desc = str(row.get("description_hr") or "")
        stream_url = str(row.get("stream_url") or "")
        genres = list(row.get("genres") or [])
        tmdb_id = int(row.get("tmdb_id") or 0)
        is_valid = bool(row.get("is_valid", True))

        if not arch_id or arch_id.startswith(("http", "checkpoint:", "tv_queue")):
            continue

        has_adult_tag = any(
            g.lower().startswith("18+") or "erotsk" in g.lower() or "erotic" in g.lower()
            for g in genres
        )
        is_specific_adult_studio = bool(
            SPECIFIC_ADULT_STUDIO_OR_SERIES_RE.search(f"{title} {arch_id}")
        )
        is_soft_erotic_classic = bool(
            SOFT_EROTIC_MAINSTREAM_RE.search(f"{title} {arch_id}")
        )

        # Za raspakiravanje prikupljamo SAMO potvrđene 18+ studije (nikad autorske filmografije!)
        is_author_pkg = (
            arch_id.lower().startswith("filmography-")
            or "complete-films" in arch_id.lower()
            or title.lower().startswith("filmography:")
        )
        if is_specific_adult_studio and not is_author_pkg:
            base_ident = arch_id.split(",")[0].strip()
            if base_ident and not BLOCKED_NOISE_RE.search(f"{base_ident} {title}"):
                nested_candidates_to_unpack[base_ident] = title

        is_explicit_xxx_in_horror = bool(
            re.search(r"(?i)\b(?:bathman[\s._-]*dal[\s._-]*pianeta[\s._-]*eros|ultimate[\s._-]*sexual[\s._-]*massage|satanic[\s._-]*sluts)\b", f"{title} {arch_id}")
        )
        if not has_adult_tag and not is_specific_adult_studio and not is_soft_erotic_classic and not is_explicit_xxx_in_horror:
            continue

        full_blob = f"{title} {arch_id} {desc} {' '.join(genres)}"

        # 0a. Sačuvaj kolekcije autora (nikad ih ne gasi, samo im skini 18+ oznaku ako je greškom dodana)
        is_author_collection_row = (
            arch_id.lower().startswith("filmography-")
            or title.lower().startswith("filmography:")
            or any(g.lower() == "autorski filmovi" for g in genres)
        )
        if is_author_collection_row:
            if has_adult_tag:
                clean_genres = [
                    g for g in genres
                    if not g.lower().startswith("18+") and "erotsk" not in g.lower() and "erotic" not in g.lower()
                ]
                if not clean_genres:
                    clean_genres = ["Autorski filmovi"]
                supabase_patch_row("catalog_items", row_id, {"genres": clean_genres})
                cleaned_non_adult += 1
                print(f"  🎬 Sačuvana kolekcija autora (skinut 18+): {title} -> {', '.join(clean_genres)}", flush=True)
            continue

        # 0b. Eksplicitni povratak regularnih filmova (uklj. Paprika 2006 anime tmdb_id=4977, ali NIKAD Tinto Brass 1991 Paprika!)
        rel_y_row = int(row.get("release_year") or 0)
        is_tinto_paprika = bool(re.search(r"(?i)(?:tinto[\s._-]*brass|1991|deborah[\s._-]*caprioglio)", f"{title} {arch_id} {desc}"))
        is_anime_paprika = (tmdb_id == 4977) or (
            not is_tinto_paprika
            and tmdb_id != 14357
            and re.match(r"(?i)^paprika\b", title.strip())
            and (rel_y_row >= 2005 or bool(re.search(r"(?i)(?:satoshi[\s._-]*kon|2006|anime)", f"{title} {arch_id} {desc}")))
        )
        if is_anime_paprika:
            if has_adult_tag or not is_valid:
                supabase_patch_row("catalog_items", row_id, {"genres": ["Animirani klasici", "Animirani filmovi"], "is_valid": True})
                cleaned_non_adult += 1
                print(f"  ↩ Vraćen anime Paprika (2006) u Animirane filmove: {title}", flush=True)
            continue

        override_genres = get_non_adult_genre_override(title, arch_id)
        if override_genres is not None:
            if has_adult_tag or not is_valid:
                patch_data = {"genres": override_genres}
                if not is_valid and stream_url.startswith("http"):
                    patch_data["is_valid"] = True
                supabase_patch_row("catalog_items", row_id, patch_data)
                cleaned_non_adult += 1
                print(f"  ↩ Vraćen u pripadajuće žanrove: {title} -> {', '.join(override_genres)}", flush=True)
            continue

        arch_rt = int(row.get("archive_runtime") or 0)
        tmdb_rt = int(row.get("tmdb_runtime") or 0)
        eff_rt = arch_rt if arch_rt > 0 else tmdb_rt
        resolved_real_rt = eff_rt

        # Osigurač za eff_rt == 0 kod aktivnih 18+ zapisa: provjeri stvarno trajanje i veličinu na Archive.org-u
        # kako bismo ugasili kratke spotove (4 min) bez brisanja pravih dugometražnih filmova kojima samo nedostaje tag trajanja
        if has_adult_tag and is_valid and eff_rt <= 0 and archive_healthy and stream_url.startswith("http"):
            base_id_chk = arch_id.split(",")[0].strip()
            if base_id_chk and not base_id_chk.startswith("http"):
                v_chk, _ = get_archive_item_details(base_id_chk, min_size_mb=1, allow_mkv=True)
                matched_chk = next((v for v in (v_chk or []) if v.get("stream_url") == stream_url), (v_chk[0] if v_chk else None))
                if matched_chk:
                    real_d = int(matched_chk.get("duration_mins") or 0)
                    real_sz = float(matched_chk.get("size_mb") or 0)
                    if real_d > 0:
                        resolved_real_rt = real_d
                        if real_d >= 35:
                            supabase_patch_row("catalog_items", row_id, {"archive_runtime": real_d})
                    elif 0 < real_sz < 350.0:
                        resolved_real_rt = 5  # premala datoteka (< 350 MB) bez trajanja -> kratki klip

        cur_rating_val = float(row.get("rating") or 0.0)
        is_fake_radar_62 = (tmdb_id == 0 and abs(cur_rating_val - 6.2) < 0.05 and not has_genuine_adult_signal(title, arch_id, desc, [], None))
        is_inflated_non_tmdb = (has_adult_tag and tmdb_id == 0 and cur_rating_val >= 8.5 and not SPECIFIC_ADULT_STUDIO_OR_SERIES_RE.search(f"{title} {arch_id}"))

        # 1. Izbaci kratke klipove/spotove (< 35 min), lažne radar-6.2/9.0 uljeze, šum, serije i crtiće
        if (has_adult_tag and 0 < resolved_real_rt < 35) or is_fake_radar_62 or is_inflated_non_tmdb or BLOCKED_NOISE_RE.search(full_blob) or PRO_WRESTLING_AND_PPV_RE.search(full_blob):
            if is_valid:
                supabase_patch_row("catalog_items", row_id, {"is_valid": False})
                disabled_junk += 1
                reason_rt = f"prekratak klip ({resolved_real_rt} min)" if (0 < resolved_real_rt < 35) else ("lažni radar/archive unos" if (is_fake_radar_62 or is_inflated_non_tmdb) else "uljez/šum")
                print(f"  ✕ Ugašen {reason_rt} iz 18+: {title} ({arch_id})", flush=True)
            continue

        tmdb_det = None
        if tmdb_id > 0 and not is_specific_adult_studio:
            if tmdb_id not in tmdb_cache:
                tmdb_cache[tmdb_id] = get_tmdb_movie_details(tmdb_id)
            tmdb_det = tmdb_cache[tmdb_id]

        # 2. Za zapise s TMDB-om koji nisu na popisu erotskih klasika (npr. obični filmovi greškom ubačeni u 18+), skini 18+ oznaku;
        #    postojeće filmove bez TMDB-a koji su već u 18+ NE gasi ako nisu na BLOCKED_NOISE_RE listi!
        if has_adult_tag and not has_genuine_adult_signal(title, arch_id, desc, genres, tmdb_det):
            if is_valid and tmdb_id > 0:
                clean_genres = [
                    g for g in genres
                    if not g.lower().startswith("18+") and "erotsk" not in g.lower() and "erotic" not in g.lower()
                ]
                if not clean_genres:
                    clean_genres = ["Drama"]
                supabase_patch_row("catalog_items", row_id, {"genres": clean_genres})
                cleaned_non_adult += 1
                print(f"  🧹 Skinuta kriva 18+ oznaka: {title} -> {', '.join(clean_genres)}", flush=True)
                continue

        if not stream_url.startswith("http"):
            base_ident = arch_id.split(",")[0].strip()
            if base_ident and is_specific_adult_studio:
                nested_candidates_to_unpack[base_ident] = title
            continue

        subcat, extra_genres = classify_adult_subcat(title, arch_id, desc, genres, tmdb_det)
        cleaned_genres = [
            g for g in genres
            if not g.lower().startswith("18+") and "erotsk" not in g.lower()
            and not (is_explicit_xxx_in_horror and g.lower() == "horor")
        ]
        for eg in extra_genres:
            if eg not in cleaned_genres:
                cleaned_genres.append(eg)

        new_genres = [subcat] + cleaned_genres
        updates = {}
        if new_genres != genres:
            updates["genres"] = new_genres
        if not is_valid and (eff_rt == 0 or eff_rt >= 35):
            if archive_healthy and not verify_stream_url_playable(stream_url):
                continue
            updates["is_valid"] = True
            restored_direct += 1
            print(f"  + Reaktiviran 18+ iz baze [{subcat}]: {title} ({arch_id})", flush=True)

        if updates:
            supabase_patch_row("catalog_items", row_id, updates)

        if subcat == "18+ Hard":
            hard_cnt += 1
        else:
            soft_cnt += 1

    print(
        f"  Baza očišćena (18+ Hard: {hard_cnt}, 18+ Soft: {soft_cnt}, skinuto 18+: {cleaned_non_adult}, ugašeno uljeza: {disabled_junk}).",
        flush=True,
    )

    if not archive_healthy:
        elapsed_min = (time.monotonic() - start_ts) / 60.0
        print(
            f"=== [18+ REVIZIJA & OBNOVA v4.7] Brzo čišćenje baze gotovo za {elapsed_min:.1f} min! "
            f"18+ Hard: {hard_cnt} | 18+ Soft: {soft_cnt} | "
            f"Skinuta kriva 18+ oznaka: {cleaned_non_adult} | Ugašeno uljeza/šuma: {disabled_junk} "
            f"(Archive.org preskočen jer je nedostupan). ===",
            flush=True,
        )
        return

    for q in TARGETED_ADULT_QUERIES:
        if time.monotonic() > deadline_ts:
            break
        try:
            r = _FAST_SESSION.get(
                "https://archive.org/advancedsearch.php",
                params={
                    "q": q,
                    "fl[]": ["identifier", "title"],
                    "sort[]": "downloads desc",
                    "rows": 100,
                    "page": 1,
                    "output": "json",
                },
                timeout=(3, 6),
            )
            if r.status_code == 200:
                for doc in ((r.json() or {}).get("response") or {}).get("docs") or []:
                    b_id = (doc.get("identifier") or "").strip()
                    t_str = doc.get("title") or b_id
                    if isinstance(t_str, list):
                        t_str = t_str[0]
                    if b_id and not BLOCKED_NOISE_RE.search(f"{b_id} {t_str}"):
                        nested_candidates_to_unpack.setdefault(b_id, str(t_str))
        except Exception:
            pass

    unpack_list = list(nested_candidates_to_unpack.items())[:35]
    print(
        f"  Provjera i raspakiravanje {len(unpack_list)}/{len(nested_candidates_to_unpack)} Alpha France / Šveđanke / 18+ paketa...",
        flush=True,
    )
    unpacked_hard = 0
    unpacked_soft = 0
    for idx_pkg, (b_ident, hint_t) in enumerate(unpack_list, 1):
        if time.monotonic() > deadline_ts:
            print("  ⏱ Dostignut vremenski limit (12 min), uredno završavam...", flush=True)
            break
        if idx_pkg % 10 == 0:
            print(f"  ... Obrada paketa {idx_pkg}/{len(unpack_list)} (vraćeno: {unpacked_hard + unpacked_soft})...", flush=True)
        h_add, s_add = unpack_adult_archive_item(
            b_ident, existing_archive_ids, seen_title_years, hint_t, deadline_ts=deadline_ts
        )
        unpacked_hard += h_add
        unpacked_soft += s_add

    unpacked_added = unpacked_hard + unpacked_soft
    elapsed_min = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [18+ REVIZIJA & OBNOVA v4.7] Gotovo za {elapsed_min:.1f} min! "
        f"18+ Hard: {hard_cnt + unpacked_hard} | 18+ Soft: {soft_cnt + unpacked_soft} | "
        f"Reaktivirano iz baze: {restored_direct} | Raspakirano iz paketa: {unpacked_added} | "
        f"Skinuta kriva 18+ oznaka: {cleaned_non_adult} | Ugašeno uljeza/šuma: {disabled_junk}. ===",
        flush=True,
    )


if __name__ == "__main__":
    run_categorize_adult()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
