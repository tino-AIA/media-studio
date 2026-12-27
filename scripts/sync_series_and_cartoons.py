import json
import os
import random
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import quote

import requests
import requests.api

socket.setdefaulttimeout(6)

_ORIG_SESSION_REQUEST = requests.Session.request
_ORIG_API_REQUEST = requests.api.request


def _enforced_timeout_request(self, method, url, *args, **kwargs):
    t = kwargs.get("timeout")
    if t is None or (isinstance(t, (int, float)) and t > 6):
        kwargs["timeout"] = (3, 5)
    return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)


def _enforced_api_request(method, url, **kwargs):
    t = kwargs.get("timeout")
    if t is None or (isinstance(t, (int, float)) and t > 6):
        kwargs["timeout"] = (3, 5)
    return _ORIG_API_REQUEST(method, url, **kwargs)


requests.Session.request = _enforced_timeout_request
requests.api.request = _enforced_api_request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sync_common as sc
from sync_common import (
    is_archive_outage_active,
    verify_archive_org_available,
    MAINSTREAM_PRODUCTION_COUNTRIES,
    MAINSTREAM_PRODUCTION_LANGS,
    PRO_WRESTLING_AND_PPV_RE,
    TALK_SHOW_OR_GAME_SHOW_RE,
    RELEASE_TAG_PATTERN,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    SPAM_OR_FAKE_KEYWORDS,
    TMDB_API_KEY,
    TMDB_BASE,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    clean_filename_to_title,
    compute_hollywood_popularity_score,
    contains_blocked_regional_or_arabic,
    contains_hentai_or_adult,
    extract_year_from_text,
    fetch_existing_catalog_state,
    format_duration_text,
    get_archive_item_details,
    has_multiple_tmdb_tv_versions,
    is_ex_yu_content,
    NON_LATIN_TITLE_RE,
    is_foreign_dub_without_english,
    is_text_untranslated_to_croatian,
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    pick_best_video_file,
    probe_video_container_title,
    sanitize_tmdb_rating,
    supabase_patch_row,
    supabase_upsert,
    translate_to_croatian,
    validate_media_container_and_authenticity,
    verify_stream_url_playable,
)

mem_lock = threading.RLock()


def natural_sort_key(text):
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", str(text or ""))]


def _create_fresh_http_session():
    sess = requests.Session()
    adp = requests.adapters.HTTPAdapter(pool_connections=20, pool_maxsize=20, max_retries=0)
    sess.mount("https://", adp)
    sess.mount("http://", adp)
    if hasattr(sc, "session"):
        sc.session = sess
    return sess


_HTTP_SESSION = _create_fresh_http_session()

MAX_SYNC_DURATION_SECONDS = 45 * 60
PHASE1_CARTOONS_MAX_SECONDS = 5 * 60
PHASE2_REFRESH_MAX_SECONDS = 8 * 60
PHASE3_DISCOVER_MAX_SECONDS = 5 * 60

MAX_REFRESH_SERIES_PER_RUN = 45
SERIES_REFRESH_CHECKPOINT_ID = "checkpoint:series_refresh_v1"
MAX_NEW_SERIES_CANDIDATES_PER_RUN = 100

SERIES_IN_CARTOON_CLOTHING_RE = re.compile(
    r"(?i)\b(?:season|episode|s\d{1,2}e\d{1,2}|s0\d|commercials|earthworm\s+jim|"
    r"inspector\s+gadget|real\s+ghostbusters|pok[eé]mon|bonkers|savage\s+dragon|"
    r"wheeled\s+warriors|bunsen\s+is+a\s+beast|peter\s+pan\s+&\s+the\s+pirates|"
    r"tigersharks|killer\s+tomatoes|dungeons\s+&\s+dragons|sam\s+&\s+max|"
    r"sherlock\s+holmes\s+in\s+the\s+22nd|sonic\s+the\s+hedgehog|flintstone\s+comedy|"
    r"liberty'?s\s+kids|godzilla:\s+the\s+series|bucky\s+o.?\s+hare|partridge\s+family|"
    r"inhumanoids|kirby\s+right\s+back|gravedale\s+high|dennis\s+the\s+menace|"
    r"george\s+of\s+the\s+jungle|fat\s+albert|rambo\s+the\s+force|hitler'?s\s+children|"
    r"way\s+of\s+the\s+mantis|complete\s+series|animated\s+series)\b"
)

ARCHIVE_TV_COLLECTIONS = [
    ("classic_tv", 4),
    ("childrenstelevision", 4),
    ("vhstvshows", 4),
    ("vhskids", 4),
    ("tvprograms", 2),
    ("television_inbox", 3),
    ("anime", 3),
    ("animepacks", 3),
    ("anime-series", 3),
    ("anime_miscellaneous", 3),
    ("animationandcartoons", 3),
    ("saturdaymorningcartoons", 2),
    ("opensource_movies", 2),
    ("additional_collections_video", 2),
]

SHORT_CARTOON_COLLECTIONS = [
    "more_animation",
    "classic_cartoons",
    "vintage_cartoons",
    "animation_unsorted",
    "russiananimationcartoons",
    "saturdaymorningcartoons",
    "animationandcartoons",
]

TMDB_TV_GENRE_MAP = {
    16: "Animirane serije",
    10762: "Animirane serije",
    80: "Krimi, detektivske i triler serije",
    9648: "Krimi, detektivske i triler serije",
    53: "Krimi, detektivske i triler serije",
    10765: "Sci-Fi i fantastika serije",
    878: "Sci-Fi i fantastika serije",
    14: "Sci-Fi i fantastika serije",
    10759: "Avanturističke serije",
    12: "Avanturističke serije",
    28: "Avanturističke serije",
    10768: "Avanturističke serije",
    35: "Komedije i sitcomi",
    18: "Dramske i obiteljske serije",
    10751: "Dramske i obiteljske serije",
    37: "Dramske i obiteljske serije",
    10766: "Dramske i obiteljske serije",
    99: "Dramske i obiteljske serije",
}

TMDB_TV_DISCOVER_GENRE_IDS = ["80", "9648", "10765", "10759", "35", "18", "10751", "37", "16", "10762"]

DISNEY_SHORT_CARTOON_QUERIES = [
    "Walt Disney", "Mickey Mouse", "Donald Duck", "Goofy", "Pluto",
    "Silly Symphonies", "Silly Symphony", "Chip and Dale", "Chip 'n' Dale",
    "Steamboat Willie", "Oswald the Lucky Rabbit", "Winnie the Pooh",
    "Scrooge McDuck", "Huey Dewey Louie", "Minnie Mouse", "Daisy Duck",
]

EX_YU_SHORT_CARTOON_QUERIES = [
    "Profesor Baltazar", "Professor Balthazar", "Zagreb Film", "Surogat",
    "Dušan Vukotić", "Dusan Vukotic", "Mali leteći medvjedići", "Mali leteci medvjedici",
    "Cipelići", "Cipelici", "Šegrt Hlapić", "Segrt Hlapic",
    "Čudesna šuma", "Cudesna suma", "Čarobnjakov šešir", "Carobnjakov sesir",
    "Inspektor Maska", "crtani film sinhronizovano", "crtani film sinkronizirano",
]

CLASSIC_SHORT_CARTOON_QUERIES = DISNEY_SHORT_CARTOON_QUERIES + EX_YU_SHORT_CARTOON_QUERIES + [
    "Tom and Jerry", "Looney Tunes", "Merrie Melodies", "Bugs Bunny",
    "Popeye", "Woody Woodpecker", "Pink Panther",
    "Droopy", "Betty Boop", "Felix the Cat", "Casper the Friendly Ghost",
    "Superman", "Mighty Mouse", "Road Runner", "Daffy Duck",
    "Porky Pig", "Tweety", "Yogi Bear", "Huckleberry Hound",
    "Top Cat", "The Flintstones", "The Jetsons", "Scooby-Doo",
]

EX_YU_TV_SEED_TITLES = [
    "Gruntovčani", "Naše malo misto", "Velo misto", "Smogovci",
    "Kapelski kresovi", "Kuda idu divlje svinje", "Prosjaci i sinovi",
    "U registraturi", "Putovanje u Vučjak", "Nepokoreni grad",
    "Bolji život", "Vruć vetar", "Kamiondžije", "Povratak otpisanih",
    "Otpisani", "Grlom u jagode", "Sivi dom", "Pozorište u kući",
    "Policajac sa Petlovog brda", "Srećni ljudi", "Porodično blago",
    "Otvorena vrata", "Vratiće se rode", "Lud, zbunjen, normalan",
    "Bitange i princeze", "Odmori se, zaslužio si", "Stipe u gostima",
    "Crno-bijeli svijet", "Novine", "Profesor Baltazar", "Mali leteći medvjedići",
]

CLASSIC_TV_SEED_TITLES = EX_YU_TV_SEED_TITLES + [
    "Columbo", "Murder, She Wrote", "Agatha Christie's Poirot", "Agatha Christie's Marple",
    "Sherlock", "The Adventures of Sherlock Holmes", "Inspector Morse", "Midsomer Murders",
    "Taggart", "Cracker", "Prime Suspect", "A Touch of Frost", "Jonathan Creek",
    "Father Brown", "Grantchester", "Vera", "Shetland", "Luther", "Line of Duty",
    "Broadchurch", "The Fall", "Twin Peaks", "The X-Files", "Millennium",
    "Criminal Minds", "CSI: Crime Scene Investigation", "NCIS", "Bones", "Castle",
    "The Mentalist", "Monk", "Psych", "White Collar", "Burn Notice", "Person of Interest",
    "24", "Prison Break", "Dexter", "Hannibal", "True Detective", "Fargo", "Mindhunter",
    "The Wire", "The Shield", "Justified", "Bosch", "Miami Vice", "Magnum, P.I.",
    "Kojak", "The Streets of San Francisco", "Hawaii Five-O", "Ironside", "Quincy, M.E.",
    "Matlock", "Perry Mason", "Diagnosis: Murder", "Hart to Hart", "Remington Steele",
    "Moonlighting", "Simon & Simon", "Hunter", "Cagney & Lacey", "Hill Street Blues",
    "NYPD Blue", "Law & Order", "The Rockford Files", "Mannix", "Cannon",
    "Barnaby Jones", "77 Sunset Strip", "Peter Gunn", "The Untouchables", "Dragnet",
    "Alfred Hitchcock Presents", "The Alfred Hitchcock Hour", "Tales of the Unexpected",
    "The Twilight Zone", "The Outer Limits", "Star Trek", "Star Trek: The Next Generation",
    "Star Trek: Deep Space Nine", "Star Trek: Voyager", "Star Trek: Enterprise",
    "Doctor Who", "Torchwood", "Battlestar Galactica", "Buck Rogers in the 25th Century",
    "Babylon 5", "Farscape", "Stargate SG-1", "Stargate Atlantis", "Stargate Universe",
    "Firefly", "The Expanse", "Westworld", "Black Mirror", "Stranger Things", "Lost",
    "Fringe", "Heroes", "Supernatural", "Buffy the Vampire Slayer", "Angel", "Charmed",
    "Smallville", "The Flash", "Arrow", "Gotham", "Lucifer", "The Vampire Diaries",
    "True Blood", "Grimm", "Once Upon a Time", "Merlin", "Roswell", "Dark Angel",
    "Dollhouse", "Altered Carbon", "12 Monkeys", "Continuum", "Orphan Black", "Travelers",
    "Warehouse 13", "Eureka", "Sanctuary", "Andromeda", "Lexx", "Red Dwarf",
    "Blake's 7", "Space: 1999", "UFO", "The Prisoner", "Land of the Giants",
    "Lost in Space", "The Time Tunnel", "Voyage to the Bottom of the Sea", "V",
    "Alien Nation", "Quantum Leap", "Sliders", "The Invaders",
    "The Six Million Dollar Man", "The Bionic Woman", "The Incredible Hulk", "Wonder Woman",
    "Tales from the Crypt", "Are You Afraid of the Dark?", "Goosebumps", "Eerie, Indiana",
    "The A-Team", "Knight Rider", "MacGyver", "Airwolf", "Street Hawk", "Starsky & Hutch",
    "The Dukes of Hazzard", "The Fall Guy", "T.J. Hooker", "CHiPs", "Charlie's Angels",
    "Mission: Impossible", "The Man from U.N.C.L.E.", "The Avengers", "The Saint",
    "The Persuaders!", "Robin of Sherwood", "The Adventures of Robin Hood", "Ivanhoe",
    "Zorro", "Tarzan", "Hercules: The Legendary Journeys", "Xena: Warrior Princess",
    "Highlander: The Series", "Conan the Adventurer", "Relic Hunter", "The Lost World",
    "BeastMaster", "Sinbad", "Walker, Texas Ranger", "Renegade", "Baywatch",
    "SeaQuest DSV", "21 Jump Street", "The Greatest American Hero", "Alias", "Nikita",
    "La Femme Nikita", "Spartacus", "Vikings", "The Last Kingdom", "Black Sails",
    "Marco Polo", "Game of Thrones", "The Witcher", "Band of Brothers", "The Pacific",
    "Combat!", "The Rat Patrol", "Tour of Duty", "Flash Gordon", "Thunderbirds",
    "Captain Scarlet and the Mysterons", "Stingray", "Fireball XL5", "Joe 90",
    "The Sopranos", "Breaking Bad", "Better Call Saul", "Mad Men", "Boardwalk Empire",
    "Peaky Blinders", "Downton Abbey", "The Crown", "Rome", "Deadwood", "Hell on Wheels",
    "Bonanza", "Gunsmoke", "Rawhide", "The Virginian", "The High Chaparral",
    "The Big Valley", "The Lone Ranger", "The Rifleman", "Maverick",
    "Have Gun - Will Travel", "Wanted: Dead or Alive", "Dr. Quinn, Medicine Woman",
    "Little House on the Prairie", "The Waltons", "Highway to Heaven",
    "Touched by an Angel", "7th Heaven", "Dallas", "Dynasty", "Falcon Crest",
    "Beverly Hills, 90210", "Melrose Place", "Dawson's Creek", "The O.C.",
    "One Tree Hill", "Gilmore Girls", "Gossip Girl", "Pretty Little Liars",
    "Desperate Housewives", "ER", "House", "Grey's Anatomy", "The Good Doctor",
    "The West Wing", "House of Cards", "Suits", "The Good Wife", "Boston Legal",
    "Ally McBeal", "Six Feet Under", "Friday Night Lights", "Parenthood", "This Is Us",
    "Roots", "Shogun", "North and South", "The Thorn Birds", "I, Claudius",
    "Brideshead Revisited", "Pride and Prejudice", "Upstairs, Downstairs", "Poldark",
    "All Creatures Great and Small", "Lassie", "Flipper", "Freaks and Geeks",
    "'Allo 'Allo!", "Only Fools and Horses", "On the Buses", "You Rang, M'Lord?",
    "Fawlty Towers", "Blackadder", "Mr. Bean", "Keeping Up Appearances",
    "Are You Being Served?", "Open All Hours", "Porridge", "Some Mothers Do 'Ave 'Em",
    "The Benny Hill Show", "Monty Python's Flying Circus", "The Young Ones", "Father Ted",
    "Men Behaving Badly", "The Vicar of Dibley", "Absolutely Fabulous",
    "The IT Crowd", "Peep Show", "The Office", "Extras", "Bottom", "Yes Minister",
    "Yes, Prime Minister", "Mind Your Language", "Last of the Summer Wine",
    "Rising Damp", "Steptoe and Son", "George and Mildred",
    "ALF", "3rd Rock from the Sun", "Everybody Loves Raymond", "Seinfeld", "Friends",
    "Married... with Children", "Cheers", "Frasier", "M*A*S*H", "The Golden Girls",
    "Roseanne", "The Fresh Prince of Bel-Air", "Home Improvement", "Full House",
    "Step by Step", "Family Matters", "Saved by the Bell", "Boy Meets World",
    "The Cosby Show", "Different Strokes", "Who's the Boss?", "Growing Pains",
    "Night Court", "Taxi", "WKRP in Cincinnati", "Happy Days", "Laverne & Shirley",
    "Three's Company", "All in the Family", "The Jeffersons", "Sanford and Son",
    "Good Times", "The Mary Tyler Moore Show", "The Bob Newhart Show",
    "Bewitched", "I Dream of Jeannie", "I Love Lucy", "The Dick Van Dyke Show",
    "The Andy Griffith Show", "The Beverly Hillbillies", "Green Acres", "Get Smart",
    "The Addams Family", "The Munsters", "Gilligan's Island", "Hogan's Heroes",
    "Benson", "Soap", "Perfect Strangers", "Mork & Mindy", "That '70s Show",
    "The King of Queens", "Malcolm in the Middle", "Scrubs", "NewsRadio",
    "Will & Grace", "30 Rock", "Parks and Recreation", "Community", "Brooklyn Nine-Nine",
    "How I Met Your Mother", "The Big Bang Theory", "Two and a Half Men", "Modern Family",
    "Batman: The Animated Series", "Superman: The Animated Series", "Spider-Man",
    "X-Men: The Animated Series", "DuckTales", "Chip 'n Dale: Rescue Rangers", "TaleSpin",
    "Darkwing Duck", "Gargoyles", "Avatar: The Last Airbender", "Teenage Mutant Ninja Turtles",
    "He-Man and the Masters of the Universe", "The Transformers", "Inspector Gadget",
    "Animaniacs", "Pinky and the Brain", "Tiny Toon Adventures", "Rugrats", "Hey Arnold!",
    "Dexter's Laboratory", "The Powerpuff Girls", "Johnny Bravo", "Samurai Jack",
    "Dora the Explorer", "Dora and Friends: Into the City!", "Barney & Friends",
    "Peppa Pig", "PAW Patrol", "SpongeBob SquarePants", "Scooby-Doo, Where Are You!",
    "The Flintstones", "The Simpsons", "Futurama", "Dragon Ball", "Dragon Ball Z", "Pokémon",
    "Earthworm Jim", "Liberty's Kids", "Kirby: Right Back at Ya!", "Bonkers",
    "Sonic the Hedgehog", "Godzilla: The Series", "Bunsen Is a Beast", "The Real Ghostbusters",
]

_TV_QUERY_STOPWORDS = {"the", "a", "an", "of", "and", "in", "on", "to", "for", "series", "animated", "show"}


def is_allowed_tv_series_production(tv_obj):
    """Dopušta Hollywood (US/CA/AU/NZ), glavnu EU produkciju (UK/IT/DE/ES/FR), Ex-Yu i velike svjetske hitove (bez talk-showova i kvizova)."""
    if not tv_obj:
        return False
    if TALK_SHOW_OR_GAME_SHOW_RE.search(f"{tv_obj.get('original_name') or ''} {tv_obj.get('name') or ''}"):
        return False
    t_type = str(tv_obj.get("type") or "").strip().lower()
    if t_type in {"talk show", "news"}:
        return False
    orig_lang = str(tv_obj.get("original_language") or "").lower().strip()
    origin_countries = {str(c).upper().strip() for c in (tv_obj.get("origin_country") or []) if c}
    vote_cnt = int(tv_obj.get("vote_count") or 0)
    vote_avg = float(tv_obj.get("vote_average") or 0.0)

    if is_ex_yu_content(
        orig_lang,
        origin_countries,
        tv_obj.get("original_name") or "",
        tv_obj.get("name") or "",
        tv_obj.get("overview") or "",
    ):
        return True

    if orig_lang in MAINSTREAM_PRODUCTION_LANGS and (not origin_countries or bool(origin_countries & MAINSTREAM_PRODUCTION_COUNTRIES)):
        return True

    return vote_cnt >= 1500 and vote_avg >= 7.8


def direct_json_get(url, params=None, headers=None, timeout=(3.5, 7)):
    """Direktan HTTP GET s 1 ponovnim pokušajem kod TMDB 429/timeouta."""
    hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    if headers:
        hdrs.update(headers)
    for attempt in range(2):
        try:
            r = _HTTP_SESSION.get(url, params=params, headers=hdrs, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 502, 503, 504) and attempt == 0:
                time.sleep(0.9)
                continue
            return None
        except Exception:
            if attempt == 0:
                time.sleep(0.4)
    return None


def clean_tv_query_title(raw_title):
    s = str(raw_title or "").strip()
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s)
    s = re.sub(r"(?i)\b(?:Season|Sezona|Series|Book|Part|Pt\.?)\s*\d{1,2}(?:\s*[-–to]+\s*\d{1,2})?\b.*$", "", s)
    s = re.sub(r"(?i)\bS\d{1,2}(?:\s*[-–to]+\s*S?\d{1,2})?\b.*$", "", s)
    s = re.sub(r"(?i)\bComplete\s+(?:Series|Seasons?|Collection)\b.*$", "", s)
    s = re.sub(r"(?i)\b(?:TV\s*Rips?|Upscale|UK\s*DVD\s*Rip|DVD\s*Rip|Sat\s*AM)\b.*$", "", s)
    s = re.sub(r"(?i)^Disney\s+(?=Bonkers\b|DuckTales\b|TaleSpin\b|Darkwing\b|Gargoyles\b)", "", s)
    s = re.sub(r"\s+\d{1,2}\s*-\s*\d{1,2}\s*$", "", s)
    s = re.sub(r"\s*[-–:]\s*(?:The|A|An)\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+(?:The|A|An)\s*$", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def search_tmdb_tv_multi_source(seed_title):
    cleaned = clean_tv_query_title(seed_title)
    if len(cleaned) < 2:
        return []

    queries = [cleaned]
    if not cleaned.lower().startswith("the "):
        queries.append(f"The {cleaned}")

    target_norm = normalize_for_exact_title_compare(cleaned)
    matches = []
    seen_ids = set()

    for q in queries:
        res = direct_json_get(
            f"{TMDB_BASE}/search/tv",
            params={"api_key": TMDB_API_KEY, "query": q, "language": "hr-HR"},
        )
        for idx, item in enumerate((res or {}).get("results") or []):
            tid = item.get("id")
            if not tid or tid in seen_ids:
                continue
            cand_norm = normalize_for_exact_title_compare(item.get("original_name") or item.get("name") or "")
            if idx == 0 or (target_norm and cand_norm == target_norm):
                seen_ids.add(tid)
                matches.append(item)
        if matches:
            return matches

    slug = re.sub(r"[^a-z0-9]+", "_", cleaned.lower()).strip("_")
    if slug:
        first_ch = slug[0] if "a" <= slug[0] <= "z" else "x"
        imdb_data = direct_json_get(f"https://v3.sg.media-imdb.com/suggestion/{first_ch}/{quote(slug)}.json")
        for item in (imdb_data or {}).get("d", [])[:5]:
            imdb_id = str(item.get("id") or "")
            if not imdb_id.startswith("tt"):
                continue
            qid = str(item.get("qid") or "").lower()
            if qid not in ("tvseries", "tvminiseries", "tvspecial", "series"):
                continue
            find_res = direct_json_get(
                f"{TMDB_BASE}/find/{imdb_id}",
                params={"api_key": TMDB_API_KEY, "external_source": "imdb_id", "language": "hr-HR"},
            )
            for tv_hit in (find_res or {}).get("tv_results", []):
                tid = tv_hit.get("id")
                if tid and tid not in seen_ids:
                    seen_ids.add(tid)
                    matches.append(tv_hit)
            if matches:
                return matches

    cine_data = direct_json_get(f"https://v3-cinemeta.strem.io/catalog/series/top/search={quote(cleaned)}.json")
    for meta in (cine_data or {}).get("metas", [])[:4]:
        imdb_id = str(meta.get("imdb_id") or meta.get("id") or "")
        if not imdb_id.startswith("tt"):
            continue
        find_res = direct_json_get(
            f"{TMDB_BASE}/find/{imdb_id}",
            params={"api_key": TMDB_API_KEY, "external_source": "imdb_id", "language": "hr-HR"},
        )
        for tv_hit in (find_res or {}).get("tv_results", []):
            tid = tv_hit.get("id")
            if tid and tid not in seen_ids:
                seen_ids.add(tid)
                matches.append(tv_hit)
        if matches:
            return matches

    return matches


def looks_like_english_text(text):
    return is_text_untranslated_to_croatian(text)


def ensure_croatian_overview(text, tmdb_id=0):
    cleaned = (text or "").strip()
    if not cleaned and tmdb_id:
        en_tv = direct_json_get(f"{TMDB_BASE}/tv/{tmdb_id}", {"api_key": TMDB_API_KEY, "language": "en-US"})
        cleaned = ((en_tv or {}).get("overview") or "").strip()
    if not cleaned:
        return ""
    if looks_like_english_text(cleaned):
        translated = translate_to_croatian(cleaned)
        return (translated or cleaned).strip()
    return cleaned


def determine_tv_primary_genres(genre_ids, orig_name, hr_name):
    animated_or_kids_keywords = [
        "dora", "barney", "peppa", "paw patrol", "spongebob", "scooby",
        "flintstones", "simpsons", "futurama", "batman: the animated", "ducktales",
        "avatar: the last airbender", "x-men: the animated", "animated",
        "superman: the animated", "spider-man", "rescue rangers", "talespin",
        "darkwing duck", "gargoyles", "ninja turtles", "he-man", "transformers",
        "inspector gadget", "animaniacs", "pinky and the brain", "tiny toon",
        "rugrats", "hey arnold", "dexter", "powerpuff", "johnny bravo",
        "samurai jack", "dragon ball", "pokémon", "pokemon",
        "earthworm jim", "liberty's kids", "kirby", "bonkers", "sonic the hedgehog",
        "godzilla: the series", "bunsen", "ghostbusters",
        "profesor baltazar", "professor balthazar", "mali leteći medvjedići", "cipelići"
    ]
    blob = f"{orig_name} {hr_name}".lower()
    if 16 in genre_ids or 10762 in genre_ids or any(kw in blob for kw in animated_or_kids_keywords):
        return ["Animirane serije"]

    mapped = []
    for g in genre_ids:
        label = TMDB_TV_GENRE_MAP.get(g)
        if label and label not in mapped:
            mapped.append(label)

    if not mapped:
        return ["Dramske i obiteljske serije"]

    for priority_genre in [
        "Sci-Fi i fantastika serije",
        "Krimi, detektivske i triler serije",
        "Avanturističke serije",
        "Komedije i sitcomi",
        "Dramske i obiteljske serije"
    ]:
        if priority_genre in mapped:
            return [priority_genre]

    return [mapped[0]]


def extract_series_core_title(raw_title):
    s = str(raw_title).rsplit("/", 1)[-1]
    s = re.sub(r"\.(mp4|mkv|avi|ogv|mov)$", "", s, flags=re.IGNORECASE)
    s = re.split(r"\s+(?:-|–|—|\||/)\s+", s, maxsplit=1)[0].strip()
    s = s.replace("&", " and ")
    s = re.sub(r"(?i)\bdr\.?\s+", "doctor ", s)
    s = re.sub(r"(?i)\bm['’]lord\b", "my lord", s)
    s = re.sub(r"[._]+", " ", s)
    s = re.sub(r"(?i)\bS\d{1,2}\s*[-_.]?\s*E\d{1,3}.*$", "", s)
    s = re.sub(r"(?i)\b\d{1,2}x\d{1,3}.*$", "", s)
    s = re.sub(r"(?i)\b(?:Season|Sezona|Series|Book|Part|Pt\.?)\s*\d{1,2}.*$", "", s)
    s = re.sub(r"(?i)\bS\d{1,2}\b.*$", "", s)
    s = re.sub(r"(?i)\bComplete\s+(?:Series|Seasons?|Collection).*$", "", s)
    s = re.sub(r"(?i)\b(?:TV\s*Rips?|Upscale|UK\s*DVD\s*Rip|DVD\s*Rip|Sat\s*AM)\b.*$", "", s)
    s = re.sub(r"(?i)^Disney\s+(?=Bonkers\b|DuckTales\b|TaleSpin\b|Darkwing\b|Gargoyles\b)", "", s)
    s = re.sub(r"[\(\[\{]\s*(19\d{2}|20\d{2})\s*[\)\]\}]", " ", s)
    s = RELEASE_TAG_PATTERN.sub(" ", s)
    s = re.sub(r"\b(19\d{2}|20\d{2})\b\s*$", " ", s)
    s = re.sub(r"[^\w\s]", " ", s.lower())
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"^(the|a|an)\s+", "", s).strip()
    s = re.sub(r"\s+(the|a|an)$", "", s).strip()
    return s


def series_core_matches(candidate_core, valid_cores):
    if not candidate_core:
        return False
    if candidate_core in valid_cores:
        return True
    for vc in valid_cores:
        if len(vc) >= 6 and candidate_core.startswith(vc + " "):
            return True
        # Whole-word match inside extended title (e.g. "Frank Herbert's Dune" contains "dune")
        if len(vc) >= 4 and re.search(rf"\b{re.escape(vc)}\b", candidate_core):
            return True
    return False


def parse_season_and_episodes(item_title, filename, total_seasons_hint=0):
    combined = f"{item_title} / {filename}"

    multi_m = re.search(r"(?i)\bS(\d{1,2})\s*[-_.]?\s*E(\d{1,3})\s*[-_.]?\s*E?(\d{1,3})\b", combined)
    if multi_m:
        s = int(multi_m.group(1))
        e1 = int(multi_m.group(2))
        e2 = int(multi_m.group(3))
        if 1 <= s <= 50 and 1 <= e1 < e2 <= (e1 + 2) and e2 <= 300:
            return s, list(range(e1, e2 + 1))

    for pat in [
        r"(?i)\bS(\d{1,2})\s*[-_.]?\s*E(\d{1,3})\b",
        r"(?i)\b(\d{1,2})x(?!264\b|265\b|480\b|540\b|576\b|720\b|1080\b)(\d{1,3})\b",
        r"(?i)Season\s*(\d{1,2}).*?(?:Episode|Ep\.?|E)\s*(\d{1,3})\b",
        r"(?i)Sezona\s*(\d{1,2}).*?(?:Epizoda|Ep\.?|E)\s*(\d{1,3})\b",
        r"(?i)Series\s*(\d{1,2}).*?(?:Episode|Ep\.?|E)\s*(\d{1,3})\b"
    ]:
        m = re.search(pat, combined)
        if m:
            s = int(m.group(1))
            e = int(m.group(2))
            if 1 <= s <= 50 and 1 <= e <= 300:
                return s, [e]

    season_num = 0
    for s_pat in [
        r"(?i)\bSeason\s*(\d{1,2})\b",
        r"(?i)\bSezona\s*(\d{1,2})\b",
        r"(?i)\bSeries\s*(\d{1,2})\b",
        r"(?i)\bS(\d{1,2})\b"
    ]:
        sm = re.search(s_pat, f"{item_title} / {filename.rsplit('/', 1)[0] if '/' in filename else ''}")
        if sm:
            val = int(sm.group(1))
            if 1 <= val <= 50:
                season_num = val
                break

    base_fname = filename.rsplit("/", 1)[-1]
    ep_num = 0
    for e_pat in [
        r"(?i)\b(?:Episode|Epizoda|Ep\.?|E|Part)\s*(\d{1,3})\b",
        r"^\s*0*(\d{1,2})\s*[-_.]+\s*[A-Za-z]"
    ]:
        em = re.search(e_pat, base_fname)
        if em:
            val = int(em.group(1))
            if 1 <= val <= 300:
                ep_num = val
                break

    if season_num > 0 and ep_num > 0:
        return season_num, [ep_num]

    # 3-znamenkasti kodovi tipa "101 - Pilot.mp4", "205 - Episode.mp4" (sezona 1..9, epizoda 01..35)
    m_3d = re.match(r"^\s*([1-9])(\d{2})(?=\s*[-_.:)\]]|\s+[A-Za-z])", base_fname)
    if m_3d:
        s3 = int(m_3d.group(1))
        e3 = int(m_3d.group(2))
        max_s_allowed = total_seasons_hint if total_seasons_hint > 0 else 15
        if 1 <= s3 <= max_s_allowed and 1 <= e3 <= 35:
            return s3, [e3]

    if total_seasons_hint == 1 and ep_num > 0:
        return 1, [ep_num]
    return 0, []


def fetch_tmdb_series_guide(tmdb_id, season_numbers, tv_details=None):
    if tv_details is None:
        tv_details = direct_json_get(f"{TMDB_BASE}/tv/{tmdb_id}", {"api_key": TMDB_API_KEY, "language": "hr-HR"})
    if not tv_details:
        return {}, {}, 0, "", 1

    overview_hr = ensure_croatian_overview(tv_details.get("overview") or "", tmdb_id=tmdb_id)

    runtimes = tv_details.get("episode_run_time") or []
    avg_runtime = int(runtimes[0]) if runtimes else 0
    num_seasons = int(tv_details.get("number_of_seasons") or 1)
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    episode_guide = {}
    aired_eps_by_season = {}
    seasons_to_fetch = sorted({s for s in (set(season_numbers) | {1}) if 1 <= s <= num_seasons})

    for s_num in seasons_to_fetch:
        hr_season = direct_json_get(f"{TMDB_BASE}/tv/{tmdb_id}/season/{s_num}", {"api_key": TMDB_API_KEY, "language": "hr-HR"})
        en_season = direct_json_get(f"{TMDB_BASE}/tv/{tmdb_id}/season/{s_num}", {"api_key": TMDB_API_KEY, "language": "en-US"})

        en_map = {}
        aired_set = set()
        for ep in (en_season or {}).get("episodes", []):
            ep_no = ep.get("episode_number")
            if not ep_no or ep_no < 1:
                continue
            air_d = str(ep.get("air_date") or "").strip()
            if air_d and air_d <= today_str:
                aired_set.add(int(ep_no))
            en_map[ep_no] = (
                (ep.get("name") or "").strip(),
                int(ep.get("runtime") or avg_runtime)
            )

        if not aired_set and en_map:
            aired_set = {int(k) for k in en_map.keys() if k and k >= 1}
        if aired_set:
            aired_eps_by_season[s_num] = aired_set

        for ep in (hr_season or {}).get("episodes", []):
            ep_no = ep.get("episode_number")
            if not ep_no or ep_no < 1:
                continue
            hr_name = (ep.get("name") or "").strip()
            en_name, ep_rt = en_map.get(ep_no, ("", avg_runtime))
            final_ep_name = hr_name if (hr_name and not hr_name.lower().startswith("epizoda ")) else (en_name or hr_name)
            episode_guide[(s_num, ep_no)] = (final_ep_name, en_name, ep_rt or avg_runtime)

        if not hr_season and en_map:
            for ep_no, (en_name, ep_rt) in en_map.items():
                episode_guide[(s_num, ep_no)] = (en_name, en_name, ep_rt or avg_runtime)

    return episode_guide, aired_eps_by_season, avg_runtime, overview_hr, num_seasons


# Serije za koje dopuštamo i tekuću (nepotpunu) sezonu nakon što su prethodne sezone kompletne (npr. Silos S03 iz 2026.)
ONGOING_SEASON_ALLOW_TMDB_IDS = {125988}


def filter_consecutive_complete_seasons(episodes_list, aired_eps_by_season, tmdb_id=0, first_year=0, in_production=False):
    s1_required = aired_eps_by_season.get(1) or set()
    if not s1_required:
        return []

    by_season = {}
    for ep in episodes_list:
        s = int(ep.get("season") or 0)
        e = int(ep.get("episode") or 0)
        if s >= 1 and e >= 1:
            by_season.setdefault(s, {})[e] = ep

    result = []
    is_2026_new_series = (int(first_year or 0) >= 2026)
    allow_ongoing = (int(tmdb_id or 0) in ONGOING_SEASON_ALLOW_TMDB_IDS) or bool(in_production) or is_2026_new_series

    # Za nove serije iz 2026. koje su tek krenule s emitiranjem dopuštamo prikaz i ako S01 ima barem 1 emitiranu epizodu
    if is_2026_new_series and 1 in by_season and by_season[1]:
        s1_avail = by_season[1]
        for e_no in sorted(s1_avail.keys()):
            if e_no in s1_required:
                result.append(s1_avail[e_no])
        if result:
            return result
    max_s = max(max(by_season.keys(), default=0), max(aired_eps_by_season.keys(), default=0))
    for s_num in range(1, max_s + 1):
        req_eps = aired_eps_by_season.get(s_num) or set()
        found_map = by_season.get(s_num) or {}
        if not req_eps:
            if allow_ongoing and s_num >= 2 and found_map:
                for e_no in sorted(found_map.keys()):
                    result.append(found_map[e_no])
                continue
            break
        found_keys = set(found_map.keys())
        # Za duge sezone (>= 18 ep.) dopuštamo max 1 spojenu dvodijelnu epizodu u S01 (npr. Pilot 1+2 u jednom fajlu)
        s1_two_part_ok = (s_num == 1 and len(req_eps) >= 18 and len(req_eps - found_keys) <= 1 and len(found_keys & req_eps) >= len(req_eps) - 1)
        if req_eps.issubset(found_keys) or s1_two_part_ok:
            for e_no in sorted(req_eps & found_keys):
                result.append(found_map[e_no])
        elif allow_ongoing and s_num >= 2 and found_map:
            for e_no in sorted(found_map.keys()):
                if e_no in req_eps:
                    result.append(found_map[e_no])
        else:
            break

    return result


def filename_episode_title_conflicts(filename, hr_ep_name, en_ep_name):
    base = filename.rsplit("/", 1)[-1]
    base = re.sub(r"\.(mp4|mkv|avi|ogv|mov)$", "", base, flags=re.IGNORECASE)
    m = re.search(r"(?i)(?:\bS\d{1,2}\s*[-_.]?\s*E\d{1,3}|\b\d{1,2}x\d{1,3}|\bEpisode\s*\d{1,3})\s*[-_.\s]+(.+)$", base)
    if not m:
        return False
    tail = re.sub(r"[._]+", " ", m.group(1))
    tail = RELEASE_TAG_PATTERN.sub(" ", tail)
    tail_words = [w for w in re.sub(r"[^\w\s]", " ", tail.lower()).split() if len(w) >= 3]
    if len(tail_words) < 2:
        return False

    official_blob = re.sub(r"[^\w\s]", " ", f"{hr_ep_name} {en_ep_name}".lower())
    official_words = set(official_blob.split())
    if not official_words:
        return False

    return not any(w in official_words for w in tail_words)


def year_conflicts_with_series_era(explicit_year, first_year, last_year):
    if explicit_year <= 0 or first_year <= 0:
        return False
    end_y = last_year if last_year >= first_year else (first_year + 12)
    return explicit_year < (first_year - 1) or explicit_year > (end_y + 1)


def aggregate_series_from_archive(
    tmdb_id,
    orig_name,
    hr_name,
    missing_seasons=None,
    missing_s1_episodes=None,
    seed_archive_ids=None,
    tv_basic=None,
    require_complete_s1=True,
    reject_reason_out=None
):
    if (
        contains_hentai_or_adult(orig_name, hr_name)
        or contains_blocked_regional_or_arabic(orig_name, hr_name)
        or PRO_WRESTLING_AND_PPV_RE.search(f"{orig_name} {hr_name}")
    ):
        if reject_reason_out is not None:
            reject_reason_out[0] = "blocked"
        return []
    clean_q = re.sub(r"[^\w\s]", " ", orig_name).strip()
    if len(clean_q) < 2:
        if reject_reason_out is not None:
            reject_reason_out[0] = "no_archive_match"
        return []

    if tv_basic is None:
        tv_basic = direct_json_get(f"{TMDB_BASE}/tv/{tmdb_id}", {"api_key": TMDB_API_KEY, "language": "en-US"})

    first_air_year = extract_year_from_text((tv_basic or {}).get("first_air_date") or "")
    last_air_year = 2026 if (tv_basic or {}).get("in_production") else extract_year_from_text((tv_basic or {}).get("last_air_date") or "")
    total_seasons_hint = int((tv_basic or {}).get("number_of_seasons") or 1)
    total_tmdb_eps = int((tv_basic or {}).get("number_of_episodes") or 0)
    tv_orig_lang = str((tv_basic or {}).get("original_language") or "en")
    en_tv_name = re.sub(r"[^\w\s]", " ", str((tv_basic or {}).get("name") or "")).strip()

    season_ep_limits = {}
    for s_info in ((tv_basic or {}).get("seasons") or []):
        s_no = int(s_info.get("season_number") or 0)
        ep_cnt = int(s_info.get("episode_count") or 0)
        if s_no >= 1 and ep_cnt > 0:
            season_ep_limits[s_no] = ep_cnt

    if 1 not in season_ep_limits:
        if reject_reason_out is not None:
            reject_reason_out[0] = "no_archive_match"
        return []

    queries = []
    if len(clean_q) <= 3 and first_air_year > 0:
        queries.append((
            f'title:"{clean_q}" AND year:[{first_air_year - 1} TO {max(first_air_year + 2, last_air_year)}] '
            f'AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer AND -subject:news',
            45
        ))
    else:
        queries.append((
            f'title:"{clean_q}" AND (title:"Season 1" OR title:"S01" OR title:"1x" OR title:"Complete") '
            f'AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer AND -subject:news',
            60
        ))
        queries.append((
            f'title:"{clean_q}" AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer AND -subject:news AND -subject:review',
            60
        ))
        queries.append((
            f'title:"{clean_q}" AND (collection:classic_tv OR collection:vhstvshows OR collection:tvprograms OR collection:television_inbox) AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer',
            50
        ))
        kw_tokens = [w for w in clean_q.lower().split() if len(w) >= 3 and w not in _TV_QUERY_STOPWORDS]
        if len(kw_tokens) >= 2:
            kw_clause = " AND ".join(f"title:{w}" for w in kw_tokens[:4])
            queries.append((
                f'({kw_clause}) AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer AND -subject:news',
                40
            ))
        if en_tv_name and en_tv_name.lower() != clean_q.lower() and len(en_tv_name) >= 3:
            queries.append((
                f'title:"{en_tv_name}" AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer AND -subject:news',
                40
            ))
        if first_air_year > 0:
            queries.append((
                f'title:"{clean_q}" AND year:[{first_air_year - 1} TO {first_air_year + 2}] AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer',
                25
            ))

    if missing_s1_episodes:
        for ep_no in sorted(set(missing_s1_episodes))[:6]:
            ep_q = (
                f'title:"{clean_q}" AND ("S01E{ep_no:02d}" OR "1x{ep_no:02d}" OR "1x{ep_no}") '
                f'AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer AND -subject:news'
            )
            queries.append((ep_q, 15))

    if missing_seasons:
        slug_q = re.sub(r"[^a-z0-9]+", "*", clean_q.lower()).strip("*")
        for s_target in sorted(set(missing_seasons))[:4]:
            s_query = (
                f'(title:"{clean_q}" OR identifier:{slug_q}*) AND '
                f'(title:"Season {s_target}" OR title:"S{s_target:02d}" OR title:"S {s_target:02d}" OR title:"Series {s_target}" OR '
                f'identifier:*season*{s_target}* OR identifier:*s{s_target:02d}* OR identifier:*s-{s_target:02d}*) '
                f'AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer AND -subject:news'
            )
            queries.append((s_query, 45))

    docs_by_id = {}
    extra_seeds = list(seed_archive_ids or [])
    if int(tmdb_id or 0) == 125988:
        extra_seeds.extend([
            "silo_season-1",
            "silo_season-2",
            "silo-season-2",
            "silo_s02",
            "silo.-s-03-e-01.1080p.-atvp.-web-dl",
            "silo.-s-03-e-02.1080p.-atvp.-web-dl",
            "silo.-s-03-e-03.1080p.-atvp.-web-dl",
            "silo.-s-03-e-04.1080p.-atvp.-web-dl",
            "silo.-s-03-e-05.1080p.-atvp.-web-dl",
            "silo.-s-03-e-06.1080p.-atvp.-web-dl",
        ])
        queries.append((
            'title:"Silo" AND ("Season 2" OR "S02" OR "Season 3" OR "S03" OR "S 03") '
            'AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer',
            60
        ))
    effective_seed_set = {str(x).strip() for x in extra_seeds if str(x).strip()}
    for s_id in extra_seeds:
        clean_sid = str(s_id or "").strip()
        if clean_sid and clean_sid not in docs_by_id:
            docs_by_id[clean_sid] = {"identifier": clean_sid, "title": orig_name, "year": first_air_year}

    for q, rows_limit in queries:
        data = direct_json_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": q,
                "fl[]": ["identifier", "title", "year", "downloads"],
                "sort[]": "downloads desc",
                "rows": rows_limit,
                "output": "json"
            }
        )
        for doc in (data or {}).get("response", {}).get("docs", []):
            ident = doc.get("identifier") or ""
            if ident and ident not in docs_by_id:
                docs_by_id[ident] = doc

    docs = list(docs_by_id.values())
    if not docs:
        if reject_reason_out is not None:
            reject_reason_out[0] = "no_archive_match"
        return []

    valid_core_titles = {
        extract_series_core_title(orig_name),
        extract_series_core_title(hr_name),
        extract_series_core_title(en_tv_name),
    }
    valid_core_titles.discard("")

    raw_candidates = []
    detected_seasons = set()
    unique_se_pairs = set()
    target_se_cap = max(total_tmdb_eps, 220) if total_tmdb_eps > 0 else 220

    for doc in docs:
        if len(unique_se_pairs) >= target_se_cap:
            break

        ident = doc.get("identifier") or ""
        if not ident or ident.lower().startswith(("youtube-", "yt-")):
            continue
        is_seeded = ident in effective_seed_set
        doc_title = doc.get("title") or ident
        if isinstance(doc_title, list):
            doc_title = " ".join(str(x) for x in doc_title)

        norm_doc = re.sub(r"[^\w\s]", " ", f"{doc_title} {ident}".lower())
        if any(kw in norm_doc for kw in SPAM_OR_FAKE_KEYWORDS):
            continue

        if not is_seeded:
            doc_core = extract_series_core_title(doc_title)
            if not series_core_matches(doc_core, valid_core_titles):
                continue

            doc_explicit_year = extract_year_from_text(doc_title) or extract_year_from_text(doc.get("year") or "")
            if year_conflicts_with_series_era(doc_explicit_year, first_air_year, last_air_year):
                continue

        videos, arch_md = get_archive_item_details(ident, min_size_mb=15, allow_mkv=True)
        if not videos:
            continue

        item_title_meta = arch_md.get("title") or doc_title
        if isinstance(item_title_meta, list):
            item_title_meta = item_title_meta[0]

        meta_core = extract_series_core_title(item_title_meta)
        if meta_core and not series_core_matches(meta_core, valid_core_titles):
            container_matched = False
            if videos:
                c_title, _ = probe_video_container_title(videos[0].get("stream_url") or "", http_session=_HTTP_SESSION)
                if c_title:
                    c_core = extract_series_core_title(c_title)
                    if series_core_matches(c_core, valid_core_titles):
                        container_matched = True
            if not container_matched:
                continue

        meta_explicit_year = extract_year_from_text(item_title_meta) or extract_year_from_text(arch_md.get("year") or "")
        if year_conflicts_with_series_era(meta_explicit_year, first_air_year, last_air_year):
            continue

        item_parsed = []
        max_ep_by_season = {}
        tv_det_for_check = {"tmdb_id": tmdb_id, "genre_ids": [g.get("id") for g in ((tv_basic or {}).get("genres") or []) if g.get("id")]}
        for m in videos:
            ok_ep, _ = validate_media_container_and_authenticity(
                m["stream_url"],
                media_type="series",
                archive_md=arch_md,
                identifier=ident,
                filename=m["filename"],
                orig_lang=tv_orig_lang,
                tmdb_details=tv_det_for_check,
            )
            if not ok_ep:
                continue

            file_year = extract_year_from_text(m["filename"])
            if year_conflicts_with_series_era(file_year, first_air_year, last_air_year):
                continue

            fname_prefix_match = re.match(
                r"(?i)^(.*?)(?:\bS\d{1,2}\s*[-_.]?\s*E\d{1,3}|\b\d{1,2}x\d{1,3}|\bSeason\s*\d{1,2}|\bSeries\s*\d{1,2})",
                m["filename"].rsplit("/", 1)[-1]
            )
            if fname_prefix_match:
                prefix_core = extract_series_core_title(fname_prefix_match.group(1))
                if len(prefix_core) >= 3 and not series_core_matches(prefix_core, valid_core_titles):
                    continue

            s_num, ep_nums = parse_season_and_episodes(str(item_title_meta), m["filename"], total_seasons_hint)
            if 1 <= s_num <= total_seasons_hint and ep_nums:
                max_ep_by_season[s_num] = max(max_ep_by_season.get(s_num, 0), max(ep_nums))
                item_parsed.append((s_num, ep_nums, m))

        season_overflow = any(
            s_no in season_ep_limits and max_ep > (season_ep_limits[s_no] + 2)
            for s_no, max_ep in max_ep_by_season.items()
        )
        if season_overflow:
            continue

        for s_num, ep_nums, m in item_parsed:
            detected_seasons.add(s_num)
            for e_num in ep_nums:
                unique_se_pairs.add((s_num, e_num))
            raw_candidates.append({
                "season": s_num,
                "episodes": ep_nums,
                "filename": m["filename"],
                "size_mb": m["size_mb"],
                "duration_mins": m["duration_mins"],
                "stream_url": m["stream_url"],
                "is_derivative": m["is_derivative"],
                "aspect_tier": m.get("aspect_tier", 1)
            })

    if not raw_candidates or (require_complete_s1 and 1 not in detected_seasons):
        if reject_reason_out is not None:
            reject_reason_out[0] = "incomplete_s1" if raw_candidates else "no_archive_match"
        return []

    episode_guide, aired_eps_by_season, _, _, _ = fetch_tmdb_series_guide(tmdb_id, detected_seasons)
    if not episode_guide or 1 not in aired_eps_by_season:
        if reject_reason_out is not None:
            reject_reason_out[0] = "no_archive_match"
        return []

    best_by_se = {}
    best_mp4_by_se = {}

    for cand in raw_candidates:
        s_num = cand["season"]
        ep_list = list(cand["episodes"])
        dur = cand["duration_mins"]

        if len(ep_list) == 1 and dur > 0:
            first_key = (s_num, ep_list[0])
            second_key = (s_num, ep_list[0] + 1)
            if first_key in episode_guide and second_key in episode_guide:
                rt1 = episode_guide[first_key][2]
                if rt1 > 0 and int(rt1 * 1.70) <= dur <= int(rt1 * 2.35):
                    ep_list = [ep_list[0], ep_list[0] + 1]

        valid_keys = [
            (s_num, e_no) for e_no in ep_list
            if (s_num, e_no) in episode_guide
        ]
        if not valid_keys:
            continue

        first_hr_name, first_en_name, _ = episode_guide[valid_keys[0]]
        if len(valid_keys) == 1 and filename_episode_title_conflicts(cand["filename"], first_hr_name, first_en_name):
            continue

        total_expected_rt = sum(episode_guide[k][2] for k in valid_keys if episode_guide[k][2] > 0)
        if dur > 0:
            if dur < 10:
                continue
            if total_expected_rt > 0 and (dur < int(total_expected_rt * 0.65) or dur > int(total_expected_rt * 1.80)):
                continue

        fn_lower = cand["filename"].lower()
        is_mp4 = fn_lower.endswith((".mp4", ".m4v"))
        aspect_bonus = cand.get("aspect_tier", 1) * 3000.0
        orig_bonus = 2000.0 if (not cand["is_derivative"] and is_mp4) else (1600.0 if not cand["is_derivative"] else 500.0)
        quality_score = min(cand["size_mb"], 4000.0) + aspect_bonus + orig_bonus
        per_ep_dur = int(round(dur / float(len(valid_keys)))) if dur > 0 else 0

        for key in valid_keys:
            official_hr_name, _, _ = episode_guide[key]
            if is_mp4:
                if key not in best_mp4_by_se or quality_score > best_mp4_by_se[key]["quality_score"]:
                    best_mp4_by_se[key] = {
                        "url": cand["stream_url"],
                        "quality_score": quality_score
                    }
            if key not in best_by_se or quality_score > best_by_se[key]["quality_score"]:
                clean_file_title, _ = clean_filename_to_title(cand["filename"])
                ep_title_clean = official_hr_name if official_hr_name else (clean_file_title or f"Epizoda {key[1]}")
                code_prefix = f"S{key[0]:02d}E{key[1]:02d}"
                display_title = f"{code_prefix} - {ep_title_clean}" if not ep_title_clean.upper().startswith(code_prefix) else ep_title_clean

                best_by_se[key] = {
                    "season": key[0],
                    "episode": key[1],
                    "title": display_title,
                    "url": cand["stream_url"],
                    "duration": format_duration_text(per_ep_dur),
                    "quality_score": quality_score
                }

    sorted_episodes = []
    for key, v in sorted(best_by_se.items(), key=lambda item: (item[0][0], item[0][1])):
        ep_entry = {
            "season": v["season"],
            "episode": v["episode"],
            "title": v["title"],
            "url": v["url"],
            "duration": v["duration"]
        }
        mp4_fb = best_mp4_by_se.get(key)
        if mp4_fb and mp4_fb["url"] != v["url"]:
            ep_entry["fallback_url"] = mp4_fb["url"]
        sorted_episodes.append(ep_entry)

    if require_complete_s1:
        sorted_episodes = filter_consecutive_complete_seasons(sorted_episodes, aired_eps_by_season, tmdb_id=tmdb_id)
        if not sorted_episodes:
            if reject_reason_out is not None:
                reject_reason_out[0] = "incomplete_s1"
            return []

    if sorted_episodes and not verify_stream_url_playable(sorted_episodes[0]["url"]):
        if reject_reason_out is not None:
            reject_reason_out[0] = "unplayable_stream"
        return []
    return sorted_episodes


def series_has_foreign_dub_episodes(row, orig_lang="en"):
    urls_to_check = [row.get("stream_url") or ""]
    for ep in (row.get("episodes") or [])[:12]:
        if isinstance(ep, dict) and ep.get("url"):
            urls_to_check.append(ep["url"])
    for u in urls_to_check:
        if u and is_foreign_dub_without_english({}, u, u, orig_lang=orig_lang):
            return True
    return False


def format_series_display_title(hr_name, orig_name, year):
    clean_base = re.sub(r"\s*\(\s*(19\d{2}|20\d{2})\s*\)\s*$", "", str(hr_name or orig_name)).strip()
    if year > 0 and has_multiple_tmdb_tv_versions(orig_name):
        return f"{clean_base} ({year})"
    return clean_base


def audit_and_restore_short_cartoons(all_movie_rows, deadline_ts):
    cartoon_rows = [
        r for r in all_movie_rows
        if int(r.get("tmdb_id") or 0) <= 0
        and any(
            any(k in g.lower() for k in ("animiran", "crtić", "crtic", "cartoon", "disney", "looney"))
            for g in (r.get("genres") or [])
        )
    ]

    # Prvo ukloni sve TV serije koje su ranije pogrešno ušle u Klasične / Disney kratke crtiće
    # (Nikad ne diraj Disney / Looney Tunes / Ex-Yu kratke crtiće osim ako imaju izričiti S01E01/Season marker)
    misclassified_series = [
        r for r in cartoon_rows
        if r.get("is_valid", True)
        and int(r.get("archive_runtime") or 0) > 35
        and SERIES_IN_CARTOON_CLOTHING_RE.search(str(r.get("title") or ""))
    ]
    if misclassified_series:
        for r in misclassified_series:
            supabase_patch_row("catalog_items", r["id"], {"is_valid": False})
            r["is_valid"] = False
            base_id = str(r.get("archive_id") or "").split(",tmdb-")[0].strip()
            if base_id and not base_id.startswith("http"):
                clean_t = clean_tv_query_title(r.get("title") or base_id)
                supabase_upsert("catalog_items", [{
                    "archive_id": f"tv_queue:{base_id}",
                    "tmdb_id": 0,
                    "title": clean_t[:180],
                    "media_type": "series",
                    "genres": ["Animirane serije"],
                    "release_year": int(r.get("release_year") or 0),
                    "rating": 0.0,
                    "popularity_score": 5000.0,
                    "description_hr": base_id,
                    "poster_url": "",
                    "backdrop_url": "",
                    "stream_url": "",
                    "is_featured": False,
                    "is_valid": False,
                    "tmdb_runtime": 0,
                    "archive_runtime": 0,
                }], "archive_id")
        print(f"  Prebačeno {len(misclassified_series)} animiranih serija iz kratkih crtića u red za serije.", flush=True)

    hidden_cartoons = [
        r for r in cartoon_rows
        if not r.get("is_valid", True)
        and (r.get("stream_url") or "").startswith("http")
        and not str(r.get("archive_id") or "").lower().startswith(("youtube-", "yt-"))
        and (
            int(r.get("archive_runtime") or 0) <= 35
            or not SERIES_IN_CARTOON_CLOTHING_RE.search(str(r.get("title") or ""))
        )
    ]
    if not hidden_cartoons:
        return

    print(f"0/4 Provjera i vraćanje {len(hidden_cartoons)} skrivenih kratkometražnih crtića...", flush=True)
    restored = [0]

    def restore_one(row):
        if time.monotonic() > deadline_ts:
            return
        url = row.get("stream_url") or ""
        if not verify_stream_url_playable(url):
            return
        cur_genres = list(row.get("genres") or [])
        blob_r = f"{row.get('title') or ''} {row.get('archive_id') or ''}".lower()
        if any(g.lower() == "ex-yu crtići" for g in cur_genres) and not is_ex_yu_content("", None, blob_r):
            cur_genres = [g for g in cur_genres if g.lower() != "ex-yu crtići"]
            if "Animirani klasici" not in cur_genres:
                cur_genres.insert(0, "Animirani klasici")
        patch = {
            "is_valid": True,
            "tmdb_id": 0,
            "genres": cur_genres,
            "popularity_score": max(2500.0, float(row.get("popularity_score") or 0.0)),
        }
        desc = (row.get("description_hr") or "").strip()
        if desc and looks_like_english_text(desc):
            patch["description_hr"] = ensure_croatian_overview(desc)
        supabase_patch_row("catalog_items", row["id"], patch)
        with mem_lock:
            restored[0] += 1

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(restore_one, hidden_cartoons))

    print(f"  Vraćeno {restored[0]} kratkometražnih crtića u katalog.", flush=True)


def load_series_refresh_checkpoint():
    try:
        r = _HTTP_SESSION.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            params={
                "select": "description_hr",
                "archive_id": f"eq.{SERIES_REFRESH_CHECKPOINT_ID}",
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
                return set(int(x) for x in (data.get("refreshed_tmdb_ids") or []))
    except Exception:
        pass
    return set()


def save_series_refresh_checkpoint(refreshed_ids):
    try:
        supabase_upsert(
            "catalog_items",
            [{
                "archive_id": SERIES_REFRESH_CHECKPOINT_ID,
                "tmdb_id": 0,
                "title": "Series Refresh Deterministic Checkpoint v1",
                "media_type": "series",
                "genres": [],
                "release_year": 0,
                "rating": 0.0,
                "popularity_score": -9999.0,
                "description_hr": json.dumps({"refreshed_tmdb_ids": sorted(refreshed_ids)}, ensure_ascii=False),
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


def refresh_incomplete_series(existing_series_rows, deadline_ts):
    all_candidates = [
        r for r in existing_series_rows
        if (r.get("tmdb_id") or 0) > 0 and not str(r.get("archive_id") or "").startswith("tv_queue")
    ]

    ongoing_priority = []
    near_complete_s1 = []
    staging_other = []
    mkv_only_active = []
    regular_pool = []
    for r in all_candidates:
        tid = int(r.get("tmdb_id") or 0)
        eps = r.get("episodes") or []
        is_ongoing_priority = (tid in ONGOING_SEASON_ALLOW_TMDB_IDS) or (int(r.get("release_year") or 0) >= 2026)
        is_staging = (not r.get("is_valid", True)) and len(eps) > 0
        has_mkv_no_fb = any(
            isinstance(e, dict)
            and str(e.get("url") or "").lower().split("?")[0].endswith(".mkv")
            and not e.get("fallback_url")
            for e in eps
        )
        if is_ongoing_priority:
            ongoing_priority.append(r)
        elif is_staging:
            s1_eps_cnt = sum(1 for e in eps if isinstance(e, dict) and int(e.get("season") or 0) == 1)
            # Serije koje već imaju >= 15 epizoda u S01 (npr. HIMYM 21 ep., Dr. House 20 ep.) dobivaju najviši prioritet!
            if s1_eps_cnt >= 15:
                near_complete_s1.append(r)
            else:
                staging_other.append(r)
        elif has_mkv_no_fb:
            mkv_only_active.append(r)
        else:
            regular_pool.append(r)

    refreshed_ids = load_series_refresh_checkpoint()
    pending_regular = [r for r in regular_pool if int(r.get("tmdb_id") or 0) not in refreshed_ids]
    if not pending_regular and regular_pool:
        print("  [CHECKPOINT SERIJA] Sve redovne serije prošle su reviziju — pokrećem novi ciklus!", flush=True)
        refreshed_ids.clear()
        pending_regular = list(regular_pool)

    # Sortiramo deterministički po ID-u tako da svaki prolaz uzima točno sljedeći neobrađeni blok
    near_complete_s1.sort(key=lambda r: int(r.get("id") or 0))
    staging_other.sort(key=lambda r: int(r.get("id") or 0))
    mkv_only_active.sort(key=lambda r: int(r.get("id") or 0))
    pending_regular.sort(key=lambda r: int(r.get("id") or 0))

    priority_slice = (ongoing_priority + near_complete_s1[:25] + staging_other[:20] + mkv_only_active[:15])[:60]
    priority_tids = {int(r.get("tmdb_id") or 0) for r in priority_slice}
    filtered_regular = [r for r in pending_regular if int(r.get("tmdb_id") or 0) not in priority_tids]
    remaining_slots = max(0, MAX_REFRESH_SERIES_PER_RUN - len(priority_slice))
    candidates = priority_slice + filtered_regular[:remaining_slots]

    print(
        f"2/4 Provjera jezika, sezona i opisa za {len(candidates)}/{len(all_candidates)} serija "
        f"(prioritetno: {len(priority_slice)} | checkpoint dosad: {len(refreshed_ids)}/{len(regular_pool)})...",
        flush=True
    )
    updated_count = [0]

    def check_and_replenish(row):
        if time.monotonic() > deadline_ts:
            return None
        tmdb_id = int(row.get("tmdb_id") or 0)
        if tmdb_id <= 0:
            return None

        tv_basic = direct_json_get(f"{TMDB_BASE}/tv/{tmdb_id}", {"api_key": TMDB_API_KEY, "language": "en-US"})
        if not tv_basic:
            return None
        tv_orig_lang = str(tv_basic.get("original_language") or "en").lower()
        raw_eps = row.get("episodes") or []
        existing_map = {}
        season_counts = {}
        missing_mp4_fallback = False
        has_dub = False

        for ep in raw_eps:
            if not isinstance(ep, dict):
                continue
            s = int(ep.get("season") or 0)
            e = int(ep.get("episode") or 0)
            ep_url = str(ep.get("url") or "")
            if s > 0 and e > 0 and ep_url:
                existing_map[(s, e)] = ep
                season_counts[s] = season_counts.get(s, 0) + 1
                if ep_url.lower().split("?")[0].endswith(".mkv") and not ep.get("fallback_url"):
                    missing_mp4_fallback = True

        orig_name = tv_basic.get("original_name") or tv_basic.get("name") or row.get("title") or ""
        first_year = extract_year_from_text(tv_basic.get("first_air_date") or "") or int(row.get("release_year") or 0)
        desired_title = format_series_display_title(row.get("title") or orig_name, orig_name, first_year)

        meta_patch = {}
        if first_year > 0 and int(row.get("release_year") or 0) != first_year:
            meta_patch["release_year"] = first_year
        if desired_title and desired_title != (row.get("title") or ""):
            meta_patch["title"] = desired_title

        current_desc = (row.get("description_hr") or "").strip()
        if not current_desc or looks_like_english_text(current_desc):
            hr_desc = ensure_croatian_overview(current_desc, tmdb_id=tmdb_id)
            if hr_desc and hr_desc != current_desc:
                meta_patch["description_hr"] = hr_desc

        missing_seasons = []
        s1_expected_cnt = 0
        for s_info in (tv_basic.get("seasons") or []):
            s_no = int(s_info.get("season_number") or 0)
            ep_cnt = int(s_info.get("episode_count") or 0)
            if s_no == 1:
                s1_expected_cnt = ep_cnt
            if s_no >= 1 and ep_cnt > 0 and season_counts.get(s_no, 0) < ep_cnt:
                missing_seasons.append(s_no)

        found_s1_eps = {e for (s, e) in existing_map.keys() if s == 1}
        missing_s1_eps = [e for e in range(1, s1_expected_cnt + 1) if e not in found_s1_eps] if s1_expected_cnt > 0 else []

        merged_map = dict(existing_map)
        if has_dub or missing_seasons or missing_mp4_fallback:
            fresh_episodes = aggregate_series_from_archive(
                tmdb_id,
                orig_name,
                desired_title,
                missing_seasons=missing_seasons,
                missing_s1_episodes=missing_s1_eps,
                tv_basic=tv_basic,
                require_complete_s1=False
            )
            for ep in fresh_episodes:
                key = (int(ep["season"]), int(ep["episode"]))
                if key not in merged_map:
                    if verify_stream_url_playable(ep["url"]):
                        merged_map[key] = ep
                elif ep.get("fallback_url") and not merged_map[key].get("fallback_url"):
                    updated_ep = dict(merged_map[key])
                    updated_ep["fallback_url"] = ep["fallback_url"]
                    merged_map[key] = updated_ep

        seasons_to_validate = sorted({s for (s, _) in merged_map.keys()} | {1})
        _, aired_eps_by_season, _, _, _ = fetch_tmdb_series_guide(tmdb_id, seasons_to_validate)

        if not aired_eps_by_season or 1 not in aired_eps_by_season:
            if meta_patch:
                supabase_patch_row("catalog_items", row["id"], meta_patch)
                return f"  ↻ Ažuriran opis/metapodaci serije: {desired_title}"
            return None

        all_collected_eps = [
            merged_map[k]
            for k in sorted(merged_map.keys(), key=lambda item: (item[0], item[1]))
        ]
        valid_consecutive_eps = filter_consecutive_complete_seasons(all_collected_eps, aired_eps_by_season, tmdb_id=tmdb_id, first_year=first_year, in_production=bool(tv_basic.get("in_production")))

        if not valid_consecutive_eps:
            old_count = len(raw_eps)
            new_count = len(all_collected_eps)
            # Ako je Archive.org privremeno nedostupan/spor i nije vratio nijednu novu epizodu, nemoj brisati postojeće epizode niti gasiti aktivnu seriju
            if row.get("is_valid", True) and old_count > 0 and new_count <= old_count:
                if meta_patch:
                    supabase_patch_row("catalog_items", row["id"], meta_patch)
                    return f"  ↻ Ažuriran opis/metapodaci serije (zadržane postojeće ep.): {desired_title}"
                return None
            if (row.get("is_valid", True) and new_count == 0 and old_count == 0) or new_count > old_count or meta_patch:
                patch_payload = dict(meta_patch)
                if new_count > 0:
                    patch_payload["episodes"] = all_collected_eps
                    patch_payload["stream_url"] = all_collected_eps[0]["url"]
                if not row.get("is_valid", True) or new_count == 0:
                    patch_payload["is_valid"] = False
                supabase_patch_row("catalog_items", row["id"], patch_payload)
                if new_count > old_count:
                    with mem_lock:
                        updated_count[0] += 1
                    s1_req = aired_eps_by_season.get(1) or set()
                    s1_have = sum(1 for ep in all_collected_eps if int(ep.get("season") or 0) == 1 and int(ep.get("episode") or 0) in s1_req)
                    return f"  ⏳ Nadopunjena serija u pripremi: {desired_title} (S01: {s1_have}/{len(s1_req)} ep., ukupno: {new_count} ep.)"
                if row.get("is_valid", True) and new_count == 0:
                    return f"  ✕ Skrivena nepotpuna serija (nedostaje cijela 1. sezona): {desired_title}"
            return None

        old_sig = [
            (int(e.get("season") or 0), int(e.get("episode") or 0), str(e.get("url") or ""), str(e.get("fallback_url") or ""))
            for e in raw_eps if isinstance(e, dict)
        ]
        new_sig = [
            (int(e["season"]), int(e["episode"]), str(e.get("url") or ""), str(e.get("fallback_url") or ""))
            for e in valid_consecutive_eps
        ]
        was_invalid = not row.get("is_valid", True)

        old_all_sig = [
            (int(e.get("season") or 0), int(e.get("episode") or 0), str(e.get("url") or ""), str(e.get("fallback_url") or ""))
            for e in raw_eps if isinstance(e, dict)
        ]
        new_all_sig = [
            (int(e["season"]), int(e["episode"]), str(e.get("url") or ""), str(e.get("fallback_url") or ""))
            for e in all_collected_eps
        ]
        was_invalid = not row.get("is_valid", True)

        if was_invalid or old_all_sig != new_all_sig or meta_patch:
            seasons_now = len({ep["season"] for ep in valid_consecutive_eps})
            patch_payload = dict(meta_patch)
            # Uvijek čuvamo SVE prikupljene epizode (uklj. nekompletnu S02/S03 u pripremi), a aplikacija prikazuje samo kompletirane sezone
            patch_payload["episodes"] = all_collected_eps
            patch_payload["stream_url"] = valid_consecutive_eps[0]["url"]
            patch_payload["is_valid"] = True
            supabase_patch_row("catalog_items", row["id"], patch_payload)
            row["episodes"] = all_collected_eps
            row["is_valid"] = True
            with mem_lock:
                updated_count[0] += 1
            staged_extra = len(all_collected_eps) - len(valid_consecutive_eps)
            extra_note = f" (+{staged_extra} ep. u pripremi za iduću sezonu)" if staged_extra > 0 else ""
            prefix_tag = "  + Objavljena kompletirana serija:" if was_invalid else "  ↻ Ažurirana serija:"
            return f"{prefix_tag} {desired_title} ({len(valid_consecutive_eps)} objavljenih ep. / {seasons_now} sez.{extra_note})"

        if tmdb_id in ONGOING_SEASON_ALLOW_TMDB_IDS:
            by_s = {}
            for ep in valid_consecutive_eps:
                by_s[ep["season"]] = by_s.get(ep["season"], 0) + 1
            return f"  ℹ Tekuća serija provjerena: {desired_title} -> po sezonama: {by_s} (ukupno {len(valid_consecutive_eps)} ep.)"

        return None

    pool = ThreadPoolExecutor(max_workers=6)
    try:
        for start_i in range(0, len(candidates), 12):
            if time.monotonic() > deadline_ts:
                print("  ⏱ Dostignut vremenski limit u koraku 2/4 — nastavljam na korak 3/4...", flush=True)
                break
            chunk = candidates[start_i:start_i + 12]
            fut_to_tid = {pool.submit(check_and_replenish, r): int(r.get("tmdb_id") or 0) for r in chunk}
            try:
                for fut in as_completed(fut_to_tid, timeout=min(60, max(5.0, deadline_ts - time.monotonic()))):
                    tid_done = fut_to_tid[fut]
                    try:
                        msg = fut.result(timeout=1)
                        if tid_done > 0:
                            refreshed_ids.add(tid_done)
                        if msg:
                            print(msg, flush=True)
                    except Exception:
                        pass
            except Exception:
                for f in fut_to_tid:
                    if not f.done():
                        f.cancel()
            done_now = min(start_i + 12, len(candidates))
            if done_now % 36 == 0 or done_now == len(candidates):
                save_series_refresh_checkpoint(refreshed_ids)
                print(
                    f"  ... Provjereno {done_now}/{len(candidates)} serija "
                    f"(ažurirano: {updated_count[0]} | checkpoint ukupno: {len(refreshed_ids)})...",
                    flush=True,
                )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    save_series_refresh_checkpoint(refreshed_ids)
    print(
        f"  Ažurirano ukupno {updated_count[0]} postojećih serija "
        f"(checkpoint spremljen: {len(refreshed_ids)}/{len(regular_pool)}).",
        flush=True,
    )


def sync_short_cartoons(existing_archive_ids, deadline_ts):
    print("1/4 Sinkronizacija Disney, Ex-Yu i klasičnih kratkih crtića...", flush=True)
    added_counter = [0]
    seen_short_titles = set()

    disney_tokens = {
        "disney", "mickey", "donald duck", "goofy", "pluto", "silly symphon",
        "steamboat willie", "oswald", "winnie the pooh", "scrooge", "chip and dale",
        "chip 'n' dale", "minnie mouse", "daisy duck"
    }
    ex_yu_set = set(EX_YU_SHORT_CARTOON_QUERIES)
    col_clause = " OR ".join(f"collection:{c}" for c in SHORT_CARTOON_COLLECTIONS)

    candidate_docs = {}
    for cartoon_query in CLASSIC_SHORT_CARTOON_QUERIES:
        if time.monotonic() > deadline_ts:
            break
        is_disney_q = cartoon_query in DISNEY_SHORT_CARTOON_QUERIES
        is_ex_yu_q = cartoon_query in ex_yu_set

        if is_ex_yu_q:
            query = f'title:"{cartoon_query}" AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer AND -subject:news'
        elif is_disney_q:
            query = f'title:"{cartoon_query}" AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND (subject:animation OR subject:cartoon OR {col_clause} OR collection:opensource_movies) AND -subject:trailer'
        else:
            query = f'title:"{cartoon_query}" AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND (subject:animation OR subject:cartoon OR {col_clause}) AND -subject:trailer'

        data = direct_json_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": query,
                "fl[]": ["identifier", "title", "year", "downloads", "description"],
                "sort[]": "downloads desc",
                "rows": 35,
                "output": "json"
            }
        )
        for doc in (data or {}).get("response", {}).get("docs", []):
            ident = doc.get("identifier")
            if ident and ident not in existing_archive_ids and ident not in candidate_docs:
                candidate_docs[ident] = (doc, is_disney_q, is_ex_yu_q)

    for short_col in ["more_animation", "vintage_cartoons", "classic_cartoons", "saturdaymorningcartoons"]:
        if time.monotonic() > deadline_ts:
            break
        data = direct_json_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": f"collection:{short_col} AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer",
                "fl[]": ["identifier", "title", "year", "downloads", "description"],
                "sort[]": random.choice(["downloads desc", "addeddate desc"]),
                "rows": 60,
                "page": random.randint(1, 4),
                "output": "json"
            }
        )
        for doc in (data or {}).get("response", {}).get("docs", []):
            ident = doc.get("identifier")
            if ident and ident not in existing_archive_ids and ident not in candidate_docs:
                candidate_docs[ident] = (doc, False, False)

    def process_short_doc(item):
        if time.monotonic() > deadline_ts:
            return
        doc, is_disney_q, is_ex_yu_q = item
        ident = doc.get("identifier") or ""
        if not ident or ident.lower().startswith(("youtube-", "yt-")):
            return
        raw_title = doc.get("title") or ident
        if isinstance(raw_title, list):
            raw_title = raw_title[0]
        if SERIES_IN_CARTOON_CLOTHING_RE.search(f"{ident} {raw_title}"):
            return
        if re.search(r"(?i)\b(?:cholera|global\s+health|unicef|psa|public\s+service|dutch[\s._-]*dub|nederlands)\b", f"{ident} {raw_title} {doc.get('description') or ''}"):
            return
        if contains_hentai_or_adult(ident, raw_title, doc.get("description")) or \
           contains_blocked_regional_or_arabic(ident, raw_title, doc.get("description")):
            return

        clean_t, parsed_y = clean_filename_to_title(str(raw_title), fallback_to_stem=True)
        if not clean_t or len(clean_t) < 2:
            return

        norm_s = normalize_for_exact_title_compare(clean_t)
        if not norm_s:
            return
        with mem_lock:
            if norm_s in seen_short_titles:
                return
            seen_short_titles.add(norm_s)

        videos, arch_md = get_archive_item_details(ident, min_size_mb=4, allow_mkv=True)
        if not videos:
            return
        blob_check = f"{ident} {raw_title} {clean_t}".lower()
        is_ex_yu_item = is_ex_yu_q or is_ex_yu_content("", None, blob_check)

        # Ako je u paketu više kratkometražnih epizoda (npr. Profesor Baltazar, Mali leteći medvjedići, Cipelići, Looney Tunes kolekcije), spremi kao Animiranu seriju!
        unique_vid_stems = {os.path.splitext(os.path.basename(v.get("filename") or ""))[0].lower() for v in videos}
        if len(unique_vid_stems) >= 3:
            ok_short_s, _ = validate_media_container_and_authenticity(
                videos[0].get("stream_url") or "",
                media_type="series",
                archive_md=arch_md,
                identifier=ident,
                filename=f"{raw_title} {videos[0].get('filename') or ''}",
                orig_lang="en",
                genre_ids=[16],
                is_ex_yu=is_ex_yu_item,
            )
            if not ok_short_s:
                return
            mp4_vids = [v for v in videos if (v.get("filename") or "").lower().endswith((".mp4", ".m4v"))]
            ep_pool = mp4_vids if len(mp4_vids) >= 3 else videos
            ep_pool = sorted(ep_pool, key=lambda x: natural_sort_key(x.get("filename") or ""))[:120]
            episodes_list = []
            for idx_ep, vf in enumerate(ep_pool, start=1):
                ep_fn = os.path.basename(vf.get("filename") or "")
                ep_clean, _ = clean_filename_to_title(ep_fn, fallback_to_stem=True)
                episodes_list.append({
                    "season": 1,
                    "episode": idx_ep,
                    "title": (ep_clean or f"Epizoda {idx_ep}")[:120],
                    "url": vf["stream_url"],
                    "duration": format_duration_text(vf.get("duration_mins") or 0),
                })
            if len(episodes_list) >= 3 and verify_stream_url_playable(episodes_list[0]["url"]):
                desc = doc.get("description") or ""
                if isinstance(desc, list):
                    desc = " ".join(str(x) for x in desc)
                hr_desc = ensure_croatian_overview(str(desc)[:800])
                safe_pop = max(3500.0 if is_ex_yu_item else 2600.0, float(doc.get("downloads") or 0))
                supabase_upsert(
                    "catalog_items",
                    [{
                        "archive_id": ident,
                        "tmdb_id": 0,
                        "title": clean_t,
                        "media_type": "series",
                        "genres": ["Animirane serije"],
                        "release_year": parsed_y,
                        "rating": 7.8 if is_ex_yu_item else 7.2,
                        "popularity_score": safe_pop,
                        "description_hr": hr_desc,
                        "poster_url": f"https://archive.org/services/img/{ident}",
                        "stream_url": episodes_list[0]["url"],
                        "episodes": episodes_list,
                        "is_featured": False,
                        "is_valid": True,
                        "tmdb_runtime": 0,
                        "archive_runtime": 0,
                    }],
                    "archive_id",
                )
                with mem_lock:
                    existing_archive_ids.add(ident)
                    added_counter[0] += 1
                print(f"  + [ANIMIRANA SERIJA | {len(episodes_list)} ep.] {clean_t} [{ident}]", flush=True)
            return

        if len(videos) > 4:
            return
        best = pick_best_video_file(videos)
        mp4_alt = pick_best_mp4_alternative(videos, exclude_url=best["stream_url"]) if best["filename"].lower().endswith(".mkv") else None

        ok_short_m, _ = validate_media_container_and_authenticity(
            best["stream_url"],
            media_type="movie",
            archive_md=arch_md,
            identifier=ident,
            filename=best["filename"],
            orig_lang="en",
            genre_ids=[16],
            is_ex_yu=is_ex_yu_item,
        )
        if not ok_short_m:
            return

        dur = best["duration_mins"]
        max_allowed_dur = 95 if is_ex_yu_item else 35
        if dur > 0 and (dur < 2 or dur > max_allowed_dur):
            return

        if not verify_stream_url_playable(best["stream_url"]):
            return

        desc = doc.get("description") or ""
        if isinstance(desc, list):
            desc = " ".join(str(x) for x in desc)
        hr_desc = ensure_croatian_overview(str(desc)[:800])

        is_disney_item = is_disney_q or any(tok in blob_check for tok in disney_tokens)
        is_feature_len_anim = dur >= 55
        genres = (
            (["Animirani klasici", "Ex-Yu crtići"] if is_feature_len_anim else ["Animirani klasici", "Klasični crtići"])
            if is_ex_yu_item
            else (
                ["Animirani klasici", "Klasični crtići", "Disney kratki crtići"]
                if is_disney_item
                else ["Animirani klasici", "Klasični crtići"]
            )
        )

        safe_pop = max(2500.0, float(doc.get("downloads") or 0))
        rows_to_save = [
            {
                "archive_id": ident,
                "tmdb_id": 0,
                "title": clean_t,
                "media_type": "movie",
                "genres": genres,
                "release_year": parsed_y,
                "popularity_score": safe_pop,
                "description_hr": hr_desc,
                "poster_url": f"https://archive.org/services/img/{ident}",
                "stream_url": best["stream_url"],
                "is_featured": False,
                "is_valid": True,
                "tmdb_runtime": dur,
                "archive_runtime": dur
            }
        ]
        if mp4_alt and mp4_alt.get("stream_url"):
            rows_to_save.append(
                {
                    "archive_id": f"{ident},mp4",
                    "tmdb_id": 0,
                    "title": clean_t,
                    "media_type": "movie",
                    "genres": genres,
                    "release_year": parsed_y,
                    "popularity_score": max(2350.0, safe_pop - 150.0),
                    "description_hr": hr_desc,
                    "poster_url": f"https://archive.org/services/img/{ident}",
                    "stream_url": mp4_alt["stream_url"],
                    "is_featured": False,
                    "is_valid": True,
                    "tmdb_runtime": dur,
                    "archive_runtime": mp4_alt.get("duration_mins") or dur
                }
            )
        supabase_upsert("catalog_items", rows_to_save, "archive_id")
        with mem_lock:
            existing_archive_ids.add(ident)
            existing_archive_ids.add(f"{ident},mp4")
            added_counter[0] += 1

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(process_short_doc, candidate_docs.values()))

    print(f"  Dodano {added_counter[0]} novih Disney, Ex-Yu i klasičnih crtića.", flush=True)


def pop_queued_series_from_movies(existing_series_rows, extra_movie_rows=None):
    queued_cores = {}
    queued_ids_by_core = {}
    queued_row_ids_by_core = {}
    combined_rows = list(existing_series_rows or []) + list(extra_movie_rows or [])
    seen_row_ids = set()
    for r in combined_rows:
        rid = r.get("id")
        if rid in seen_row_ids:
            continue
        seen_row_ids.add(rid)
        aid = str(r.get("archive_id") or "")
        if not aid.startswith(("tv_queue:", "series_seed:")):
            continue
        raw_t = str(r.get("title") or "").replace("[SERIES-SEED]", "").strip()
        orig_arch_id = ""
        if aid.startswith("series_seed:"):
            orig_arch_id = aid.split("series_seed:", 1)[-1].strip()
            try:
                meta_j = json.loads(str(r.get("description_hr") or "{}"))
                if isinstance(meta_j, dict):
                    orig_arch_id = str(meta_j.get("ident") or orig_arch_id).strip()
                    raw_t = str(meta_j.get("title") or raw_t).strip()
            except Exception:
                pass
        else:
            orig_arch_id = str(r.get("description_hr") or aid.split("tv_queue:", 1)[-1]).strip()

        core = extract_series_core_title(raw_t)
        if len(core) >= 2:
            if core not in queued_cores:
                queued_cores[core] = clean_tv_query_title(raw_t) or raw_t
            if orig_arch_id:
                queued_ids_by_core.setdefault(core, set()).add(orig_arch_id)
            queued_row_ids_by_core.setdefault(core, []).append(rid)
        else:
            supabase_patch_row("catalog_items", rid, {"archive_id": f"tv_queue_done:{rid}"})
    return queued_cores, queued_ids_by_core, queued_row_ids_by_core


def sync_all_series(seen_tmdb_series, deadline_ts, existing_series_rows=None, all_movie_rows=None):
    print("3/4 Rudarenje TV i anime kolekcija iz hijerarhijske karte...", flush=True)
    discover_deadline = min(deadline_ts, time.monotonic() + PHASE3_DISCOVER_MAX_SECONDS)
    candidate_shows = {}
    priority_ids = set()
    seed_archive_ids_by_tmdb = {}
    queue_row_ids_by_tmdb = {}

    known_db_tmdb_ids = {
        int(r.get("tmdb_id") or 0)
        for r in (existing_series_rows or [])
        if int(r.get("tmdb_id") or 0) > 0
    }

    queued_cores, queued_ids_by_core, queued_row_ids_by_core = pop_queued_series_from_movies(existing_series_rows or [], extra_movie_rows=all_movie_rows)
    if queued_cores:
        print(
            f"  Preuzeto {len(queued_cores)} serija iz filmskog reda čekanja (tv_queue): "
            f"{', '.join(list(queued_cores.values())[:10])}",
            flush=True
        )
        with ThreadPoolExecutor(max_workers=6) as pool:
            q_items = list(queued_cores.keys())
            q_queries = [queued_cores[c] for c in q_items]
            for core, hits in zip(q_items, pool.map(search_tmdb_tv_multi_source, q_queries)):
                matched_any = False
                for hit in hits:
                    tid = hit.get("id")
                    if tid and tid not in seen_tmdb_series and tid not in known_db_tmdb_ids:
                        matched_any = True
                        candidate_shows[tid] = hit
                        priority_ids.add(tid)
                        if core in queued_ids_by_core:
                            seed_archive_ids_by_tmdb.setdefault(tid, set()).update(queued_ids_by_core[core])
                        queue_row_ids_by_tmdb.setdefault(tid, []).extend(queued_row_ids_by_core.get(core, []))
                if not matched_any:
                    for q_id in queued_row_ids_by_core.get(core, []):
                        supabase_patch_row("catalog_items", q_id, {"archive_id": f"tv_queue_done:{q_id}"})

    discovered_cores = {}
    discovered_ids_by_core = {}
    for col, max_pages in ARCHIVE_TV_COLLECTIONS:
        if time.monotonic() > discover_deadline:
            break
        if col in ("opensource_movies", "additional_collections_video"):
            query = f'mediatype:(movies OR data OR texts OR software OR opensource OR web) AND collection:{col} AND (title:"Season 1" OR title:"S01E01" OR title:"Complete Series") AND -subject:trailer AND -subject:news'
        else:
            query = f"mediatype:(movies OR data OR texts OR software OR opensource OR web) AND collection:{col} AND -subject:trailer AND -subject:news"

        pages_to_check = list(range(1, max_pages + 1)) + [random.randint(max_pages + 1, max_pages + 6)]
        for page in pages_to_check:
            if time.monotonic() > discover_deadline:
                break
            data = direct_json_get(
                "https://archive.org/advancedsearch.php",
                params={
                    "q": query,
                    "fl[]": ["identifier", "title", "downloads"],
                    "sort[]": "downloads desc",
                    "rows": 120,
                    "page": page,
                    "output": "json"
                }
            )
            for doc in (data or {}).get("response", {}).get("docs", []):
                ident = (doc.get("identifier") or "").strip()
                raw_t = doc.get("title") or ""
                if isinstance(raw_t, list):
                    raw_t = raw_t[0]
                if (
                    not raw_t
                    or contains_hentai_or_adult(raw_t, ident)
                    or contains_blocked_regional_or_arabic(raw_t, ident)
                    or PRO_WRESTLING_AND_PPV_RE.search(f"{raw_t} {ident}")
                ):
                    continue
                core = extract_series_core_title(raw_t)
                if len(core) >= 3:
                    if core not in discovered_cores:
                        discovered_cores[core] = str(raw_t)
                    if ident:
                        discovered_ids_by_core.setdefault(core, set()).add(ident)

    print(f"  Otkriveno {len(discovered_cores)} jedinstvenih TV/anime naslova u Archive.org granama.", flush=True)

    discovered_core_list = list(discovered_cores.keys())[:150]
    with ThreadPoolExecutor(max_workers=6) as pool:
        for core, hits in zip(discovered_core_list, pool.map(search_tmdb_tv_multi_source, discovered_core_list)):
            for hit in hits:
                tid = hit.get("id")
                if tid and tid not in seen_tmdb_series and tid not in known_db_tmdb_ids:
                    candidate_shows[tid] = hit
                    priority_ids.add(tid)
                    if core in discovered_ids_by_core:
                        seed_archive_ids_by_tmdb.setdefault(tid, set()).update(discovered_ids_by_core[core])

    sampled_tv_seeds = random.sample(CLASSIC_TV_SEED_TITLES, k=min(60, len(CLASSIC_TV_SEED_TITLES)))
    with ThreadPoolExecutor(max_workers=6) as pool:
        for hits in pool.map(search_tmdb_tv_multi_source, sampled_tv_seeds):
            for hit in hits:
                tid = hit.get("id")
                if tid and tid not in seen_tmdb_series and tid not in known_db_tmdb_ids:
                    candidate_shows[tid] = hit
                    priority_ids.add(tid)

    for endpoint in ["tv/popular", "tv/top_rated"]:
        page = random.randint(1, 6)
        data = direct_json_get(f"{TMDB_BASE}/{endpoint}", {"api_key": TMDB_API_KEY, "language": "hr-HR", "page": page})
        for s in (data or {}).get("results", []):
            tid = s.get("id")
            if tid and tid not in seen_tmdb_series and tid not in known_db_tmdb_ids and tid not in candidate_shows:
                candidate_shows[tid] = s

    for tv_genre in random.sample(TMDB_TV_DISCOVER_GENRE_IDS, k=4):
        page = random.randint(1, 4)
        data = direct_json_get(
            f"{TMDB_BASE}/discover/tv",
            {
                "api_key": TMDB_API_KEY,
                "language": "hr-HR",
                "with_genres": tv_genre,
                "first_air_date.gte": "1960-01-01",
                "first_air_date.lte": "2015-12-31",
                "vote_count.gte": 15,
                "sort_by": "popularity.desc",
                "page": page
            }
        )
        for s in (data or {}).get("results", []):
            tid = s.get("id")
            if tid and tid not in seen_tmdb_series and tid not in known_db_tmdb_ids and tid not in candidate_shows:
                candidate_shows[tid] = s

    filtered_candidate_items = []
    for tid, s_obj in candidate_shows.items():
        oname = s_obj.get("original_name") or s_obj.get("name") or ""
        hname = s_obj.get("name") or oname
        oview = (s_obj.get("overview") or "").strip()
        if (
            contains_hentai_or_adult(oname, hname, oview)
            or contains_blocked_regional_or_arabic(oname, hname, oview, orig_lang=s_obj.get("original_language", ""))
            or PRO_WRESTLING_AND_PPV_RE.search(f"{oname} {hname} {oview}")
            or not is_allowed_tv_series_production(s_obj)
        ):
            for q_id in queue_row_ids_by_tmdb.get(tid, []):
                supabase_patch_row("catalog_items", q_id, {"archive_id": f"tv_queue_done:{q_id}"})
            continue
        filtered_candidate_items.append((tid, s_obj))

    ordered_candidates = sorted(
        filtered_candidate_items,
        key=lambda item: (
            0 if item[0] in queue_row_ids_by_tmdb else (1 if item[0] in seed_archive_ids_by_tmdb else (2 if item[0] in priority_ids else 3)),
            -float(item[1].get("popularity") or 0.0)
        )
    )[:MAX_NEW_SERIES_CANDIDATES_PER_RUN]

    total_candidates = len(ordered_candidates)
    print(
        f"4/4 Provjera top {total_candidates} novih serija na Archive.org "
        f"(s izravnim Archive.org ID-evima: {sum(1 for tid, _ in ordered_candidates if tid in seed_archive_ids_by_tmdb)})...",
        flush=True
    )

    checked_counter = [0]
    added_series_counter = [0]
    staged_series_counter = [0]
    time_limit_notified = [False]
    stats = {
        "no_archive_match": 0,
        "incomplete_s1": 0,
        "unplayable_stream": 0,
        "blocked": 0,
    }

    def inc_stat(key):
        with mem_lock:
            stats[key] = stats.get(key, 0) + 1

    def mark_queue_done_for_tv(tv_id):
        for q_id in queue_row_ids_by_tmdb.get(tv_id, []):
            supabase_patch_row("catalog_items", q_id, {"archive_id": f"tv_queue_done:{q_id}"})

    def process_series(item):
        if time.monotonic() > deadline_ts:
            with mem_lock:
                if not time_limit_notified[0]:
                    time_limit_notified[0] = True
                    print("  ⏱ Dostignut sigurnosni vremenski limit — uredno spremanje i završetak...", flush=True)
            return None

        tv_id, s = item
        with mem_lock:
            checked_counter[0] += 1
            c_now = checked_counter[0]
            if c_now % 50 == 0:
                print(
                    f"  ... Provjereno {c_now}/{total_candidates} kandidata "
                    f"(objavljeno {added_series_counter[0]}, u pripremi {staged_series_counter[0]})...",
                    flush=True
                )
            if tv_id in seen_tmdb_series or tv_id in known_db_tmdb_ids:
                mark_queue_done_for_tv(tv_id)
                return None

        orig_name = s.get("original_name") or s.get("name") or ""
        hr_name = s.get("name") or orig_name
        overview = (s.get("overview") or "").strip()

        if (
            contains_hentai_or_adult(orig_name, hr_name, overview)
            or contains_blocked_regional_or_arabic(orig_name, hr_name, overview, orig_lang=s.get("original_language", ""))
            or PRO_WRESTLING_AND_PPV_RE.search(f"{orig_name} {hr_name} {overview}")
            or not is_allowed_tv_series_production(s)
        ):
            inc_stat("blocked")
            mark_queue_done_for_tv(tv_id)
            return f"  [REJECT-BLOCKED] {orig_name} (tmdb-tv-{tv_id}) -> blokirana produkcija/jezik/talk-show"

        first_air = s.get("first_air_date") or ""
        year = int(first_air[:4]) if len(first_air) >= 4 and first_air[:4].isdigit() else 0

        reason_holder = ["no_archive_match"]
        all_found_episodes = aggregate_series_from_archive(
            tv_id,
            orig_name,
            hr_name,
            seed_archive_ids=seed_archive_ids_by_tmdb.get(tv_id),
            require_complete_s1=False,
            reject_reason_out=reason_holder
        )
        if not all_found_episodes:
            inc_stat(reason_holder[0])
            mark_queue_done_for_tv(tv_id)
            return f"  [REJECT-{reason_holder[0].upper()}] {hr_name} ({year}) [tmdb-tv-{tv_id}]"

        seasons_found_set = {int(ep["season"]) for ep in all_found_episodes}
        _, aired_eps_by_season, _, overview_hr, _ = fetch_tmdb_series_guide(tv_id, seasons_found_set)
        if not aired_eps_by_season or 1 not in aired_eps_by_season:
            inc_stat("no_archive_match")
            mark_queue_done_for_tv(tv_id)
            return f"  [REJECT-NO_TMDB_S01_GUIDE] {hr_name} ({year}) [tmdb-tv-{tv_id}]"

        valid_consecutive_eps = filter_consecutive_complete_seasons(all_found_episodes, aired_eps_by_season, tmdb_id=tv_id, first_year=year, in_production=(year >= 2026))
        is_ready_to_publish = len(valid_consecutive_eps) > 0

        with mem_lock:
            if tv_id in seen_tmdb_series or tv_id in known_db_tmdb_ids:
                mark_queue_done_for_tv(tv_id)
                return None
            known_db_tmdb_ids.add(tv_id)
            if is_ready_to_publish:
                seen_tmdb_series.add(tv_id)
                added_series_counter[0] += 1
            else:
                staged_series_counter[0] += 1
                stats["incomplete_s1"] += 1

        if not overview_hr:
            overview_hr = ensure_croatian_overview(overview, tmdb_id=tv_id)

        g_ids = s.get("genre_ids", [])
        genres = determine_tv_primary_genres(g_ids, orig_name, hr_name)
        final_title = format_series_display_title(hr_name, orig_name, year)

        episodes_to_store = all_found_episodes
        published_eps = valid_consecutive_eps if is_ready_to_publish else all_found_episodes

        series_pop = compute_hollywood_popularity_score(s, year, 60) + (len(published_eps) * 15.0)
        row = {
            "archive_id": f"tmdb-tv-{tv_id}",
            "tmdb_id": tv_id,
            "title": final_title,
            "media_type": "series",
            "genres": genres,
            "release_year": year,
            "rating": sanitize_tmdb_rating(s),
            "popularity_score": series_pop,
            "description_hr": overview_hr,
            "poster_url": f"{TMDB_IMG_POSTER}{s['poster_path']}" if s.get("poster_path") else "",
            "backdrop_url": f"{TMDB_IMG_BACKDROP}{s['backdrop_path']}" if s.get("backdrop_path") else "",
            "stream_url": episodes_to_store[0]["url"],
            "episodes": episodes_to_store,
            "is_featured": is_ready_to_publish and float(s.get("vote_average") or 0) >= 8.0 and int(s.get("vote_count") or 0) >= 250 and "Animirane serije" not in genres,
            "is_valid": is_ready_to_publish,
            "tmdb_runtime": 0,
            "archive_runtime": 0
        }
        supabase_upsert("catalog_items", [row], "archive_id")
        mark_queue_done_for_tv(tv_id)

        if is_ready_to_publish:
            seasons_found = len({ep["season"] for ep in valid_consecutive_eps})
            return f"  + Serija: {row['title']} ({seasons_found} kompletnih sez. / {len(valid_consecutive_eps)} ep.) -> {genres[0]}"
        else:
            s1_req = aired_eps_by_season.get(1) or set()
            s1_have = sum(1 for ep in all_found_episodes if int(ep.get("season") or 0) == 1 and int(ep.get("episode") or 0) in s1_req)
            return f"  ⏳ U pripremi (čeka kompletnu S01): {row['title']} (S01: {s1_have}/{len(s1_req)} ep., ukupno: {len(all_found_episodes)} ep.)"

    pool = ThreadPoolExecutor(max_workers=6)
    try:
        for start_i in range(0, len(ordered_candidates), 12):
            if time.monotonic() > deadline_ts:
                break
            chunk = ordered_candidates[start_i:start_i + 12]
            futures = [pool.submit(process_series, item) for item in chunk]
            try:
                for fut in as_completed(futures, timeout=min(60, max(5.0, deadline_ts - time.monotonic()))):
                    try:
                        msg = fut.result(timeout=1)
                        if msg:
                            print(msg, flush=True)
                    except Exception:
                        pass
            except Exception:
                for f in futures:
                    if not f.done():
                        f.cancel()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    print(
        f"  Objavljeno {added_series_counter[0]} novih kompletnih serija, spremljeno {staged_series_counter[0]} u bazen pripreme "
        f"(bez zapisa na Archive.org: {stats['no_archive_match']}, nepotpuna 1. sezona: {stats['incomplete_s1']}, "
        f"nedostupan stream: {stats['unplayable_stream']}).",
        flush=True
    )


def deduplicate_existing_series_by_tmdb(existing_series_rows):
    """Spaja epizode iz starijih duplikata serija u glavni redak (tmdb-tv-<id>) i gasi višak zapisa."""
    by_tmdb = {}
    for sr in existing_series_rows:
        if not sr.get("is_valid", True):
            continue
        tid = int(sr.get("tmdb_id") or 0)
        aid = str(sr.get("archive_id") or "")
        if tid <= 0 or aid.startswith(("tv_queue", "series_seed:")):
            continue
        by_tmdb.setdefault(tid, []).append(sr)

    merged_disabled = 0
    for tid, group in by_tmdb.items():
        if len(group) < 2:
            continue
        canonical_id = f"tmdb-tv-{tid}"
        group.sort(
            key=lambda r: (
                1 if str(r.get("archive_id") or "") == canonical_id else 0,
                len(r.get("episodes") or []),
                -int(r.get("id") or 0),
            ),
            reverse=True,
        )
        primary = group[0]
        duplicates = group[1:]

        merged_eps = {}
        for r in [primary] + duplicates:
            for ep in (r.get("episodes") or []):
                if not isinstance(ep, dict):
                    continue
                s = int(ep.get("season") or 0)
                e = int(ep.get("episode") or 0)
                url = str(ep.get("url") or "").strip()
                if s >= 1 and e >= 1 and url:
                    key = (s, e)
                    prev = merged_eps.get(key)
                    if prev is None or (url.lower().endswith(".mp4") and not str(prev.get("url") or "").lower().endswith(".mp4")):
                        merged_eps[key] = ep

        sorted_merged = [merged_eps[k] for k in sorted(merged_eps.keys())]
        if sorted_merged and len(sorted_merged) > len(primary.get("episodes") or []):
            supabase_patch_row(
                "catalog_items",
                primary["id"],
                {
                    "episodes": sorted_merged,
                    "stream_url": sorted_merged[0]["url"],
                },
            )
            primary["episodes"] = sorted_merged

        for dup in duplicates:
            supabase_patch_row("catalog_items", dup["id"], {"is_valid": False})
            dup["is_valid"] = False
            merged_disabled += 1

    if merged_disabled > 0:
        print(f"  [DEDUP SERIJA] Spojeno i očišćeno {merged_disabled} duplikata serija po TMDB ID-u.", flush=True)


def run_series_and_cartoons_sync():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_SYNC_DURATION_SECONDS
    print("=== [SERIJE I CRTIĆI] Pokretanje hijerarhijske sinkronizacije serija, Ex-Yu i klasičnih crtića ===", flush=True)
    if not verify_archive_org_available(max_rounds=3, pause_between_rounds=12.0):
        return
    existing_archive_ids, _, _, all_movie_rows = fetch_existing_catalog_state("movie")
    _, seen_tmdb_series, _, existing_series_rows = fetch_existing_catalog_state("series")
    def enforce_complete_s1_on_all_active_series(rows):
        active_to_check = [
            r for r in rows
            if r.get("is_valid", True) and not str(r.get("archive_id") or "").startswith(("tv_queue", "series_seed:"))
        ]
        hidden_empty = [0]
        staged_incomplete = [0]

        def audit_one_active(sr):
            s_title = str(sr.get("title") or "")
            s_aid = str(sr.get("archive_id") or "")
            if (
                TALK_SHOW_OR_GAME_SHOW_RE.search(f"{s_title} {s_aid}")
                or contains_blocked_regional_or_arabic(s_title, s_aid)
                or re.search(r"[\u0400-\u04FF\u3040-\u30FF\u4E00-\u9FFF\uAC00-\uD7AF]", s_title)
            ):
                supabase_patch_row("catalog_items", sr["id"], {"is_valid": False, "episodes": []})
                sr["is_valid"] = False
                sr["episodes"] = []
                with mem_lock:
                    hidden_empty[0] += 1
                print(f"  ✕ [TRAJNO UGAŠEN TALK-SHOW / STRANI PROGRAM] {s_title} [{s_aid}]", flush=True)
                return

            eps_list = sr.get("episodes") or []
            if not isinstance(eps_list, list) or len(eps_list) == 0:
                supabase_patch_row("catalog_items", sr["id"], {"is_valid": False})
                sr["is_valid"] = False
                with mem_lock:
                    hidden_empty[0] += 1
                return

            tid = int(sr.get("tmdb_id") or 0)
            if tid <= 0:
                s1_valid = [e for e in eps_list if isinstance(e, dict) and int(e.get("season") or 0) == 1 and str(e.get("url") or "").startswith("http")]
                if len(s1_valid) < 3:
                    supabase_patch_row("catalog_items", sr["id"], {"is_valid": False})
                    sr["is_valid"] = False
                    with mem_lock:
                        staged_incomplete[0] += 1
                return

            _, aired_by_s, _, _, _ = fetch_tmdb_series_guide(tid, [1])
            if not aired_by_s or 1 not in aired_by_s:
                return
            valid_consec = filter_consecutive_complete_seasons(eps_list, aired_by_s, tmdb_id=tid, first_year=int(sr.get("release_year") or 0))
            if not valid_consec:
                # Ne brišemo postojeće epizode! Samo prebacujemo u pripremu (is_valid=False) dok se ne skupi cijela S01
                supabase_patch_row("catalog_items", sr["id"], {"is_valid": False})
                sr["is_valid"] = False
                with mem_lock:
                    staged_incomplete[0] += 1
                print(
                    f"  ⏳ [OSIGURAČ S01 -> PRIPREMA] {sr.get('title')} (sačuvano {len(eps_list)} ep., čeka kompletnu S01)",
                    flush=True,
                )

        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(audit_one_active, active_to_check))

        if hidden_empty[0] > 0 or staged_incomplete[0] > 0:
            print(
                f"  [OSIGURAČ SERIJA] Skriveno {hidden_empty[0]} praznih (0 ep.) + prebačeno {staged_incomplete[0]} s nepotpunom S01 u pripremu (epizode sačuvane).",
                flush=True,
            )

    enforce_complete_s1_on_all_active_series(existing_series_rows)
    deduplicate_existing_series_by_tmdb(existing_series_rows)
    seen_tmdb_series = {
        int(r.get("tmdb_id") or 0)
        for r in existing_series_rows
        if r.get("is_valid", True) and int(r.get("tmdb_id") or 0) > 0
    }
    print(f"  U bazi već postoji {len(seen_tmdb_series)} potvrđenih serija.", flush=True)

    p1_deadline = min(deadline_ts, time.monotonic() + PHASE1_CARTOONS_MAX_SECONDS)
    audit_and_restore_short_cartoons(all_movie_rows, p1_deadline)
    sync_short_cartoons(existing_archive_ids, p1_deadline)

    # Prioritetno obradi nove serije iz series_seed: / tv_queue: (radar sniffer) prije osvježavanja starih serija
    sync_all_series(seen_tmdb_series, deadline_ts, existing_series_rows=existing_series_rows, all_movie_rows=all_movie_rows)

    p2_deadline = min(deadline_ts, time.monotonic() + PHASE2_REFRESH_MAX_SECONDS)
    if time.monotonic() < deadline_ts - 60:
        refresh_incomplete_series(existing_series_rows, p2_deadline)
    elapsed_mins = (time.monotonic() - start_ts) / 60.0
    print(f"=== [SERIJE I CRTIĆI] Završeno za {elapsed_mins:.1f} min! Ukupno serija u katalogu: {len(seen_tmdb_series)} ===", flush=True)


if __name__ == "__main__":
    run_series_and_cartoons_sync()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
