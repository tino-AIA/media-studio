import os
import re
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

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

from sync_common import (
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_API_KEY,
    TMDB_BASE,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    extract_year_from_text,
    fetch_existing_catalog_state,
    get_tmdb_movie_details,
    is_future_release,
    safe_get,
    state_lock,
    supabase_upsert,
    translate_to_croatian,
)

# Fiksni kurirani popis 176 hollywoodskih franšiza (kategorije 1-7):
# (TMDB Collection ID ili 0 ako se razrješava po EN nazivu, Hrvatski naziv, Poredak, EN pojam za pretragu kolekcije)
CURATED_HOLLYWOOD_FRANCHISES = [
    # 1. Sci-Fi, svemir i distopija (31)
    (10, "Ratovi zvijezda (Star Wars)", 1, "Star Wars Collection"),
    (2344, "Matrix", 2, "The Matrix Collection"),
    (726871, "Dina (Dune)", 3, "Dune Collection"),
    (528, "Terminator", 4, "The Terminator Collection"),
    (8091, "Alien (Osmi putnik)", 5, "Alien Collection"),
    (399, "Predator", 6, "Predator Collection"),
    (8945, "Pobješnjeli Max (Mad Max)", 7, "Mad Max Collection"),
    (264, "Povratak u budućnost (Back to the Future)", 8, "Back to the Future Collection"),
    (1709, "Planet majmuna (Planet of the Apes)", 9, "Planet of the Apes Original Collection"),
    (422837, "Blade Runner", 10, "Blade Runner Collection"),
    (87096, "Avatar", 11, "Avatar Collection"),
    (151, "Star Trek (Zvjezdane staze)", 12, "Star Trek: The Original Series Collection"),
    (5547, "RoboCop", 13, "RoboCop Collection"),
    (86055, "Ljudi u crnom (Men in Black)", 14, "Men in Black Collection"),
    (131635, "Igre gladi (The Hunger Games)", 15, "The Hunger Games Collection"),
    (295130, "Labirint (The Maze Runner)", 16, "The Maze Runner Collection"),
    (283579, "Različita (Divergent)", 17, "The Divergent Series"),
    (2794, "Riddickove kronike (Riddick)", 18, "The Chronicles of Riddick Collection"),
    (63043, "Tron", 19, "TRON Collection"),
    (501040, "Cloverfield", 20, "Cloverfield Collection"),
    (521226, "Mjesto tišine (A Quiet Place)", 21, "A Quiet Place Collection"),
    (8650, "Transformeri (Transformers)", 22, "Transformers Collection"),
    (453993, "Bitka za Pacifik (Pacific Rim)", 23, "Pacific Rim Collection"),
    (535313, "MonsterVerse (Godzilla & Kong)", 24, "Godzilla Collection"),
    (374509, "Godzilla (Showa)", 25, "Godzilla (Showa) Collection"),
    (374512, "Godzilla (Millennium)", 26, "Godzilla (Millennium) Collection"),
    (0, "King Kong", 27, "King Kong Collection"),
    (0, "Zvjezdana vrata (Stargate)", 28, "Stargate Collection"),
    (10522, "Svemirski marinci (Starship Troopers)", 29, "Starship Troopers Collection"),
    (432, "Kocka (Cube)", 30, "Cube Collection"),
    (256322, "Purge (Pročišćenje)", 31, "The Purge Collection"),

    # 2. Superjunaci i stripovski univerzumi (25)
    (86311, "Osvetnici (Avengers)", 32, "The Avengers Collection"),
    (556, "Spider-Man", 33, "Spider-Man Collection"),
    (263, "Vitez tame (Batman / Dark Knight)", 34, "The Dark Knight Collection"),
    (8537, "Superman", 35, "Superman Collection"),
    (748, "X-Men", 36, "X-Men Collection"),
    (448150, "Deadpool", 37, "Deadpool Collection"),
    (0, "Wolverine", 38, "The Wolverine Collection"),
    (131292, "Iron Man", 39, "Iron Man Collection"),
    (131295, "Kapetan Amerika (Captain America)", 40, "Captain America Collection"),
    (131296, "Thor", 41, "Thor Collection"),
    (284433, "Čuvari galaksije (Guardians of the Galaxy)", 42, "Guardians of the Galaxy Collection"),
    (529892, "Black Panther", 43, "Black Panther Collection"),
    (618529, "Doktor Strange (Doctor Strange)", 44, "Doctor Strange Collection"),
    (422834, "Ant-Man", 45, "Ant-Man Collection"),
    (558216, "Venom", 46, "Venom Collection"),
    (9744, "Fantastična četvorka (Fantastic Four)", 47, "Fantastic Four Collection"),
    (468552, "Wonder Woman", 48, "Wonder Woman Collection"),
    (573693, "Aquaman", 49, "Aquaman Collection"),
    (0, "Odred otpisanih (Suicide Squad)", 50, "Suicide Squad Collection"),
    (735, "Blade", 51, "Blade Collection"),
    (17235, "Hellboy", 52, "Hellboy Collection"),
    (23456, "Sin City", 53, "Sin City Collection"),
    (230161, "Kick-Ass", 54, "Kick-Ass Collection"),
    (391860, "Kingsman", 55, "Kingsman Collection"),
    (1582, "Nindža kornjače (Teenage Mutant Ninja Turtles)", 56, "Teenage Mutant Ninja Turtles Collection"),

    # 3. Avantura i fantastika (25)
    (84, "Indiana Jones", 57, "Indiana Jones Collection"),
    (119, "Gospodar prstenova (The Lord of the Rings)", 58, "The Lord of the Rings Collection"),
    (121938, "Hobit (The Hobbit)", 59, "The Hobbit Collection"),
    (1241, "Harry Potter", 60, "Harry Potter Collection"),
    (435259, "Čudesne zvijeri (Fantastic Beasts)", 61, "Fantastic Beasts Collection"),
    (295, "Pirati s Kariba (Pirates of the Caribbean)", 62, "Pirates of the Caribbean Collection"),
    (328, "Jurski park / Jurski svijet (Jurassic Park)", 63, "Jurassic Park Collection"),
    (1733, "Mumija (The Mummy)", 64, "The Mummy Collection"),
    (420, "Kronike iz Narnije (The Chronicles of Narnia)", 65, "The Chronicles of Narnia Collection"),
    (52984, "Nacionalno blago (National Treasure)", 66, "National Treasure Collection"),
    (495527, "Jumanji", 67, "Jumanji Collection"),
    (85943, "Noć u muzeju (Night at the Museum)", 68, "Night at the Museum Collection"),
    (2467, "Tomb Raider", 69, "Tomb Raider Collection"),
    (9328, "Conan (Konan barbarin)", 70, "Conan the Barbarian Collection"),
    (8050, "Gorštak (Highlander)", 71, "Highlander Collection"),
    (1657, "Zorro", 72, "Zorro Collection"),
    (0, "Tarzan", 73, "Tarzan Collection"),
    (33514, "Sumrak saga (Twilight)", 74, "The Twilight Collection"),
    (2326, "Underworld (Podzemni svijet)", 75, "Underworld Collection"),
    (2980, "Istjerivači duhova (Ghostbusters)", 76, "Ghostbusters Collection"),
    (248534, "Gremlini (Gremlins)", 77, "Gremlins Collection"),
    (0, "Charlie i tvornica čokolade / Wonka", 78, "Charlie and the Chocolate Factory Collection"),
    (0, "Čarobnjak iz Oza / Wicked", 79, "The Wizard of Oz Collection"),
    (261590, "Alisa u zemlji čudesa (Alice in Wonderland)", 80, "Alice in Wonderland Collection"),
    (135483, "Percy Jackson", 81, "Percy Jackson Collection"),

    # 4. Akcija, špijunaža i borilački filmovi (35)
    (645, "James Bond (007)", 82, "James Bond Collection"),
    (87359, "Nemoguća misija (Mission: Impossible)", 83, "Mission: Impossible Collection"),
    (404609, "John Wick", 84, "John Wick Collection"),
    (1570, "Umri muški (Die Hard)", 85, "Die Hard Collection"),
    (9485, "Brzi i žestoki (Fast & Furious)", 86, "The Fast and the Furious Collection"),
    (31562, "Jason Bourne", 87, "The Bourne Collection"),
    (1575, "Rocky", 88, "Rocky Collection"),
    (553717, "Creed", 89, "Creed Collection"),
    (5039, "Rambo", 90, "Rambo Collection"),
    (126125, "Plaćenici (The Expendables)", 91, "The Expendables Collection"),
    (0, "96 sati (Taken)", 92, "Taken Collection"),
    (523855, "Pravednik (The Equalizer)", 93, "The Equalizer Collection"),
    (403374, "Jack Reacher", 94, "Jack Reacher Collection"),
    (0, "Jack Ryan", 95, "Jack Ryan Collection"),
    (531330, "Top Gun", 96, "Top Gun Collection"),
    (945, "Smrtonosno oružje (Lethal Weapon)", 97, "Lethal Weapon Collection"),
    (14890, "Zločesti dečki (Bad Boys)", 98, "Bad Boys Collection"),
    (90863, "Gas do daske (Rush Hour)", 99, "Rush Hour Collection"),
    (9518, "Transporter", 100, "The Transporter Collection"),
    (52785, "xXx", 101, "xXx Collection"),
    (61830, "Ubrzanje (Crank)", 102, "Crank Collection"),
    (184035, "Machete", 103, "Machete Collection"),
    (9649, "Desperado / El Mariachi", 104, "Mexico Trilogy"),
    (2883, "Kill Bill", 105, "Kill Bill Collection"),
    (10713, "Univerzalni vojnik (Universal Soldier)", 106, "Universal Soldier Collection"),
    (9887, "Krvavi sport (Bloodsport)", 107, "Bloodsport Collection"),
    (8580, "Karate Kid", 108, "The Karate Kid Collection"),
    (2345, "Brzina (Speed)", 109, "Speed Collection"),
    (115838, "Bijeg iz New Yorka / L.A.-a (Escape from New York)", 110, "Escape from New York Collection"),
    (10456, "Prljavi Harry (Dirty Harry)", 111, "Dirty Harry Collection"),
    (96665, "Death Wish (Posljednja želja)", 112, "Death Wish Collection"),
    (119674, "Smokey i Bandit", 113, "Smokey and the Bandit Collection"),
    (103372, "Cannonball Run", 114, "The Cannonball Run Collection"),
    (85861, "Beverly Hills Cop (Policajac s Beverly Hillsa)", 115, "Beverly Hills Cop Collection"),
    (9329, "48 sati (48 Hrs.)", 116, "48 Hrs. Collection"),

    # 5. Krimi, triler i drama (20)
    (230, "Kum (The Godfather)", 117, "The Godfather Collection"),
    (304, "Oceanovih 11 (Ocean's Trilogy)", 118, "Ocean's Collection"),
    (382685, "Majstori iluzije (Now You See Me)", 119, "Now You See Me Collection"),
    (544669, "Da Vincijev kod / Robert Langdon", 120, "Robert Langdon Collection"),
    (9743, "Hannibal Lecter (Kad jaganjci utihnu)", 121, "Hannibal Lecter Collection"),
    (722971, "Nož u leđa (Knives Out)", 122, "Knives Out Collection"),
    (221537, "Francuska veza (The French Connection)", 123, "The French Connection Collection"),
    (286023, "Kineska četvrt (Chinatown)", 124, "Chinatown Collection"),
    (115762, "Wall Street", 125, "Wall Street Collection"),
    (495149, "Sicario", 126, "Sicario Collection"),
    (451844, "Unbreakable / Split / Glass (Eastrail 177)", 127, "Eastrail 177 Trilogy"),
    (123800, "Prije svitanja (Before Trilogy)", 128, "The Before Collection"),
    (344830, "Pedeset nijansi (Fifty Shades)", 129, "Fifty Shades Collection"),
    (315595, "Magic Mike", 130, "Magic Mike Collection"),
    (91746, "Step Up", 131, "Step Up Collection"),
    (306008, "Pitch Perfect (Na putu do zvijezda)", 132, "Pitch Perfect Collection"),
    (456379, "Mamma Mia!", 133, "Mamma Mia! Collection"),
    (10455, "Bridget Jones", 134, "Bridget Jones Collection"),
    (9818, "Seks i grad (Sex and the City)", 135, "Sex and the City Collection"),
    (837007, "Downton Abbey", 136, "Downton Abbey Collection"),

    # 6. Komedija i obiteljski klasici (25)
    (9338, "Policijska akademija (Police Academy)", 137, "Police Academy Collection"),
    (37139, "Goli pištolj (The Naked Gun)", 138, "The Naked Gun Collection"),
    (91663, "Ima li pilota u avionu? (Airplane!)", 139, "Airplane! Collection"),
    (0, "Kakvi frajeri! (Hot Shots!)", 140, "Hot Shots! Collection"),
    (86119, "Mamurluk (The Hangover)", 141, "The Hangover Collection"),
    (51509, "Dozvola za brak (Meet the Parents / Fockers)", 142, "Meet the Parents Collection"),
    (9888, "Sam u kući (Home Alone)", 143, "Home Alone Collection"),
    (2806, "Američka pita (American Pie)", 144, "American Pie Collection"),
    (4246, "Mrak film (Scary Movie)", 145, "Scary Movie Collection"),
    (1006, "Austin Powers", 146, "Austin Powers Collection"),
    (937, "Pink Panther (Inspektor Clouseau)", 147, "The Pink Panther (Original) Collection"),
    (91698, "Glup i gluplji (Dumb and Dumber)", 148, "Dumb and Dumber Collection"),
    (3167, "Ace Ventura", 149, "Ace Ventura Collection"),
    (112399, "Wayneov svijet (Wayne's World)", 150, "Wayne's World Collection"),
    (91797, "Bill & Ted", 151, "Bill & Ted Collection"),
    (374511, "Zoolander", 152, "Zoolander Collection"),
    (227067, "Voditelj uzvraća udarac (Anchorman)", 153, "Anchorman Collection"),
    (212562, "21 Jump Street", 154, "Jump Street Collection"),
    (214626, "Ted", 155, "Ted Collection"),
    (11716, "Obitelj Addams (The Addams Family)", 156, "The Addams Family Collection"),
    (0, "Beethoven", 157, "Beethoven Collection"),
    (161766, "Obitelj Kremenko (The Flintstones)", 158, "The Flintstones Collection"),
    (20560, "Scooby-Doo", 159, "Scooby-Doo Collection"),
    (10453, "Garfield", 160, "Garfield Collection"),
    (720879, "Sonic (Jež Sonic)", 161, "Sonic the Hedgehog Collection"),

    # 7. Kultni horori i trileri (15)
    (2602, "Krik (Scream)", 162, "Scream Collection"),
    (656, "Slagalica strave (Saw)", 163, "Saw Collection"),
    (91361, "Noć vještica (Halloween)", 164, "Halloween Collection"),
    (8581, "Strava u Ulici brijestova (A Nightmare on Elm Street)", 165, "A Nightmare on Elm Street Collection"),
    (9735, "Petak 13. (Friday the 13th)", 166, "Friday the 13th Collection"),
    (313086, "Prizivanja (The Conjuring Universe)", 167, "The Conjuring Collection"),
    (228446, "Insidious (Podmuklo)", 168, "Insidious Collection"),
    (477962, "Ono (It)", 169, "It Collection"),
    (12263, "Egzorcist (The Exorcist)", 170, "The Exorcist Collection"),
    (10919, "Pretkazanje (The Omen)", 171, "The Omen Collection"),
    (8864, "Put bez povratka (Final Destination)", 172, "Final Destination Collection"),
    (17255, "Resident Evil", 173, "Resident Evil Collection"),
    (1565, "28 dana kasnije (28 Days Later)", 174, "28 Days/Weeks Later Collection"),
    (304378, "Zora živih mrtvaca (Romero Dead Series)", 175, "Living Dead Collection"),
    (9332, "Drhtaji (Tremors)", 176, "Tremors Collection"),
]

# Dodatni ručno uključeni TMDB ID-jevi za specifične franšize (npr. Dina 1984 + 2021 + 2024, Men in Black + International)
EXTRA_FRANCHISE_TMDB_IDS = {
    726871: [841, 438631, 693134],
    86055: [607, 608, 41154, 479455],
}

MIN_LIVE_ACTION_MOVIES_PER_FRANCHISE = 2
MAX_SYNC_DURATION_SECONDS = 45 * 60
NON_FEATURE_TITLE_RE = re.compile(r"(?i)\b(?:stand[\s-]*up|specijali?\s+uživo|live\s+at|concert|tour)\b")


def is_live_action_feature(details):
    """Vraća True isključivo za dugometražne igrane filmove (bez animacije, dokumentaraca, stand-upa i kratkih filmova)."""
    if not details:
        return False
    g_ids = set(details.get("genre_ids") or [])
    if 16 in g_ids or 99 in g_ids or 10402 in g_ids:
        return False
    title_blob = f"{details.get('hr_title') or ''} {details.get('orig_title') or ''}"
    if NON_FEATURE_TITLE_RE.search(title_blob):
        return False
    rt = int(details.get("runtime") or 0)
    if 0 < rt < 55:
        return False
    return True


def supabase_delete_franchise_movies(franchise_db_id):
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return
    url = f"{SUPABASE_URL}/rest/v1/franchise_movies?franchise_id=eq.{franchise_db_id}"
    try:
        requests.delete(
            url,
            headers={
                "apikey": SUPABASE_SERVICE_KEY,
                "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
            },
            timeout=(5, 15),
        )
    except Exception:
        pass


def supabase_delete_franchise_by_collection_id(tmdb_collection_id):
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/franchises",
            params={"select": "id", "tmdb_collection_id": f"eq.{tmdb_collection_id}"},
            headers={
                "apikey": SUPABASE_SERVICE_KEY,
                "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
            },
            timeout=(5, 15),
        )
        for row in (r.json() or []):
            fid = row.get("id")
            if fid:
                supabase_delete_franchise_movies(fid)
        requests.delete(
            f"{SUPABASE_URL}/rest/v1/franchises?tmdb_collection_id=eq.{tmdb_collection_id}",
            headers={
                "apikey": SUPABASE_SERVICE_KEY,
                "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
            },
            timeout=(5, 15),
        )
    except Exception:
        pass


def resolve_collection_id_by_name(en_query):
    if not en_query:
        return 0
    res = safe_get(
        f"{TMDB_BASE}/search/collection",
        {"api_key": TMDB_API_KEY, "query": en_query, "language": "en-US"},
    )
    results = (res or {}).get("results") or []
    if not results:
        return 0
    return int(results[0].get("id") or 0)


def fetch_tmdb_collection_info(collection_id, custom_hr_name="", en_search_hint=""):
    cid = int(collection_id or 0)
    if cid <= 0 and en_search_hint:
        cid = resolve_collection_id_by_name(en_search_hint)
    if cid <= 0:
        return None

    data = safe_get(
        f"{TMDB_BASE}/collection/{cid}",
        {"api_key": TMDB_API_KEY, "language": "hr-HR"},
    )
    en_data = safe_get(
        f"{TMDB_BASE}/collection/{cid}",
        {"api_key": TMDB_API_KEY, "language": "en-US"},
    )
    if not data and not en_data:
        return None

    src = data or en_data
    raw_name = (src.get("name") or (en_data or {}).get("name") or "").strip()

    clean_name = custom_hr_name.strip()
    if not clean_name:
        base_n = re.sub(
            r"(?i)[\s\-–—:]*(?:collection|kolekcija|trilogy|trilogija|saga|anthology|series)$",
            "",
            raw_name,
        ).strip(" -–—:")
        translated = translate_to_croatian(base_n) if base_n else raw_name
        clean_name = translated.strip(" -–—:")

    overview = ((data or {}).get("overview") or "").strip()
    if not overview:
        en_ov = ((en_data or {}).get("overview") or "").strip()
        if en_ov:
            overview = translate_to_croatian(en_ov)

    poster_path = src.get("poster_path") or (en_data or {}).get("poster_path") or ""
    backdrop_path = src.get("backdrop_path") or (en_data or {}).get("backdrop_path") or ""

    parts_map = {}
    for p in ((data or {}).get("parts") or []) + ((en_data or {}).get("parts") or []):
        mid = int(p.get("id") or 0)
        if mid > 0 and mid not in parts_map:
            parts_map[mid] = p

    return {
        "collection_id": cid,
        "name": clean_name,
        "description_hr": overview,
        "poster_url": f"{TMDB_IMG_POSTER}{poster_path}" if poster_path else "",
        "backdrop_url": f"{TMDB_IMG_BACKDROP}{backdrop_path}" if backdrop_path else "",
        "parts": list(parts_map.values()),
    }


def run_franchises_sync():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_SYNC_DURATION_SECONDS
    print("=== [FRANŠIZE] Sinkronizacija fiksnog popisa hollywoodskih franšiza iz Supabase kataloga ===", flush=True)

    # Ukloni stari pogrešni zapis za Suicide Squad (531241 je bio Spider-Man MCU)
    supabase_delete_franchise_by_collection_id(531241)

    _, _, _, all_movie_rows = fetch_existing_catalog_state("movie")

    catalog_by_tmdb = {}
    for r in all_movie_rows:
        if not r.get("is_valid", True):
            continue
        mid = int(r.get("tmdb_id") or 0)
        s_url = str(r.get("stream_url") or "")
        if mid <= 0 or not s_url:
            continue
        is_mp4 = 1 if s_url.lower().split("?")[0].endswith((".mp4", ".m4v")) else 0
        rank_key = (is_mp4, float(r.get("popularity_score") or 0.0))
        prev = catalog_by_tmdb.get(mid)
        if prev is None or rank_key > prev[0]:
            catalog_by_tmdb[mid] = (rank_key, r)
    catalog_by_tmdb = {mid: item[1] for mid, item in catalog_by_tmdb.items()}

    print(f"  Aktivnih jedinstvenih filmova u bazi: {len(catalog_by_tmdb)}.", flush=True)
    print(f"  Kuriranih hollywoodskih franšiza na popisu: {len(CURATED_HOLLYWOOD_FRANCHISES)}.", flush=True)

    synced_franchises = [0]
    total_linked_movies = [0]

    def process_franchise(target):
        if time.monotonic() > deadline_ts:
            return ""
        cid, custom_name, sort_idx, en_hint = target
        col_info = fetch_tmdb_collection_info(cid, custom_name, en_hint)
        if not col_info:
            return ""

        resolved_cid = col_info["collection_id"]
        candidate_mids = []
        for p in col_info["parts"]:
            if not is_future_release(p.get("release_date") or ""):
                candidate_mids.append(int(p["id"]))
        for extra_mid in EXTRA_FRANCHISE_TMDB_IDS.get(resolved_cid, []):
            if extra_mid not in candidate_mids:
                candidate_mids.append(extra_mid)

        available_mids = [m for m in candidate_mids if m in catalog_by_tmdb]
        if len(available_mids) < MIN_LIVE_ACTION_MOVIES_PER_FRANCHISE:
            return ""

        live_action_entries = []
        for mid in available_mids:
            cat_row = catalog_by_tmdb[mid]
            det = get_tmdb_movie_details(mid)
            if not is_live_action_feature(det):
                continue

            rel_year = extract_year_from_text(det.get("release_date") or "") or int(cat_row.get("release_year") or 0)
            title_hr = det.get("hr_title") or cat_row.get("title") or ""
            poster_url = (
                f"{TMDB_IMG_POSTER}{det['poster_path']}"
                if det.get("poster_path")
                else (cat_row.get("poster_url") or "")
            )
            backdrop_url = (
                f"{TMDB_IMG_BACKDROP}{det['backdrop_path']}"
                if det.get("backdrop_path")
                else (cat_row.get("backdrop_url") or "")
            )
            live_action_entries.append({
                "tmdb_id": mid,
                "title": title_hr,
                "release_year": rel_year,
                "stream_url": cat_row["stream_url"],
                "poster_url": poster_url,
                "backdrop_url": backdrop_url,
                "description_hr": det.get("overview_hr") or (cat_row.get("description_hr") or ""),
                "rating": round(float(det.get("vote_average") or 0.0), 1),
            })

        if len(live_action_entries) < MIN_LIVE_ACTION_MOVIES_PER_FRANCHISE:
            return ""

        live_action_entries.sort(key=lambda x: (x["release_year"] or 9999, x["tmdb_id"]))

        col_poster = col_info["poster_url"] or live_action_entries[0]["poster_url"]
        col_backdrop = col_info["backdrop_url"] or live_action_entries[0]["backdrop_url"]

        saved_f = supabase_upsert(
            "franchises",
            [{
                "tmdb_collection_id": resolved_cid,
                "name": col_info["name"],
                "description_hr": col_info["description_hr"],
                "poster_url": col_poster,
                "backdrop_url": col_backdrop,
                "movie_count": len(live_action_entries),
                "sort_order": sort_idx,
            }],
            "tmdb_collection_id",
        )
        if not saved_f:
            return ""

        franchise_db_id = saved_f[0]["id"]
        supabase_delete_franchise_movies(franchise_db_id)

        fm_rows = []
        for order_i, item in enumerate(live_action_entries, start=1):
            fm_rows.append({
                "franchise_id": franchise_db_id,
                "tmdb_id": item["tmdb_id"],
                "title": item["title"],
                "release_year": item["release_year"],
                "stream_url": item["stream_url"],
                "poster_url": item["poster_url"],
                "backdrop_url": item["backdrop_url"],
                "description_hr": item["description_hr"],
                "rating": item["rating"],
                "chronological_order": order_i,
            })

        supabase_upsert("franchise_movies", fm_rows, "franchise_id,tmdb_id")
        with state_lock:
            synced_franchises[0] += 1
            total_linked_movies[0] += len(fm_rows)

        titles_preview = ", ".join(f"{x['title']} ({x['release_year']})" for x in live_action_entries[:4])
        if len(live_action_entries) > 4:
            titles_preview += f" ... (+{len(live_action_entries) - 4})"
        return f"  + {col_info['name']}: {len(fm_rows)} igranih filmova [{titles_preview}]"

    with ThreadPoolExecutor(max_workers=16) as pool:
        futures = [pool.submit(process_franchise, t) for t in CURATED_HOLLYWOOD_FRANCHISES]
        for fut in as_completed(futures):
            try:
                msg = fut.result()
                if msg:
                    print(msg, flush=True)
            except Exception:
                pass

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [FRANŠIZE] Završeno za {elapsed:.1f} min! Sinkronizirano {synced_franchises[0]} hollywoodskih franšiza "
        f"({total_linked_movies[0]} povezanih filmova). ===",
        flush=True,
    )


if __name__ == "__main__":
    run_franchises_sync()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
