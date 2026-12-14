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
        kwargs["timeout"] = (6, 25)
        return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)
    t = kwargs.get("timeout")
    if t is None or (isinstance(t, (int, float)) and t < 6):
        kwargs["timeout"] = (5, 12)
    return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)


def _enforced_api_request(method, url, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (6, 25)
        return _ORIG_API_REQUEST(method, url, **kwargs)
    t = kwargs.get("timeout")
    if t is None or (isinstance(t, (int, float)) and t < 6):
        kwargs["timeout"] = (5, 12)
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

# Fiksni kurirani popis hollywoodskih franšiza:
# (TMDB Collection ID ili 0 ako se razrješava po EN nazivu, Hrvatski naziv, Poredak, EN pojam za pretragu kolekcije)
CURATED_HOLLYWOOD_FRANCHISES = [
    # 1. Sci-Fi, svemir i distopija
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
    (161766, "Gamera (Showa)", 27, "Gamera Collection"),
    (0, "King Kong", 28, "King Kong Collection"),
    (0, "Zvjezdana vrata (Stargate)", 29, "Stargate Collection"),
    (10522, "Svemirski marinci (Starship Troopers)", 30, "Starship Troopers Collection"),
    (432, "Kocka (Cube)", 31, "Cube Collection"),
    (256322, "Purge (Pročišćenje)", 32, "The Purge Collection"),

    # 2. Superjunaci i stripovski univerzumi
    (86311, "Osvetnici (Avengers)", 33, "The Avengers Collection"),
    (556, "Spider-Man", 34, "Spider-Man Collection"),
    (263, "Vitez tame (Batman / Dark Knight)", 35, "The Dark Knight Collection"),
    (8537, "Superman", 36, "Superman Collection"),
    (748, "X-Men", 37, "X-Men Collection"),
    (448150, "Deadpool", 38, "Deadpool Collection"),
    (0, "Wolverine", 39, "The Wolverine Collection"),
    (131292, "Iron Man", 40, "Iron Man Collection"),
    (131295, "Kapetan Amerika (Captain America)", 41, "Captain America Collection"),
    (131296, "Thor", 42, "Thor Collection"),
    (284433, "Čuvari galaksije (Guardians of the Galaxy)", 43, "Guardians of the Galaxy Collection"),
    (529892, "Black Panther", 44, "Black Panther Collection"),
    (618529, "Doktor Strange (Doctor Strange)", 45, "Doctor Strange Collection"),
    (422834, "Ant-Man", 46, "Ant-Man Collection"),
    (558216, "Venom", 47, "Venom Collection"),
    (9744, "Fantastična četvorka (Fantastic Four)", 48, "Fantastic Four Collection"),
    (468552, "Wonder Woman", 49, "Wonder Woman Collection"),
    (573693, "Aquaman", 50, "Aquaman Collection"),
    (0, "Odred otpisanih (Suicide Squad)", 51, "Suicide Squad Collection"),
    (735, "Blade", 52, "Blade Collection"),
    (17235, "Hellboy", 53, "Hellboy Collection"),
    (23456, "Sin City", 54, "Sin City Collection"),
    (230161, "Kick-Ass", 55, "Kick-Ass Collection"),
    (391860, "Kingsman", 56, "Kingsman Collection"),
    (1582, "Nindža kornjače (Teenage Mutant Ninja Turtles)", 57, "Teenage Mutant Ninja Turtles Collection"),

    # 3. Avantura i fantastika
    (84, "Indiana Jones", 58, "Indiana Jones Collection"),
    (119, "Gospodar prstenova (The Lord of the Rings)", 59, "The Lord of the Rings Collection"),
    (121938, "Hobit (The Hobbit)", 60, "The Hobbit Collection"),
    (1241, "Harry Potter", 61, "Harry Potter Collection"),
    (435259, "Čudesne zvijeri (Fantastic Beasts)", 62, "Fantastic Beasts Collection"),
    (295, "Pirati s Kariba (Pirates of the Caribbean)", 63, "Pirates of the Caribbean Collection"),
    (328, "Jurski park / Jurski svijet (Jurassic Park)", 64, "Jurassic Park Collection"),
    (1733, "Mumija (The Mummy)", 65, "The Mummy Collection"),
    (420, "Kronike iz Narnije (The Chronicles of Narnia)", 66, "The Chronicles of Narnia Collection"),
    (52984, "Nacionalno blago (National Treasure)", 67, "National Treasure Collection"),
    (495527, "Jumanji", 68, "Jumanji Collection"),
    (85943, "Noć u muzeju (Night at the Museum)", 69, "Night at the Museum Collection"),
    (2467, "Tomb Raider", 70, "Tomb Raider Collection"),
    (9328, "Conan (Konan barbarin)", 71, "Conan the Barbarian Collection"),
    (8050, "Gorštak (Highlander)", 72, "Highlander Collection"),
    (1657, "Zorro", 73, "Zorro Collection"),
    (0, "Tarzan", 74, "Tarzan Collection"),
    (33514, "Sumrak saga (Twilight)", 75, "The Twilight Collection"),
    (2326, "Underworld (Podzemni svijet)", 76, "Underworld Collection"),
    (2980, "Istjerivači duhova (Ghostbusters)", 77, "Ghostbusters Collection"),
    (248534, "Gremlini (Gremlins)", 78, "Gremlins Collection"),
    (0, "Charlie i tvornica čokolade / Wonka", 79, "Charlie and the Chocolate Factory Collection"),
    (0, "Čarobnjak iz Oza / Wicked", 80, "The Wizard of Oz Collection"),
    (0, "Alisa u zemlji čudesa (Alice in Wonderland)", 81, "Alice in Wonderland Collection"),
    (135483, "Percy Jackson", 82, "Percy Jackson Collection"),

    # 4. Akcija, špijunaža i borilački filmovi
    (645, "James Bond (007)", 83, "James Bond Collection"),
    (87359, "Nemoguća misija (Mission: Impossible)", 84, "Mission: Impossible Collection"),
    (404609, "John Wick", 85, "John Wick Collection"),
    (1570, "Umri muški (Die Hard)", 86, "Die Hard Collection"),
    (9485, "Brzi i žestoki (Fast & Furious)", 87, "The Fast and the Furious Collection"),
    (31562, "Jason Bourne", 88, "The Bourne Collection"),
    (1575, "Rocky", 89, "Rocky Collection"),
    (553717, "Creed", 90, "Creed Collection"),
    (5039, "Rambo", 91, "Rambo Collection"),
    (126125, "Plaćenici (The Expendables)", 92, "The Expendables Collection"),
    (0, "96 sati (Taken)", 93, "Taken Collection"),
    (523855, "Pravednik (The Equalizer)", 94, "The Equalizer Collection"),
    (403374, "Jack Reacher", 95, "Jack Reacher Collection"),
    (0, "Jack Ryan", 96, "Jack Ryan Collection"),
    (531330, "Top Gun", 97, "Top Gun Collection"),
    (945, "Smrtonosno oružje (Lethal Weapon)", 98, "Lethal Weapon Collection"),
    (14890, "Zločesti dečki (Bad Boys)", 99, "Bad Boys Collection"),
    (90863, "Gas do daske (Rush Hour)", 100, "Rush Hour Collection"),
    (9518, "Transporter", 101, "The Transporter Collection"),
    (52785, "xXx", 102, "xXx Collection"),
    (61830, "Ubrzanje (Crank)", 103, "Crank Collection"),
    (184035, "Machete", 104, "Machete Collection"),
    (9649, "Desperado / El Mariachi", 105, "Mexico Trilogy"),
    (2883, "Kill Bill", 106, "Kill Bill Collection"),
    (10713, "Univerzalni vojnik (Universal Soldier)", 107, "Universal Soldier Collection"),
    (9887, "Krvavi sport (Bloodsport)", 108, "Bloodsport Collection"),
    (8580, "Karate Kid", 109, "The Karate Kid Collection"),
    (2345, "Brzina (Speed)", 110, "Speed Collection"),
    (115838, "Bijeg iz New Yorka / L.A.-a (Escape from New York)", 111, "Escape from New York Collection"),
    (10456, "Prljavi Harry (Dirty Harry)", 112, "Dirty Harry Collection"),
    (96665, "Death Wish (Posljednja želja)", 113, "Death Wish Collection"),
    (0, "Smokey i Bandit", 114, "Smokey and the Bandit Collection"),
    (0, "Cannonball Run", 115, "The Cannonball Run Collection"),
    (85861, "Beverly Hills Cop (Policajac s Beverly Hillsa)", 116, "Beverly Hills Cop Collection"),
    (9329, "48 sati (48 Hrs.)", 117, "48 Hrs. Collection"),

    # 5. Krimi, triler i drama
    (230, "Kum (The Godfather)", 118, "The Godfather Collection"),
    (304, "Oceanovih 11 (Ocean's Trilogy)", 119, "Ocean's Collection"),
    (382685, "Majstori iluzije (Now You See Me)", 120, "Now You See Me Collection"),
    (544669, "Da Vincijev kod / Robert Langdon", 121, "Robert Langdon Collection"),
    (9743, "Hannibal Lecter (Kad jaganjci utihnu)", 122, "Hannibal Lecter Collection"),
    (722971, "Nož u leđa (Knives Out)", 123, "Knives Out Collection"),
    (115776, "Francuska veza (The French Connection)", 124, "The French Connection Collection"),
    (286035, "Kineska četvrt (Chinatown)", 125, "Chinatown Collection"),
    (115762, "Wall Street", 126, "Wall Street Collection"),
    (495149, "Sicario", 127, "Sicario Collection"),
    (451844, "Unbreakable / Split / Glass (Eastrail 177)", 128, "Eastrail 177 Trilogy"),
    (123800, "Prije svitanja (Before Trilogy)", 129, "The Before Collection"),
    (344830, "Pedeset nijansi (Fifty Shades)", 130, "Fifty Shades Collection"),
    (315595, "Magic Mike", 131, "Magic Mike Collection"),
    (91746, "Step Up", 132, "Step Up Collection"),
    (306008, "Pitch Perfect (Na putu do zvijezda)", 133, "Pitch Perfect Collection"),
    (456379, "Mamma Mia!", 134, "Mamma Mia! Collection"),
    (0, "Bridget Jones", 135, "Bridget Jones Collection"),
    (9818, "Seks i grad (Sex and the City)", 136, "Sex and the City Collection"),
    (837007, "Downton Abbey", 137, "Downton Abbey Collection"),

    # 6. Komedija i obiteljski klasici
    (9338, "Policijska akademija (Police Academy)", 138, "Police Academy Collection"),
    (37139, "Goli pištolj (The Naked Gun)", 139, "The Naked Gun Collection"),
    (91663, "Ima li pilota u avionu? (Airplane!)", 140, "Airplane! Collection"),
    (0, "Kakvi frajeri! (Hot Shots!)", 141, "Hot Shots! Collection"),
    (86119, "Mamurluk (The Hangover)", 142, "The Hangover Collection"),
    (51509, "Dozvola za brak (Meet the Parents / Fockers)", 143, "Meet the Parents Collection"),
    (9888, "Sam u kući (Home Alone)", 144, "Home Alone Collection"),
    (2806, "Američka pita (American Pie)", 145, "American Pie Collection"),
    (4246, "Mrak film (Scary Movie)", 146, "Scary Movie Collection"),
    (1006, "Austin Powers", 147, "Austin Powers Collection"),
    (937, "Pink Panther (Inspektor Clouseau)", 148, "The Pink Panther (Original) Collection"),
    (103372, "Mr. Bean", 149, "Mr. Bean Collection"),
    (91698, "Glup i gluplji (Dumb and Dumber)", 150, "Dumb and Dumber Collection"),
    (3167, "Ace Ventura", 151, "Ace Ventura Collection"),
    (112399, "Wayneov svijet (Wayne's World)", 152, "Wayne's World Collection"),
    (91797, "Bill & Ted", 153, "Bill & Ted Collection"),
    (374511, "Godzilla (Heisei)", 26, "Godzilla (Heisei) Collection"),
    (0, "Zoolander", 154, "Zoolander Collection"),
    (227067, "Voditelj uzvraća udarac (Anchorman)", 155, "Anchorman Collection"),
    (212562, "21 Jump Street", 156, "Jump Street Collection"),
    (214626, "Ted", 157, "Ted Collection"),
    (11716, "Obitelj Addams (The Addams Family)", 158, "The Addams Family Collection"),
    (0, "Beethoven", 159, "Beethoven Collection"),
    (0, "Obitelj Kremenko (The Flintstones)", 160, "The Flintstones Collection"),
    (20560, "Scooby-Doo", 161, "Scooby-Doo Collection"),
    (0, "Garfield", 162, "Garfield Collection"),
    (720879, "Sonic (Jež Sonic)", 163, "Sonic the Hedgehog Collection"),

    # 7. Kultni horori i trileri
    (2602, "Krik (Scream)", 164, "Scream Collection"),
    (656, "Slagalica strave (Saw)", 165, "Saw Collection"),
    (91361, "Noć vještica (Halloween)", 166, "Halloween Collection"),
    (8581, "Strava u Ulici brijestova (A Nightmare on Elm Street)", 167, "A Nightmare on Elm Street Collection"),
    (9735, "Petak 13. (Friday the 13th)", 168, "Friday the 13th Collection"),
    (10455, "Dječja igra (Chucky / Child's Play)", 169, "Child's Play Collection"),
    (119674, "Psiho (Psycho)", 170, "The Psycho Collection"),
    (10453, "Poltergeist", 171, "The Poltergeist Collection"),
    (261590, "Noć živih mrtvaca (Living Dead)", 172, "Living Dead Collection"),
    (313086, "Prizivanja (The Conjuring Universe)", 173, "The Conjuring Collection"),
    (228446, "Insidious (Podmuklo)", 174, "Insidious Collection"),
    (477962, "Ono (It)", 175, "It Collection"),
    (12263, "Egzorcist (The Exorcist)", 176, "The Exorcist Collection"),
    (10919, "Pretkazanje (The Omen)", 177, "The Omen Collection"),
    (8864, "Put bez povratka (Final Destination)", 178, "Final Destination Collection"),
    (17255, "Resident Evil", 179, "Resident Evil Collection"),
    (1565, "28 dana kasnije (28 Days Later)", 180, "28 Days/Weeks Later Collection"),
    (9332, "Drhtaji (Tremors)", 181, "Tremors Collection"),
]

# Dodatni ručno uključeni TMDB ID-jevi za spin-offove, samostalne filmove i povezane nastavke po franšizama
EXTRA_FRANCHISE_TMDB_IDS = {
    10: [12180, 330459, 348350, 1228246],  # Star Wars: The Clone Wars, Rogue One, Solo, The Mandalorian and Grogu
    8091: [70981, 126889, 395, 440],  # Alien: Prometheus, Alien: Covenant, Alien vs. Predator, AVPR
    748: [2080, 76170, 263115, 340102],  # X-Men: X-Men Origins Wolverine, The Wolverine, Logan, The New Mutants
    9485: [384018],  # Fast & Furious: Hobbs & Shaw
    313086: [250546, 396422, 521029, 439079, 968051, 480414],  # Conjuring Universe: Annabelle 1-3, The Nun 1-2, La Llorona
    404609: [541671],  # John Wick: Ballerina
    304: [402900],  # Ocean's: Ocean's 8
    656: [602734],  # Saw: Spiral
    8945: [786892],  # Mad Max: Furiosa
    1575: [312221, 480530, 677179],  # Rocky: Creed I, II, III
    1709: [869, 61791, 119450, 281338, 653346],  # Planet of the Apes: 2001 + Rise/Dawn/War/Kingdom
    151: [193, 199, 200, 201, 13475, 54138, 188927],  # Star Trek: TNG + Kelvin Timeline
    556: [1930, 102382, 315635, 429617, 634649],  # Spider-Man: Amazing + MCU
    263: [268, 364, 414, 415, 414906],  # Batman: 1989-1997 + The Batman
    2980: [43074],  # Ghostbusters (2016)
    8580: [38575, 1011477],  # Karate Kid (2010) + Karate Kid: Legends
    726871: [841, 438631, 693134],
    87096: [19995, 76600, 83533],
    86055: [607, 608, 41154, 479455],
}

# Dugometražni animirani kanonski filmovi koji pripadaju glavnim franšizama (npr. Star Wars: Ratovi klonova 2008)
ALLOWED_ANIMATED_FRANCHISE_TMDB_IDS = {12180}

# Kronološki poredak radnje (od najranijeg do najkasnijeg događanja u priči)
FRANCHISE_STORY_ORDER_TMDB_IDS = {
    10: [  # Star Wars (kronološki poredak radnje)
        1893,     # Epizoda I – Fantomska prijetnja (32 BBY)
        1894,     # Epizoda II – Klonovi napadaju (22 BBY)
        12180,    # Ratovi klonova / The Clone Wars (22 BBY)
        1895,     # Epizoda III – Osveta Sitha (19 BBY)
        348350,   # Solo: Priča iz Ratova zvijezda (10 BBY)
        330459,   # Rogue One: Priča iz Ratova zvijezda (0 BBY)
        11,       # Epizoda IV – Nova nada (0 BBY/ABY)
        1891,     # Epizoda V – Imperij uzvraća udarac (3 ABY)
        1892,     # Epizoda VI – Povratak Jedija (4 ABY)
        1228246,  # The Mandalorian i Grogu (9 ABY)
        140607,   # Epizoda VII – Sila se budi (34 ABY)
        181808,   # Epizoda VIII – Posljednji Jedi (34 ABY)
        181812,   # Epizoda IX – Uspon Skywalkera (35 ABY)
    ],
    8091: [  # Alien (kronološki)
        395, 440, 70981, 126889, 348, 945961, 679, 8077, 8078
    ],
    399: [  # Predator (kronološki: Prey 1719 -> Predator -> Predator 2 -> Predators -> The Predator -> Badlands)
        766507, 106, 169, 34851, 346910, 1242898
    ],
    9485: [  # Fast & Furious (Tokyo Drift nakon 6. dijela, Hobbs & Shaw nakon 8. dijela)
        9799, 584, 13804, 51497, 82992, 9615, 168259, 337339, 384018, 385128, 385687
    ],
    313086: [  # Conjuring Universe (kronološki: The Nun -> Annabelle Creation -> Nun II -> Annabelle -> Conjuring 1-4)
        439079, 396422, 968051, 250546, 138843, 521029, 480414, 259693, 423108, 1038392
    ],
    84: [  # Indiana Jones (Temple of Doom 1935 -> Raiders 1936 -> Last Crusade 1938 -> Crystal Skull 1957 -> Dial of Destiny 1969)
        87, 85, 89, 217, 335977
    ],
    535313: [  # MonsterVerse (Kong: Skull Island 1973 -> Godzilla 2014 -> King of the Monsters -> Godzilla vs. Kong -> New Empire)
        293167, 124905, 373571, 399566, 823464
    ],
    748: [  # X-Men (kronološki)
        49538, 2080, 246655, 320288, 36657, 36658, 36668, 76170, 127585, 340102, 263115
    ],
    8945: [  # Mad Max (Furiosa prije Fury Road)
        9659, 8810, 9355, 786892, 76341
    ],
    404609: [  # John Wick (Ballerina između 3 i 4)
        245891, 324552, 458156, 541671, 603692
    ],
}

# Posebna izdanja (npr. Dune 1984 Alternative Edition Redux / The Complete Saga) povezana po archive_id-u
SPECIAL_FRANCHISE_ARCHIVE_EDITIONS = {
    726871: [
        {
            "synthetic_tmdb_id": -84101,
            "base_tmdb_id": 841,
            "archive_ids": [
                "dune-1984-alternative-edition-redux-edited-by-spicediver-multiple-subs-4-k-up",
                "dune-1984-alternative-edition-redux-fanedit-mkv-flac-subs",
            ],
            "title": "Dina: Alternative Edition Redux (Spicediver)",
            "release_year": 1984,
            "description_hr": "Proširena i restaurirana alternativna montaža kultnog SF spektakla Davida Lyncha iz 1984. godine (Spicediver Redux izdanje, 179 min).",
        },
        {
            "synthetic_tmdb_id": -84102,
            "base_tmdb_id": 841,
            "archive_ids": [
                "DuneTheCompleteSagaVimeo",
            ],
            "title": "Dina: The Complete Saga (Extended TV verzija)",
            "release_year": 1984,
            "description_hr": "Proširena televizijska verzija filma Dina iz 1984. godine s dodatnim scenama i naracijom (183 min).",
        },
    ]
}

MIN_LIVE_ACTION_MOVIES_PER_FRANCHISE = 2
MAX_SYNC_DURATION_SECONDS = 45 * 60
NON_FEATURE_TITLE_RE = re.compile(r"(?i)\b(?:stand[\s-]*up|specijali?\s+uživo|live\s+at|concert|tour)\b")


def is_live_action_feature(details, tmdb_id=0):
    """Vraća True za dugometražne igrane filmove te izričito odobrene kanonske animirane filmove franšize (npr. Ratovi klonova)."""
    if not details:
        return False
    mid = int(tmdb_id or details.get("id") or 0)
    g_ids = set(details.get("genre_ids") or [])
    if 99 in g_ids or 10402 in g_ids:
        return False
    if 16 in g_ids and mid not in ALLOWED_ANIMATED_FRANCHISE_TMDB_IDS:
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
                **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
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
                **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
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
                **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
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
    q_norm = re.sub(r"[^a-z0-9]+", " ", en_query.lower().replace("collection", "")).strip()
    for item in results:
        cand_name = (item.get("name") or "").lower()
        c_norm = re.sub(r"[^a-z0-9]+", " ", cand_name.replace("collection", "")).strip()
        if q_norm and (q_norm == c_norm or q_norm in c_norm or c_norm in q_norm):
            return int(item.get("id") or 0)
    return int(results[0].get("id") or 0)


def collection_matches_expected(en_actual_name, en_hint):
    """Provjerava podudara li se stvarni TMDB naziv kolekcije s očekivanim engleskim pojmom."""
    if not en_actual_name or not en_hint:
        return True
    stop = {"the", "a", "an", "of", "and", "collection", "trilogy", "series", "saga", "original", "showa", "millennium"}
    t1 = {w for w in re.split(r"[^a-z0-9]+", en_actual_name.lower()) if w and w not in stop}
    t2 = {w for w in re.split(r"[^a-z0-9]+", en_hint.lower()) if w and w not in stop}
    if not t1 or not t2:
        return True
    return bool(t1 & t2)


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
    en_actual_name = ((en_data or {}).get("name") or src.get("name") or "").strip()
    if en_search_hint and not collection_matches_expected(en_actual_name, en_search_hint):
        if int(collection_id or 0) > 0:
            fallback_cid = resolve_collection_id_by_name(en_search_hint)
            if fallback_cid > 0 and fallback_cid != cid:
                return fetch_tmdb_collection_info(fallback_cid, custom_hr_name, en_search_hint)
        return None

    raw_name = (src.get("name") or en_actual_name).strip()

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

    # Ukloni stari pogrešni zapis za Suicide Squad i duplicirani Romero Living Dead (304378)
    supabase_delete_franchise_by_collection_id(531241)
    supabase_delete_franchise_by_collection_id(304378)

    _, _, _, all_movie_rows = fetch_existing_catalog_state("movie")
    _, _, _, all_cartoon_rows = fetch_existing_catalog_state("cartoon")
    all_movie_rows = list(all_movie_rows) + [
        c for c in all_cartoon_rows if int(c.get("tmdb_id") or 0) in ALLOWED_ANIMATED_FRANCHISE_TMDB_IDS
    ]

    catalog_by_tmdb = {}
    catalog_by_archive_id = {}
    for r in all_movie_rows:
        aid = str(r.get("archive_id") or "").strip()
        s_url_any = str(r.get("stream_url") or "")
        if aid and s_url_any.startswith("http"):
            catalog_by_archive_id[aid] = r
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

    existing_fm_by_cid = {}
    try:
        headers_sb = {
            "apikey": SUPABASE_SERVICE_KEY,
            **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
        }
        r_f = requests.get(
            f"{SUPABASE_URL}/rest/v1/franchises?select=id,tmdb_collection_id",
            headers=headers_sb,
            timeout=(6, 20),
        )
        fid_to_cid = {
            int(row["id"]): int(row["tmdb_collection_id"])
            for row in (r_f.json() or [])
            if row.get("id") and row.get("tmdb_collection_id")
        }
        offset = 0
        while True:
            h_page = dict(headers_sb)
            h_page["Range"] = f"{offset}-{offset + 999}"
            r_fm = requests.get(
                f"{SUPABASE_URL}/rest/v1/franchise_movies?select=franchise_id,tmdb_id,title,release_year,stream_url,poster_url,backdrop_url,description_hr,rating&order=id.asc",
                headers=h_page,
                timeout=(6, 20),
            )
            batch = r_fm.json() or []
            for fm in batch:
                cid_val = fid_to_cid.get(int(fm.get("franchise_id") or 0))
                mid_val = int(fm.get("tmdb_id") or 0)
                s_val = str(fm.get("stream_url") or "")
                if cid_val and mid_val > 0 and s_val.startswith("http"):
                    existing_fm_by_cid.setdefault(cid_val, {})[mid_val] = {
                        "tmdb_id": mid_val,
                        "title": fm.get("title") or "",
                        "release_year": int(fm.get("release_year") or 0),
                        "stream_url": s_val,
                        "poster_url": fm.get("poster_url") or "",
                        "backdrop_url": fm.get("backdrop_url") or "",
                        "description_hr": fm.get("description_hr") or "",
                        "rating": float(fm.get("rating") or 0.0),
                    }
            if len(batch) < 1000:
                break
            offset += 1000
    except Exception:
        pass

    print(f"  Aktivnih jedinstvenih filmova u bazi: {len(catalog_by_tmdb)} (postojećih franšiznih veza: {sum(len(v) for v in existing_fm_by_cid.values())}).", flush=True)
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

        existing_fm_map = existing_fm_by_cid.get(resolved_cid, {})
        merged_entries_by_mid = dict(existing_fm_map)

        available_mids = [m for m in candidate_mids if m in catalog_by_tmdb]
        for mid in available_mids:
            cat_row = catalog_by_tmdb[mid]
            det = get_tmdb_movie_details(mid)
            if det and not is_live_action_feature(det, mid):
                continue

            rel_year = (
                extract_year_from_text((det or {}).get("release_date") or "")
                or int(cat_row.get("release_year") or 0)
                or int((existing_fm_map.get(mid) or {}).get("release_year") or 0)
            )
            title_hr = (
                (det or {}).get("hr_title")
                or cat_row.get("title")
                or (existing_fm_map.get(mid) or {}).get("title")
                or ""
            )
            poster_url = (
                f"{TMDB_IMG_POSTER}{det['poster_path']}"
                if (det and det.get("poster_path"))
                else (cat_row.get("poster_url") or (existing_fm_map.get(mid) or {}).get("poster_url") or "")
            )
            backdrop_url = (
                f"{TMDB_IMG_BACKDROP}{det['backdrop_path']}"
                if (det and det.get("backdrop_path"))
                else (cat_row.get("backdrop_url") or (existing_fm_map.get(mid) or {}).get("backdrop_url") or "")
            )
            merged_entries_by_mid[mid] = {
                "tmdb_id": mid,
                "title": title_hr,
                "release_year": rel_year,
                "stream_url": cat_row["stream_url"],
                "poster_url": poster_url,
                "backdrop_url": backdrop_url,
                "description_hr": (
                    (det or {}).get("overview_hr")
                    or (cat_row.get("description_hr") or "")
                    or (existing_fm_map.get(mid) or {}).get("description_hr")
                    or ""
                ),
                "rating": round(float((det or {}).get("vote_average") or (existing_fm_map.get(mid) or {}).get("rating") or 0.0), 1),
            }

        for sp in SPECIAL_FRANCHISE_ARCHIVE_EDITIONS.get(resolved_cid, []):
            sp_row = None
            for cand_aid in sp.get("archive_ids", []):
                if cand_aid in catalog_by_archive_id:
                    sp_row = catalog_by_archive_id[cand_aid]
                    break
            if sp_row and str(sp_row.get("stream_url") or "").startswith("http"):
                base_det = get_tmdb_movie_details(sp.get("base_tmdb_id") or 0) or {}
                sp_poster = (
                    f"{TMDB_IMG_POSTER}{base_det['poster_path']}"
                    if base_det.get("poster_path")
                    else (sp_row.get("poster_url") or "")
                )
                sp_backdrop = (
                    f"{TMDB_IMG_BACKDROP}{base_det['backdrop_path']}"
                    if base_det.get("backdrop_path")
                    else (sp_row.get("backdrop_url") or "")
                )
                syn_mid = int(sp["synthetic_tmdb_id"])
                merged_entries_by_mid[syn_mid] = {
                    "tmdb_id": syn_mid,
                    "title": sp["title"],
                    "release_year": int(sp.get("release_year") or sp_row.get("release_year") or 0),
                    "stream_url": sp_row["stream_url"],
                    "poster_url": sp_poster,
                    "backdrop_url": sp_backdrop,
                    "description_hr": sp.get("description_hr") or sp_row.get("description_hr") or "",
                    "rating": round(float(base_det.get("vote_average") or 6.5), 1),
                }

        live_action_entries = list(merged_entries_by_mid.values())
        if len(live_action_entries) < MIN_LIVE_ACTION_MOVIES_PER_FRANCHISE:
            return ""

        story_order_list = FRANCHISE_STORY_ORDER_TMDB_IDS.get(resolved_cid) or []
        story_order_map = {m_id: idx for idx, m_id in enumerate(story_order_list)}
        live_action_entries.sort(
            key=lambda x: (
                story_order_map.get(int(x["tmdb_id"]), 10000),
                x["release_year"] or 9999,
                x["tmdb_id"],
            )
        )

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

        supabase_delete_franchise_movies(franchise_db_id)
        supabase_upsert("franchise_movies", fm_rows, "franchise_id,tmdb_id")
        with state_lock:
            synced_franchises[0] += 1
            total_linked_movies[0] += len(fm_rows)

        titles_preview = ", ".join(f"{x['title']} ({x['release_year']})" for x in live_action_entries[:4])
        if len(live_action_entries) > 4:
            titles_preview += f" ... (+{len(live_action_entries) - 4})"
        return f"  + {col_info['name']}: {len(fm_rows)} igranih filmova [{titles_preview}]"

    pool = ThreadPoolExecutor(max_workers=6)
    try:
        futures = [pool.submit(process_franchise, t) for t in CURATED_HOLLYWOOD_FRANCHISES]
        rem_timeout = max(5.0, deadline_ts - time.monotonic())
        try:
            for fut in as_completed(futures, timeout=rem_timeout):
                try:
                    msg = fut.result(timeout=1)
                    if msg:
                        print(msg, flush=True)
                except Exception:
                    pass
        except Exception:
            for f in futures:
                f.cancel()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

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
