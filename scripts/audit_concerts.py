import os
import re
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sync_common import (
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    clean_filename_to_title,
    compute_aspect_tier,
    compute_hollywood_popularity_score,
    contains_blocked_regional_or_arabic,
    contains_hentai_or_adult,
    determine_primary_genres,
    extract_year_from_text,
    fetch_existing_catalog_state,
    get_tmdb_movie_details,
    is_allowed_mainstream_production,
    normalize_for_exact_title_compare,
    safe_get,
    sanitize_tmdb_rating,
    state_lock,
    supabase_patch_row,
)
from sync_concerts import (
    CLASSICAL_JAZZ_LOOKUP,
    CONCERT_CLASSICAL_JAZZ_ARTISTS,
    CONCERT_JUNK_RE,
    CONCERT_POP_ARTISTS,
    CONCERT_ROCK_METAL_ARTISTS,
    GENERIC_CONCERT_TITLE_RE,
    NON_MAINSTREAM_CONCERT_RE,
    POP_LOOKUP,
    ROCK_METAL_LOOKUP,
    classify_concert_genre,
    compute_concert_mainstream_bonus,
    estimate_concert_quality_tier,
)

TMDB_API_KEY = (os.environ.get("TMDB_API_KEY") or "8265bd1679663a7ea12ac168da84d2e8").strip()

ALL_KNOWN_ARTISTS = sorted(
    set(CONCERT_ROCK_METAL_ARTISTS + CONCERT_POP_ARTISTS + CONCERT_CLASSICAL_JAZZ_ARTISTS + [
        "USA for Africa", "Live Aid", "Farm Aid", "Woodstock", "Glastonbury",
        "Ozzy Osbourne", "Iron Maiden", "Guns N' Roses", "Pink Floyd", "Led Zeppelin",
        "Metallica", "Queen", "AC/DC", "Nirvana", "U2", "Rolling Stones", "The Beatles",
        "Depeche Mode", "Dire Straits", "David Bowie", "Michael Jackson", "Madonna",
        "Prince", "Luciano Pavarotti", "Three Tenors", "Andrea Bocelli", "Miles Davis",
        "Azra", "Bijelo Dugme", "Parni Valjak", "Prljavo Kazalište", "Riblja Čorba",
        "EKV", "Ekatarina Velika", "Haustor", "Leb i Sol", "Zabranjeno Pušenje",
        "Bajaga", "Đorđe Balašević", "Oliver Dragojević", "Gibonni", "Dino Dvornik",
        "Josipa Lisac", "Zdravko Čolić", "Crvena Jabuka", "Plavi Orkestar", "Indexi",
        "Claudio Baglioni", "Cliff Richard", "The Shadows", "Yanni", "Andre Rieu", "André Rieu",
        "Roy Orbison", "Meat Loaf", "Steve Miller Band", "Andrew Lloyd Webber", "Robbie Williams"
    ]),
    key=len,
    reverse=True,
)

BROKEN_CONCERT_TITLE_RE = re.compile(
    r"(?i)^(?:\(\s*(?:\d+\s*hours?|incomplete|woc|full|live|concert|part\s*\d+)\s*\)|"
    r"[,.\-–—:;)\]]+\s*|[0-9]{1,4}\s*[-–]\s*[0-9]{1,4}$)"
)

SINGLE_SONG_CLIP_RE = re.compile(
    r"(?i)(?:performed\s+by\s+.+\s+at\s+the\s+|here\s+without\s+you\s+live|"
    r"pre-?concert\s+talk|soundcheck|promo\s+clip|tv\s+spot|commercial\s+break)"
)

WIKI_HEADERS = {
    "User-Agent": "MojeKinoCatalogBot/1.0 (https://github.com/tino-AIA/media-studio; contact@mojekino.app)"
}

BAD_IMAGE_EXT_RE = re.compile(r"(?i)\.(?:svg|ogg|ogv|webm|mp3|wav|flac|pdf|djvu|tif|tiff)$")
BAD_IMAGE_NAME_RE = re.compile(
    r"(?i)(?:logo|icon|flag|map|signature|autograph|wordmark|coat_of_arms|diagram|"
    r"commons-logo|wikidata|wikipedia|ambox|stub|disambig|question_book|padlock|edit-clear)"
)


def extract_artist_and_event(title):
    clean = re.sub(r"\(\d{4}\)", "", str(title or "")).strip()
    clean = re.sub(r"^[\s,.\-–—:;)\]]+", "", clean).strip()
    low = clean.lower()

    matched_artist = ""
    for artist in ALL_KNOWN_ARTISTS:
        if len(artist) >= 3 and re.search(rf"(?i)\b{re.escape(artist.lower())}\b", low):
            matched_artist = artist
            break

    # Extract event/tour/venue phrase if present
    event_match = re.search(
        r"(?i)(live\s+(?:at|in|from)\s+[^(\[\-|]+|world\s+tour[^(\[\-|]*|"
        r"mtv\s+unplugged[^(\[\-|]*|live\s+aid[^(\[\-|]*|usa\s+for\s+africa[^(\[\-|]*|"
        r"woodstock[^(\[\-|]*|rock\s+in\s+rio[^(\[\-|]*|wembley[^(\[\-|]*|"
        r"madison\s+square\s+garden[^(\[\-|]*|royal\s+albert\s+hall[^(\[\-|]*|"
        r"use\s+your\s+illusion[^(\[\-|]*|pulse\b|delicate\s+sound\s+of\s+thunder)",
        clean,
    )
    event_phrase = event_match.group(0).strip(" -:|,.") if event_match else ""
    return matched_artist, event_phrase, clean


def is_valid_image_candidate(url):
    if not url or not url.startswith("http"):
        return False
    low = url.lower()
    if BAD_IMAGE_EXT_RE.search(low.split("?")[0]):
        return False
    if BAD_IMAGE_NAME_RE.search(low):
        return False
    return True


def fetch_tmdb_concert_poster(query_title, year, used_urls):
    if not TMDB_API_KEY or not query_title or len(query_title) < 3:
        return ""
    params = {
        "api_key": TMDB_API_KEY,
        "query": query_title,
        "include_adult": "false",
    }
    if year and 1950 <= year <= 2026:
        params["year"] = str(year)
    data = safe_get("https://api.themoviedb.org/3/search/multi", params=params)
    for res in (data or {}).get("results", [])[:6]:
        p_path = res.get("poster_path") or ""
        if p_path:
            full_url = f"https://image.tmdb.org/t/p/w500{p_path}"
            if full_url not in used_urls:
                return full_url
    return ""


def wiki_get(url, params):
    for attempt in range(2):
        try:
            r = requests.get(url, params=params, timeout=(4, 8))
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 502, 503, 504) and attempt == 0:
                time.sleep(0.8)
        except Exception:
            if attempt == 0:
                time.sleep(0.4)
    return None


def fetch_wikipedia_page_images(search_queries, used_urls):
    """Searches English Wikipedia pages and collects main pageimage + page gallery images."""
    candidates = []
    seen_titles = set()

    for q in search_queries:
        if not q or len(q) < 3:
            continue
        search_data = wiki_get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": q,
                "srlimit": 3,
                "format": "json",
            },
        )
        for hit in (search_data or {}).get("query", {}).get("search", []):
            p_title = hit.get("title") or ""
            if not p_title or p_title in seen_titles:
                continue
            seen_titles.add(p_title)

            # 1) Page thumbnail (official poster/cover/photo)
            pi_data = wiki_get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "titles": p_title,
                    "prop": "pageimages|images",
                    "pithumbsize": 600,
                    "imlimit": 15,
                    "format": "json",
                    "redirects": 1,
                },
            )
            pages = (pi_data or {}).get("query", {}).get("pages", {})
            for page_obj in pages.values():
                thumb = (page_obj.get("thumbnail") or {}).get("source") or ""
                if is_valid_image_candidate(thumb) and thumb not in used_urls and thumb not in candidates:
                    candidates.append(thumb)

                # 2) Additional images embedded in that Wikipedia article
                img_titles = [
                    im.get("title")
                    for im in page_obj.get("images", [])
                    if im.get("title") and is_valid_image_candidate(im.get("title"))
                ][:8]
                if img_titles:
                    ii_data = wiki_get(
                        "https://en.wikipedia.org/w/api.php",
                        params={
                            "action": "query",
                            "titles": "|".join(img_titles),
                            "prop": "imageinfo",
                            "iiprop": "url|size",
                            "iiurlwidth": 600,
                            "format": "json",
                        },
                    )
                    for i_page in (ii_data or {}).get("query", {}).get("pages", {}).values():
                        ii_list = i_page.get("imageinfo") or []
                        if not ii_list:
                            continue
                        ii = ii_list[0]
                        w = int(ii.get("width") or 0)
                        h = int(ii.get("height") or 0)
                        if w < 220 or h < 220:
                            continue
                        u = ii.get("thumburl") or ii.get("url") or ""
                        if is_valid_image_candidate(u) and u not in used_urls and u not in candidates:
                            candidates.append(u)

            if len(candidates) >= 12:
                break
        if len(candidates) >= 12:
            break

    return candidates


def fetch_wikimedia_commons_photos(artist_or_event, used_urls):
    """Fetches distinct live concert photos from Wikimedia Commons when an artist has multiple concerts."""
    if not artist_or_event or len(artist_or_event) < 3:
        return []
    out = []
    data = wiki_get(
        "https://commons.wikimedia.org/w/api.php",
        params={
            "action": "query",
            "generator": "search",
            "gsrsearch": f'filetype:bitmap "{artist_or_event}" live OR concert',
            "gsrnamespace": 6,
            "gsrlimit": 15,
            "prop": "imageinfo",
            "iiprop": "url|size",
            "iiurlwidth": 600,
            "format": "json",
        },
    )
    pages = (data or {}).get("query", {}).get("pages", {})
    for p in pages.values():
        ii_list = p.get("imageinfo") or []
        if not ii_list:
            continue
        ii = ii_list[0]
        w = int(ii.get("width") or 0)
        h = int(ii.get("height") or 0)
        if w < 250 or h < 250:
            continue
        u = ii.get("thumburl") or ii.get("url") or ""
        if is_valid_image_candidate(u) and u not in used_urls and u not in out:
            out.append(u)
    return out


def find_unique_concert_poster(title, year, used_urls, artist_pool_cache):
    artist, event_phrase, clean_title = extract_artist_and_event(title)

    # 1. TMDB official concert release poster (e.g. "Guns N' Roses: Use Your Illusion", "USA for Africa")
    tmdb_queries = []
    if artist and event_phrase:
        tmdb_queries.append(f"{artist} {event_phrase}")
    tmdb_queries.append(clean_title)
    for tq in dict.fromkeys(tmdb_queries):
        u = fetch_tmdb_concert_poster(tq, year, used_urls)
        if u:
            return u

    # 2. Wikipedia event / tour / album article poster (e.g. "USA for Africa", "Live Aid", "Pulse (Pink Floyd album)")
    wiki_queries = []
    if artist and event_phrase:
        wiki_queries.append(f"{artist} {event_phrase}")
    if event_phrase:
        wiki_queries.append(event_phrase)
    wiki_queries.append(clean_title)
    if artist:
        wiki_queries.append(f"{artist} live concert")

    wiki_imgs = fetch_wikipedia_page_images(list(dict.fromkeys(wiki_queries)), used_urls)
    for u in wiki_imgs:
        if u not in used_urls:
            return u

    # 3. Distinct artist concert photos pool from Wikipedia + Wikimedia Commons
    #    Ensures 6 Guns N' Roses concerts receive 6 DIFFERENT images!
    if artist:
        key = artist.lower()
        if key not in artist_pool_cache:
            pool = []
            pool.extend(fetch_wikipedia_page_images([artist, f"{artist} band"], set()))
            pool.extend(fetch_wikimedia_commons_photos(artist, set()))
            # Deduplicate preserving order
            dedup_pool = list(dict.fromkeys(pool))
            artist_pool_cache[key] = dedup_pool

        for u in artist_pool_cache.get(key, []):
            if u not in used_urls:
                return u

    return ""



STRICT_NON_CONCERT_JUNK_RE = re.compile(
    r"(?i)(?:"
    # Dječji i obiteljski programi / parkovi
    r"\b(?:barney|wiggles|wiggledancing|abc\s+for\s+kids|play\s+school|raffi|disneymania|"
    r"disneyland|california\s+adventure|geo\s+kids|big\s+bugs\s+band|silly\s+billies|"
    r"sesame\s+street|muppet|peppa\s+pig|paw\s+patrol|teletubbies|kidz\s+bop|actimates)\b|"
    # Sport, hrvanje, auto-utrke, gaming, e-sport, poker
    r"\b(?:vs\.?|finalissima|tournament|arsenal|tottenham|bayern|can\s+am\s+racing|watkins\s+glen|"
    r"nascar|indycar|formula\s+1|grand\s+prix|ajpw|giant\s+battle|revpro|czw|ultraviolent|"
    r"xbox|warzone|codleague|subathon|dspgaming|poker\s+tournament|homestuck|giant\s+bomb|"
    r"gdc\s+20\d\d|real-?time,?\s+animated\s+short)\b|"
    # Politika, vijesti, prosvjedi, govori, podcasti, religija
    r"\b(?:trump|stop\s+the\s+steal|jon\s+farina|roger\s+stone|alex\s+jones|capitol|"
    r"bernie\s+sanders|washington\s+square\s+park|rescue\s+the\s+republic|curtis\s+yarvin|"
    r"palestine|war\s+zone|vaccine\s+injury|letusworship|gospel\s+of\s+mark|twiv|"
    r"bad\s+voltage|scale\s+15x|based\s+deleuze|critical\s+political|theta\s+tau|"
    r"exploring\s+nevada|swiss\s+rail\s+journeys|land\s+and\s+live\s+in\s+the\s+jungle|"
    r"people\s+who\s+live\s+in\s+the\s+desert|to\s+live\s+in\s+darkness|i\s+live\s+in\s+fear|"
    r"the\s+house\s+i\s+live\s+in|live\s+in\s+(?:less\s+)?interesting\s+times|"
    r"live\s+in\s+terror|live\s+from\s+the\s+library)\b|"
    # Stand-up komičari, talk-showovi, vlogovi, izbori ljepote
    r"\b(?:lee\s+evans|jack\s+dee|peter\s+kay|monty\s+python|league\s+of\s+gentlemen|"
    r"victoria\s+wood|richard\s+pryor|zach\s+galifianakis|margaret\s+cho|tim\s+dillon|"
    r"rt\s+podcast|he\s+said\s*/?\s*she\s+said|urban\s+mo'?s|live\s+from\s+canada|"
    r"shave\s+my\s+legs|miss\s+universe|pee-?wee\s+herman|kath\s+&\s+kim|joe\s+bob\s+briggs|"
    r"naked\s+trucker|sweet\s+talking\s+chans|max\s+fosh|francie\s+and\s+josie|"
    r"don\s+lane\s+show|hugh\s+downs|tawny\s+little|alan\s+thicke|christwire|"
    r"concord\s+profiles|god\s+awful\s+movies|butt\s+central|fat\s+man\s+kicks\s+cat)\b|"
    # Paketi, ambijentalni zvukovi, komemoracije, isječci, probe
    r"\[multi-pkg|10\s+hours\s+of\s+relaxing|earth\s+unplugged|\b(?:slideshow|memorial|"
    r"opening\s+to|closing\s+to|1\s+song|rehearsal|soundcheck|behind\s+the\s+scenes|"
    r"outtakes|unaired\s+songs|help\s+video|promo\s+screener)\b|"
    # Istočnjački / japanski / korejski / kineski / tajlandski / armenski / indijski ne-mainstream izvođači i lokacije
    r"\b(?:hoshino\s+gen|nhk|bsp4k|t-ara|illit|momoko|hiromi|riyu\s+kosaka|penpals|"
    r"haruomi\s+hosono|haroumi\s+hosono|ryuichi\s+sakamoto|yellow\s+magic\s+orchestra|\bymo\b|"
    r"momoe\s+yamaguchi|incapacitants|chiral\s+night|akasaka\s+blitz|zepp\s+tokyo|"
    r"shimokitazawa|lingyuan\s+yousa|langgalamu|ployfun|ployanda|ploy\s+anda|"
    r"naka\s+market|phuket|patong|thailand|jakarta|armenchik|harout\s+balyan|"
    r"razmik\s+amyan|yerevan|erevan|armenian|daler\s+mehndi|sufi\s+festival|"
    r"anoushka\s+shankar|jenny\s+tseng|lisa\s+ono|\bkodo\b|vic\s+mignogna|maliq)\b|"
    # Japanski / VTuber / Kohaku / vijetnamski / srpski TV Pink & narodnjaci / glazbeni spotovi i kratki isječci
    r"\b(?:k[oō]haku|uta\s+gassen|mika\s+nakashima|seishiro\s+kato|hololive|nijisanji|vtuber|"
    r"tsunomaki|watame|mori\s+calliope|tam\s+ca|bolsa|paris\s+by\s+night|thuy\s+nga|"
    r"serbian\s+90'?s\s+pop|tv\s+pink|grand\s+parada|zvezde\s+granda|turbo[\s-]*folk|"
    r"tenacious\s+d\s+fuck\s+her\s+gently|mother\s+superior\s+jaded|cherokee\s+ooh\s+wee|"
    r"buckcherry\s+ridin|wildhearts\s+suckerpunch|buck\s+owens\s+&\s+ringo\s+starr|"
    r"official\s+(?:music\s+)?video|music\s+video|promo\s+video|lyric\s+video)\b|"
    # Kinesko, japansko, korejsko pismo i ćirilica
    r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af\u0400-\u04ff]"
    r")"
)



def resolve_concert_runtime_mins(row):
    dur = int(row.get("archive_runtime") or 0)
    if dur > 0:
        return dur
    ident = str(row.get("archive_id") or "").split(",")[0].strip()
    stream_url = str(row.get("stream_url") or "").strip()
    if not ident or ident.startswith("http"):
        return 0
    try:
        meta = safe_get(f"https://archive.org/metadata/{ident}")
        files = (meta or {}).get("files") or []
        target_name = urllib.parse.unquote(stream_url.rsplit("/", 1)[-1]).lower() if "/" in stream_url else ""
        best_secs = 0
        for f in files:
            fname = str(f.get("name") or "")
            if not fname.lower().endswith((".mp4", ".mkv", ".avi", ".mov", ".m4v")):
                continue
            try:
                secs = int(float(f.get("length") or 0))
            except Exception:
                secs = 0
            if target_name and fname.rsplit("/", 1)[-1].lower() == target_name and secs > 0:
                return max(1, secs // 60)
            if secs > best_secs:
                best_secs = secs
        if best_secs > 0:
            return max(1, best_secs // 60)
    except Exception:
        pass
    return 0


def is_clean_full_concert(row):
    raw_title = str(row.get("title") or "").strip()
    title = re.sub(r"^[\s,.\-–—:;)\]]+", "", raw_title).strip()
    ident = str(row.get("archive_id") or "").strip()
    stream_url = str(row.get("stream_url") or "").strip()
    dur = int(row.get("archive_runtime") or 0)

    if not title or len(title) < 4 or not stream_url:
        return False, "prazan naslov ili stream"
    if BROKEN_CONCERT_TITLE_RE.search(title) or GENERIC_CONCERT_TITLE_RE.match(title):
        return False, "neispravan naziv"
    if SINGLE_SONG_CLIP_RE.search(title):
        return False, "pojedinačna pjesma / najava"
    if STRICT_NON_CONCERT_JUNK_RE.search(f"{ident} {title}"):
        return False, "ne-koncertni sadržaj / dječje / sport / politika / Azija"
    if contains_hentai_or_adult(ident, title) or contains_blocked_regional_or_arabic(ident, title):
        return False, "18+ ili blokirana regija"

    matched_artist, _, _ = extract_artist_and_event(title)
    is_live_event = bool(re.search(r"(?i)\b(live|concert|koncert|tour|unplugged|festival|wembley|budokan|montreux|ritz|scala|divas)\b", f"{ident} {title}"))

    # Poznati svjetski/Ex-Yu izvođači na koncertima (npr. Queen Live in Tokyo) ostaju ako nisu izbrisani gornjim filterom
    if CONCERT_JUNK_RE.search(f"{ident} {title}"):
        return False, "junk/intervju/trailer"
    if NON_MAINSTREAM_CONCERT_RE.search(f"{ident} {title}"):
        return False, "ne-mainstream jezik/regija"
    if 0 < dur < 22:
        return False, f"prekratko / glazbeni spot ({dur} min < 22 min)"
    if matched_artist and is_live_event:
        return True, ""
    if not is_live_event and not matched_artist:
        return False, "nema oznake koncerta ni poznatog izvođača"
    return True, ""



TRUE_CONCERT_EVENT_RE = re.compile(
    r"(?i)(?:\b(?:live|concert|koncert|tour|turneja|unplugged|mtv\s+unplugged|vh1|"
    r"wembley|budokan|montreux|woodstock|glastonbury|rock\s+in\s+rio|live\s+aid|"
    r"farm\s+aid|usa\s+for\s+africa|madison\s+square\s+garden|royal\s+albert\s+hall|"
    r"red\s+rocks|opera|symphony|philharmonic|orchestra|recital|classic\s+albums|"
    r"in\s+concert|na\s+koncertu|uživo|world\s+tour|live\s+at|live\s+in|live\s+from|divas\s+live|"
    r"acoustic\s+session|ballet|requiem|concerto|sonata)\b)"
)

AMBIGUOUS_SINGLE_WORD_BANDS = {
    "kiss", "queen", "yes", "rush", "cream", "bread", "america", "chicago",
    "boston", "kansas", "europe", "journey", "heart", "police", "doors",
    "blur", "oasis", "muse", "tool", "korn", "ghost", "train", "sia", "pink",
    "bush", "live", "cake", "hole", "garbage", "sleeper", "pulp", "suede",
    "travis", "keane", "elbow", "doves", "athlete", "starsailor", "razorlight",
    "brandy", "monica", "ashanti", "ciara", "usher", "drake", "prince", "madonna",
    "cher", "adele", "seal", "moby", "beck", "styx", "toto", "abba", "aqua", "steps"
}


def search_tmdb_movie_for_misplaced_concert(title, year):
    if not TMDB_API_KEY or not title or len(title) < 3:
        return 0
    clean_q = re.sub(r"\(\d{4}\)", "", title).strip()
    clean_q = re.sub(r"^[\s,.\-–—:;)\]]+", "", clean_q).strip()
    if len(clean_q) < 3:
        return 0
    for lang in ("hr-HR", "en-US"):
        params = {
            "api_key": TMDB_API_KEY,
            "query": clean_q,
            "language": lang,
            "include_adult": "false",
        }
        if year and 1920 <= year <= 2026:
            params["year"] = str(year)
        data = safe_get("https://api.themoviedb.org/3/search/movie", params=params)
        target_norm = normalize_for_exact_title_compare(clean_q)
        for res in (data or {}).get("results", [])[:5]:
            cand_titles = [res.get("title") or "", res.get("original_title") or ""]
            if any(normalize_for_exact_title_compare(ct) == target_norm for ct in cand_titles if ct):
                cand_y = extract_year_from_text(res.get("release_date") or "")
                if not year or not cand_y or abs(cand_y - year) <= 1:
                    return int(res.get("id") or 0)
    return 0


def check_and_reclassify_non_concert_movie(row, existing_movie_tmdb_ids):
    """Detektira igrane i animirane filmove koji su greškom završili u koncertima
    (npr. Bohemian Rhapsody, Kiss Me Kate, School of Rock, Barbie, My Little Pony, Camp Rock,
    Rock-A-Doodle, Airheads, Bill & Ted, Help!, Heavy Metal...) i vraća ih u filmove/crtiće."""
    title = str(row.get("title") or "").strip()
    ident = str(row.get("archive_id") or "").strip()
    rel_year = int(row.get("release_year") or 0)
    tmdb_id = int(row.get("tmdb_id") or 0)

    has_concert_word = bool(TRUE_CONCERT_EVENT_RE.search(f"{title} {ident}"))
    matched_artist, _, _ = extract_artist_and_event(title)

    # Ako je u naslovu poznati glazbeni izvođač (npr. "Megadeth: Rusted Pieces", "Elton John Your song"),
    # i nije riječ o dvosmislenoj riječi ("Kiss", "Queen", "Prince"...) bez dvotočke, ostavi u koncertima
    if matched_artist:
        is_ambiguous = matched_artist.lower() in AMBIGUOUS_SINGLE_WORD_BANDS
        has_artist_prefix = bool(re.match(rf"(?i)^{re.escape(matched_artist.lower())}\s*[:\-–—]", title))
        if (not is_ambiguous or has_artist_prefix or has_concert_word):
            return False

    # Za svaki zapis bez koncertne riječi u naslovu/ID-u obavezno provjeri TMDB (hvata i prevedene naslove poput "Rock-n-roll škola" ili "Bill i Ted spašavaju svijet")
    if tmdb_id <= 0 and not has_concert_word:
        tmdb_id = search_tmdb_movie_for_misplaced_concert(title, rel_year)

    if tmdb_id <= 0:
        return False

    details = get_tmdb_movie_details(tmdb_id)
    if not details:
        return False

    genre_ids = set(details.get("genre_ids") or [])
    orig_t = details.get("orig_title") or ""
    hr_t = details.get("hr_title") or ""
    overview = details.get("overview_hr") or ""
    vote_cnt = int(details.get("vote_count") or 0)

    # Animirani filmovi (16) nikada nisu koncerti (čak ni kad imaju žanr Music 10402, npr. My Little Pony, Rock-A-Doodle, Heavy Metal, Barbie)
    is_animated = 16 in genre_ids

    # Pravi koncertni filmovi/dokumentarci: dokumentarac (99) ILI žanr Music (10402) s malo glasova ili koncertnim signalom
    # (isključuje velike holivudske igrane/biografske filmove i mjuzikle poput Bohemian Rhapsody, School of Rock, Camp Rock, Kiss Me Kate, Help!)
    is_music_doc = (99 in genre_ids) and (
        has_concert_word
        or 10402 in genre_ids
        or bool(re.search(r"(?i)\b(?:band|bend|glazb|rock|punk|metal|jazz|blues|singer|pjevač|turnej|album|koncert|festival|woodstock|pink\s+floyd|queen|metallica|nirvana|beatles|stones|bowie|megadeth|iron\s+maiden|ac/dc|radiohead)\b", f"{orig_t} {hr_t} {overview}"))
    )
    # Ako je zapis već imao TMDB ID iz filmova, ostavi ga u koncertima SAMO ako u naslovu/ID-u ima izričitu koncertnu riječ
    # (time se Some Like It Hot, Bird, Moonwalker, Phantom of the Opera, Crvena violina, Suburbia, Brigadoon,
    #  Cool as Ice, Wild Style, Krush Groove, Romance & Cigarettes, Times Square itd. vraćaju natrag u Filmove!)
    had_existing_movie_tmdb = int(row.get("tmdb_id") or 0) > 0
    if had_existing_movie_tmdb and not is_music_doc and not has_concert_word:
        pass
    else:
        is_concert_music_film = (10402 in genre_ids) and not is_animated and (
            has_concert_word or (99 in genre_ids) or (not had_existing_movie_tmdb and vote_cnt < 250)
        )
        if is_music_doc or is_concert_music_film:
            return False

    # Ako u naslovu ima izričitu koncertnu riječ (npr. "Queen: Live at Wembley"), ostavi kao koncert
    if has_concert_word and not is_animated:
        return False

    # Ovo NIJE koncert nego igrani ili animirani film!
    if tmdb_id in existing_movie_tmdb_ids:
        supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
        print(f"  ↪ [PREBAČENO - VEĆ U FILMOVIMA] {title} ({rel_year}) [tmdb:{tmdb_id}]", flush=True)
        return True

    if not is_allowed_mainstream_production(details):
        supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
        print(f"  ✕ [UKLONJEN NE-MAINSTREAM FILM IZ KONCERATA] {title} ({rel_year}) [tmdb:{tmdb_id}]", flush=True)
        return True

    orig_lang = (details.get("original_language") or "").lower()
    resolved_year = extract_year_from_text(details.get("release_date") or "") or rel_year
    vote_avg = float(details.get("vote_average") or 0.0)
    clean_genres = determine_primary_genres(
        details["genre_ids"],
        details["companies"],
        orig_t,
        hr_t,
        overview,
        None,
        orig_lang=orig_lang,
        countries=details.get("countries"),
        rel_year=resolved_year,
        vote_average=vote_avg,
        has_backdrop=bool(details.get("backdrop_path")),
    )[:3]

    new_pop = compute_hollywood_popularity_score(details, resolved_year, 55)
    patch = {
        "tmdb_id": tmdb_id,
        "media_type": "movie",
        "genres": clean_genres,
        "rating": sanitize_tmdb_rating(details),
        "popularity_score": new_pop,
        "original_language": orig_lang,
        "production_countries": sorted({str(c).upper().strip() for c in (details.get("countries") or []) if c}),
    }
    if hr_t and orig_lang != "en":
        patch["title"] = hr_t
    if overview:
        patch["description_hr"] = overview
    if details.get("poster_path"):
        patch["poster_url"] = f"{TMDB_IMG_POSTER}{details['poster_path']}"
    if details.get("backdrop_path"):
        patch["backdrop_url"] = f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}"

    supabase_patch_row("catalog_items", row["id"], patch)
    existing_movie_tmdb_ids.add(tmdb_id)
    cat_label = "CRTIĆE" if 16 in genre_ids else "FILMOVE"
    print(f"  ↪ [PREBAČENO U {cat_label}] {hr_t or title} ({resolved_year}) -> {clean_genres}", flush=True)
    return True



RECOVER_CONCERT_TITLE_RE = re.compile(
    r"(?i)(?:claudio\s+baglioni\s+na\s+koncertu|cliff\s+richard\s+and\s+the\s+shadows|"
    r"robbie\s+williams\s+live\s+in\s+your\s+living\s+room|yanni:\s*tribute|"
    r"andre\s+rieu\s*[:\-–]\s*(?:božić|100\s+years)|roy\s+orbison\s+and\s+friends|"
    r"we\s+will\s+rock\s+you\s*\(1982\)|pavarotti:\s*the\s+event|"
    r"meat\s+loaf\s*-\s*hits\s+out\s+of\s+hell|andrew\s+lloyd\s+webber:\s*the\s+premiere|"
    r"steve\s+miller\s+band\s*-\s*uživo)"
)


def recover_mistakenly_moved_or_disabled_concerts():
    """Vraća prave koncerte koji su u prethodnom runu greškom prebačeni u filmove ili ugašeni."""
    import requests as _req
    from sync_common import SUPABASE_SERVICE_KEY, SUPABASE_URL
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
    }
    offset = 0
    recovered = 0
    while True:
        h = dict(headers)
        h["Range"] = f"{offset}-{offset + 999}"
        r = _req.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,title,stream_url,media_type,is_valid,genres&order=id.asc",
            headers=h,
            timeout=(5, 20),
        )
        if r.status_code not in (200, 206):
            break
        batch = r.json() or []
        if not batch:
            break
        for item in batch:
            t_str = str(item.get("title") or "").strip()
            s_url = str(item.get("stream_url") or "").strip()
            if s_url and item.get("media_type") == "concert" and not item.get("is_valid", True):
                ok_rec, _ = is_clean_full_concert(item)
                if ok_rec:
                    c_genre = classify_concert_genre(t_str, "", "", None)
                    supabase_patch_row(
                        "catalog_items",
                        item["id"],
                        {"is_valid": True, "genres": [c_genre]},
                    )
                    recovered += 1
                    continue
            if s_url and RECOVER_CONCERT_TITLE_RE.search(t_str):
                if item.get("media_type") != "concert" or not item.get("is_valid", True):
                    c_genre = classify_concert_genre(t_str, "", "", None)
                    supabase_patch_row(
                        "catalog_items",
                        item["id"],
                        {"media_type": "concert", "is_valid": True, "genres": [c_genre]},
                    )
                    recovered += 1
                    print(f"  ↺ [VRAĆEN KONCERT] {t_str} -> [{c_genre}]", flush=True)
        if len(batch) < 1000:
            break
        offset += 1000
    if recovered:
        print(f"  ↺ Ukupno vraćeno {recovered} koncerata.", flush=True)


def run_concerts_audit():
    start_ts = time.monotonic()
    print("=== [CONCERT AUDIT & UNIQUE POSTERS] Čišćenje koncerata i dohvat jedinstvenih plakata ===", flush=True)
    recover_mistakenly_moved_or_disabled_concerts()

    _, existing_movie_tmdb_ids, _, _ = fetch_existing_catalog_state("movie")
    _, _, _, all_rows = fetch_existing_catalog_state("concert")

    active_rows = [r for r in all_rows if r.get("is_valid", True)]
    print(f"  Ukupno koncerata u bazi: {len(all_rows)} | Aktivnih: {len(active_rows)}", flush=True)

    disabled_count = 0
    reclassified_count = 0
    kept_candidates = []

    for row in active_rows:
        if check_and_reclassify_non_concert_movie(row, existing_movie_tmdb_ids):
            reclassified_count += 1
            continue
        ok, reason = is_clean_full_concert(row)
        if not ok:
            supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
            disabled_count += 1
            if disabled_count <= 40 or disabled_count % 100 == 0:
                print(f"  ✕ Ugašen koncert ({reason}): {row.get('title')}", flush=True)
        else:
            kept_candidates.append(row)

    # Deduplicate same concert title -> keep max 2 best copies
    groups = {}
    for row in kept_candidates:
        clean_t, parsed_y = clean_filename_to_title(row.get("title") or "")
        norm = normalize_for_exact_title_compare(clean_t or row.get("title") or "")
        if not norm:
            norm = (row.get("archive_id") or str(row.get("id"))).lower()
        groups.setdefault(norm, []).append((row, clean_t, parsed_y))

    final_kept = []
    dup_disabled = 0
    for norm, items in groups.items():
        items.sort(
            key=lambda x: (
                -estimate_concert_quality_tier(
                    x[0].get("archive_id") or "",
                    x[0].get("stream_url") or "",
                    x[0].get("title") or "",
                ),
                -float(x[0].get("popularity_score") or 0),
                -int(x[0].get("archive_runtime") or 0),
            )
        )
        for idx, (row, clean_t, parsed_y) in enumerate(items):
            if idx < 2:
                final_kept.append((row, clean_t, parsed_y))
            else:
                supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
                dup_disabled += 1

    print(
        f"  Čišćenje završeno: prebačeno u filmove/crtiće {reclassified_count}, ugašeno {disabled_count} nekvalitetnih/kratkih + {dup_disabled} duplikata | "
        f"Ostalo {len(final_kept)} čistih koncerata.",
        flush=True,
    )

    # Sort best concerts first so top concerts get best posters first
    final_kept.sort(
        key=lambda x: (
            -compute_concert_mainstream_bonus(x[0].get("archive_id") or "", x[0].get("title") or ""),
            -float(x[0].get("popularity_score") or 0),
        )
    )

    # Track all currently used non-generic posters so every concert gets a distinct image
    used_poster_urls = set()
    for row, _, _ in final_kept:
        p = (row.get("poster_url") or "").strip()
        if p and "archive.org/services/img/" not in p:
            used_poster_urls.add(p)

    artist_pool_cache = {}
    updated_count = 0
    posters_found = 0

    for idx, (row, clean_t, parsed_y) in enumerate(final_kept, 1):
        row_id = row["id"]
        orig_title = (row.get("title") or "").strip()
        # Clean leading punctuation if any (e.g. ") VH1 Divas Live" -> "VH1 Divas Live")
        fixed_title = re.sub(r"^[\s,.\-–—:;)\]]+", "", orig_title).strip()
        if len(fixed_title) < 4:
            fixed_title = clean_t or orig_title

        rel_year = int(row.get("release_year") or 0) or parsed_y
        cur_genres = row.get("genres") or []
        new_genre = classify_concert_genre(fixed_title, "", "", None)

        bonus = compute_concert_mainstream_bonus(row.get("archive_id") or "", fixed_title)
        tier = estimate_concert_quality_tier(row.get("archive_id") or "", row.get("stream_url") or "", fixed_title)
        new_pop = max(200.0, float(row.get("popularity_score") or 300.0) + (bonus if bonus > 0 else 0.0) + (tier * 250.0))

        cur_poster = (row.get("poster_url") or "").strip()
        needs_poster = (not cur_poster) or ("archive.org/services/img/" in cur_poster)

        new_poster = cur_poster
        if needs_poster:
            found_u = find_unique_concert_poster(fixed_title, rel_year, used_poster_urls, artist_pool_cache)
            if found_u and found_u not in used_poster_urls:
                used_poster_urls.add(found_u)
                new_poster = found_u
                posters_found += 1

        patch = {}
        if fixed_title != orig_title:
            patch["title"] = fixed_title
        if cur_genres != [new_genre]:
            patch["genres"] = [new_genre]
        if new_poster != cur_poster:
            patch["poster_url"] = new_poster
        if abs(new_pop - float(row.get("popularity_score") or 0)) > 1.0:
            patch["popularity_score"] = new_pop

        if patch:
            supabase_patch_row("catalog_items", row_id, patch)
            updated_count += 1

        if idx % 100 == 0:
            print(
                f"  ... Obrađeno {idx}/{len(final_kept)} koncerata | Ažurirano: {updated_count}, novih jedinstvenih plakata: {posters_found}",
                flush=True,
            )

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [CONCERT AUDIT ZAVRŠEN za {elapsed:.1f} min] Aktivno koncerata: {len(final_kept)} | "
        f"Ažurirano: {updated_count} | Novih jedinstvenih plakata: {posters_found} ===",
        flush=True,
    )


if __name__ == "__main__":
    run_concerts_audit()
