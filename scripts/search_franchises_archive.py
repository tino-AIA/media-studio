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

# 100 kuriranih igranih franšiza: (TMDB Collection ID, Hrvatski naziv franšize, Poredak)
CURATED_FRANCHISES = [
    # --- Prvih 37 temeljnih franšiza ---
    (10, "Ratovi zvijezda (Star Wars)", 1),
    (2344, "Matrix", 2),
    (726871, "Dina (Dune)", 3),
    (1570, "Umri muški (Die Hard)", 4),
    (264, "Povratak u budućnost", 5),
    (84, "Indiana Jones", 6),
    (645, "James Bond (007)", 7),
    (119, "Gospodar prstenova", 8),
    (121938, "Hobit", 9),
    (1241, "Harry Potter", 10),
    (230, "Kum (The Godfather)", 11),
    (528, "Terminator", 12),
    (8091, "Alien (Osmi putnik)", 13),
    (399, "Predator", 14),
    (8945, "Pobješnjeli Max (Mad Max)", 15),
    (1575, "Rocky", 16),
    (5039, "Rambo", 17),
    (9485, "Brzi i žestoki", 18),
    (87359, "Nemoguća misija", 19),
    (404609, "John Wick", 20),
    (86311, "Osvetnici (Avengers)", 21),
    (263, "Vitez tame (Batman)", 22),
    (556, "Spider-Man", 23),
    (328, "Jurski park", 24),
    (295, "Pirati s Kariba", 25),
    (2602, "Krik (Scream)", 26),
    (656, "Slagalica strave (Saw)", 27),
    (91361, "Noć vještica (Halloween)", 28),
    (1960, "Zla smrt (Evil Dead)", 29),
    (1709, "Planet majmuna", 30),
    (422837, "Blade Runner", 31),
    (31562, "Jason Bourne", 32),
    (86055, "Ljudi u crnom (Men in Black)", 33),
    (9338, "Policijska akademija", 34),
    (37139, "Goli pištolj (The Naked Gun)", 35),
    (374509, "Godzilla (Showa)", 36),
    (374512, "Godzilla (Millennium)", 37),

    # --- 38–59: Akcija, špijunski i krimi klasici ---
    (945, "Smrtonosno oružje (Lethal Weapon)", 38),
    (85861, "Policajac s Beverly Hillsa", 39),
    (14890, "Zločesti dečki (Bad Boys)", 40),
    (90863, "Gas do daske (Rush Hour)", 41),
    (126125, "Plaćenici (The Expendables)", 42),
    (9518, "Transporter", 43),
    (135483, "96 sati (Taken)", 44),
    (523855, "Pravednik (The Equalizer)", 45),
    (256377, "Jack Ryan", 46),
    (403374, "Jack Reacher", 47),
    (391860, "Kingsman", 48),
    (531330, "Top Gun", 49),
    (304, "Oceanovih 11 (Ocean's Trilogy)", 50),
    (10456, "Prljavi Harry (Dirty Harry)", 51),
    (43072, "Posljednja želja (Death Wish)", 52),
    (5547, "RoboCop", 53),
    (10713, "Univerzalni vojnik (Universal Soldier)", 54),
    (96665, "Krvavi sport (Bloodsport)", 55),
    (91746, "Policijska priča (Police Story)", 56),
    (304378, "Bilo jednom u Kini (Once Upon a Time in China)", 57),
    (70068, "Ip Man", 58),
    (424202, "Dolarska trilogija (Sergio Leone)", 59),

    # --- 60–76: Sci-Fi, fantastika i avantura ---
    (151, "Star Trek (Originalna postava)", 60),
    (115570, "Star Trek: Nova generacija", 61),
    (8650, "Transformeri (Transformers)", 62),
    (131635, "Igre gladi (The Hunger Games)", 63),
    (87096, "Avatar", 64),
    (1733, "Mumija (The Mummy)", 65),
    (2980, "Istjerivači duhova (Ghostbusters)", 66),
    (420, "Kronike iz Narnije", 67),
    (495527, "Jumanji", 68),
    (85943, "Noć u muzeju (Night at the Museum)", 69),
    (52984, "Nacionalno blago (National Treasure)", 70),
    (2326, "Conan Barbarin", 71),
    (8050, "Gorštak (Highlander)", 72),
    (2794, "Riddickove kronike", 73),
    (432, "Kocka (Cube)", 74),
    (1657, "Zorro", 75),
    (374511, "King Kong", 76),

    # --- 77–89: Superheroji (Marvel i DC) ---
    (748, "X-Men", 77),
    (453993, "Wolverine", 78),
    (448150, "Deadpool", 79),
    (131292, "Iron Man", 80),
    (131295, "Kapetan Amerika (Captain America)", 81),
    (131296, "Thor", 82),
    (284433, "Čuvari galaksije (Guardians of the Galaxy)", 83),
    (558216, "Venom", 84),
    (735, "Blade", 85),
    (8537, "Superman (1978–1987)", 86),
    (120794, "Batman (1989–1997)", 87),
    (468552, "Čudesna žena (Wonder Woman)", 88),
    (17235, "Hellboy", 89),

    # --- 90–100: Horor i kultne komedije ---
    (9735, "Petak 13. (Friday the 13th)", 90),
    (8581, "Strava u Ulici brijestova", 91),
    (313086, "Prizivanja (The Conjuring)", 92),
    (8864, "Put bez povratka (Final Destination)", 93),
    (17255, "Resident Evil", 94),
    (2326, "Underworld", 95),
    (1972, "Krug (The Ring)", 96),
    (477962, "Ono (It)", 97),
    (9888, "Sam u kući (Home Alone)", 98),
    (86119, "Mamurluk (The Hangover)", 99),
    (4246, "Mrak film (Scary Movie)", 100),
]

# Dodatni ručno uključeni TMDB ID-jevi za specifične franšize (npr. Dina 1984 + 2021 + 2024 u jednoj sagi)
EXTRA_FRANCHISE_TMDB_IDS = {
    726871: [841, 438631, 693134],
}

MIN_LIVE_ACTION_MOVIES_PER_FRANCHISE = 2
MAX_SYNC_DURATION_SECONDS = 25 * 60


def is_live_action_feature(details):
    """Vraća True isključivo za dugometražne igrane filmove (bez animacije, dokumentaraca i kratkih filmova)."""
    if not details:
        return False
    g_ids = set(details.get("genre_ids") or [])
    if 16 in g_ids or 99 in g_ids:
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


def fetch_tmdb_collection_info(collection_id, custom_hr_name=""):
    data = safe_get(
        f"{TMDB_BASE}/collection/{collection_id}",
        {"api_key": TMDB_API_KEY, "language": "hr-HR"},
    )
    en_data = safe_get(
        f"{TMDB_BASE}/collection/{collection_id}",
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
        "collection_id": int(collection_id),
        "name": clean_name,
        "description_hr": overview,
        "poster_url": f"{TMDB_IMG_POSTER}{poster_path}" if poster_path else "",
        "backdrop_url": f"{TMDB_IMG_BACKDROP}{backdrop_path}" if backdrop_path else "",
        "parts": list(parts_map.values()),
    }


def discover_extra_collections_from_catalog(catalog_by_tmdb, known_collection_ids, deadline_ts):
    popular_mids = sorted(
        catalog_by_tmdb.keys(),
        key=lambda m: float(catalog_by_tmdb[m].get("popularity_score") or 0.0),
        reverse=True,
    )[:550]

    newest_mids = sorted(
        catalog_by_tmdb.keys(),
        key=lambda m: int(catalog_by_tmdb[m].get("id") or 0),
        reverse=True,
    )[:1200]

    combined_mids = []
    seen_m = set()
    for m in popular_mids + newest_mids:
        if m not in seen_m:
            seen_m.add(m)
            combined_mids.append(m)

    col_hits = {}

    def check_movie_collection(mid):
        if time.monotonic() > deadline_ts:
            return None
        row = catalog_by_tmdb.get(mid)
        if not row:
            return None
        g_list = [g.lower() for g in (row.get("genres") or [])]
        if any("animiran" in g or "crtić" in g or "dokumentar" in g or "18+" in g for g in g_list):
            return None
        data = safe_get(
            f"{TMDB_BASE}/movie/{mid}",
            {"api_key": TMDB_API_KEY, "language": "en-US"},
        )
        btc = (data or {}).get("belongs_to_collection")
        if btc and btc.get("id"):
            cid = int(btc["id"])
            if cid not in known_collection_ids:
                return cid
        return None

    with ThreadPoolExecutor(max_workers=12) as pool:
        for cid in pool.map(check_movie_collection, combined_mids):
            if cid:
                col_hits[cid] = col_hits.get(cid, 0) + 1

    discovered = [cid for cid, cnt in col_hits.items() if cnt >= MIN_LIVE_ACTION_MOVIES_PER_FRANCHISE]
    discovered.sort(key=lambda c: col_hits[c], reverse=True)
    return discovered[:60]


def run_franchises_sync():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_SYNC_DURATION_SECONDS
    print("=== [FRANŠIZE] Sinkronizacija igranih filmskih franšiza iz Supabase kataloga ===", flush=True)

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

    known_cids = {cid for cid, _, _ in CURATED_FRANCHISES}
    extra_cids = discover_extra_collections_from_catalog(catalog_by_tmdb, known_cids, deadline_ts - 300)
    print(f"  Kuriranih franšiza: {len(CURATED_FRANCHISES)} | Dodatno otkrivenih iz baze: {len(extra_cids)}.", flush=True)

    dedup_targets = []
    seen_target_cids = set()
    for cid, cname, sidx in CURATED_FRANCHISES:
        if cid not in seen_target_cids:
            seen_target_cids.add(cid)
            dedup_targets.append((cid, cname, sidx))
    for idx, cid in enumerate(extra_cids, start=1):
        if cid not in seen_target_cids:
            seen_target_cids.add(cid)
            dedup_targets.append((cid, "", 200 + idx))

    synced_franchises = [0]
    total_linked_movies = [0]

    def process_franchise(target):
        if time.monotonic() > deadline_ts:
            return ""
        cid, custom_name, sort_idx = target
        col_info = fetch_tmdb_collection_info(cid, custom_name)
        if not col_info:
            return ""

        candidate_mids = []
        for p in col_info["parts"]:
            if not is_future_release(p.get("release_date") or ""):
                candidate_mids.append(int(p["id"]))
        for extra_mid in EXTRA_FRANCHISE_TMDB_IDS.get(cid, []):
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
                "tmdb_collection_id": cid,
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

    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(process_franchise, t) for t in dedup_targets]
        for fut in as_completed(futures):
            msg = fut.result()
            if msg:
                print(msg, flush=True)

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [FRANŠIZE] Završeno za {elapsed:.1f} min! Sinkronizirano {synced_franchises[0]} igranih franšiza "
        f"({total_linked_movies[0]} povezanih filmova). ===",
        flush=True,
    )


if __name__ == "__main__":
    run_franchises_sync()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
