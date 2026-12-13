import os
import re
import struct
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
        "Alice In Chains", "Alice in Chains", "Slipknot", "Slip Knot", "Elvis Presley", "Elvis",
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

SAFE_CONCERT_ARTIST_WHITELIST_RE = re.compile(
    r"(?i)\b(?:alice\s+in\s+chains|slip\s*knot|elvis(?:\s+presley)?|"
    r"guns\s+n'?\s+roses|nirvana|pantera|dead\s+kennedys|ramones|the\s+cramps|"
    r"jane'?s\s+addiction|miley\s+cyrus|charli\s+xcx|tame\s+impala|gorillaz)\b"
)

KNOWN_CONCERT_RELEASE_TITLES_RE = re.compile(
    r'(?i)(?:disasterpieces|live\s+tonight!?\s+sold\s+out|scenes\s+from\s+"?gift"?|'
    r"far\s+beyond\s+poughkeepsie|tiny\s+desk\s+concert|the\s+lost\s+performances|"
    r"mtv\s+unplugged|live\s+in\s+ritz|live\s+at\s+scala|live\s+in\s+rio)"
)

BROKEN_CONCERT_TITLE_RE = re.compile(
    r"(?i)^(?:\(\s*(?:\d+\s*hours?|incomplete|woc|full|live|concert|part\s*\d+)\s*\)|"
    r"[,\.\-–—:;)\]]+\s*|[0-9]{1,4}\s*[-–]\s*[0-9]{1,4}$)"
)

SINGLE_SONG_CLIP_RE = re.compile(
    r"(?i)(?:performed\s+by\s+.+\s+at\s+the\s+|here\s+without\s+you\s+live|"
    r"pre-?concert\s+talk|soundcheck|promo\s+clip|tv\s+spot|commercial\s+break)"
)

BAD_IMAGE_EXT_RE = re.compile(r"(?i)\.(?:svg|ogg|ogv|webm|mp3|wav|flac|pdf|djvu|tif|tiff)$")
BAD_IMAGE_NAME_RE = re.compile(
    r"(?i)(?:logo|icon|flag|map|signature|autograph|wordmark|coat_of_arms|diagram|"
    r"commons-logo|wikidata|wikipedia|ambox|stub|disambig|question_book|padlock|edit-clear)"
)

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
    r"opening\s+to|closing\s+to|1\s+song|3\s+songs|rehearsal|soundcheck|behind\s+the\s+scenes|"
    r"outtakes|unaired\s+songs|help\s+video|promo\s+screener|private\s+home\s+movies)\b|"
    # Istočnjački / japanski / korejski / kineski / tajlandski / armenski / indijski ne-mainstream izvođači i lokacije
    r"\b(?:hoshino\s+gen|nhk|bsp4k|t-ara|illit|momoko|hiromi|riyu\s+kosaka|penpals|"
    r"haruomi\s+hosono|haroumi\s+hosono|ryuichi\s+sakamoto|yellow\s+magic\s+orchestra|\bymo\b|"
    r"momoe\s+yamaguchi|incapacitants|chiral\s+night|akasaka\s+blitz|zepp\s+tokyo|"
    r"shimokitazawa|lingyuan\s+yousa|langgalamu|ployfun|ployanda|ploy\s+anda|"
    r"naka\s+market|phuket|patong|thailand|jakarta|armenchik|harout\s+balyan|"
    r"razmik\s+amyan|yerevan|erevan|armenian|daler\s+mehndi|sufi\s+festival|"
    r"anoushka\s+shankar|jenny\s+tseng|lisa\s+ono|\bkodo\b|vic\s+mignogna|maliq|"
    r"yoko\s+oginome|yamato\s*-\s*tamashy)\b|"
    # Japanski / VTuber / Kohaku / vijetnamski / srpski TV Pink & narodnjaci / ASMR / Twitch / WWE / šetnje / glazbeni spotovi
    r"\b(?:k[oō]haku|uta\s+gassen|mika\s+nakashima|seishiro\s+kato|hololive|nijisanji|vtuber|"
    r"tsunomaki|watame|mori\s+calliope|tam\s+ca|bolsa|paris\s+by\s+night|thuy\s+nga|"
    r"liveshow\s+lam|lam\s+tr[uư][oờ]ng|h[aả]i\s+ngo[aạ]i|l[oờ]i\s+tr[aá]i\s+tim|"
    r"serbian\s+90'?s\s+pop|tv\s+pink|grand\s+parada|zvezde\s+granda|turbo[\s-]*folk|"
    r"tenacious\s+d\s+fuck\s+her\s+gently|mother\s+superior\s+jaded|cherokee\s+ooh\s+wee|"
    r"buckcherry\s+ridin|wildhearts\s+suckerpunch|buck\s+owens\s+&\s+ringo\s+starr|"
    r"wwe\s*2k\d*|road\s+to\s+glory|tlc\s+qualifications|walking\s+in\s+ancient|"
    r"mykonos\s+island|mommy\s+(?:licks|kisses)\s+away|syndicated\s+broadcast|"
    r"official\s+(?:music\s+)?video|music\s+video|promo\s+video|lyric\s+video)\b|"
    r"!(?:asmr|discord|throne|tip|stab|stalk|battle)|"
    # Kinesko, japansko, korejsko pismo i ćirilica
    r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af\u0400-\u04ff]"
    r")"
)


def parse_mp4_mvhd_duration_secs(buf):
    """Parses MP4/MOV movie header atom (`mvhd`) from raw bytes to extract exact duration in seconds."""
    idx = 0
    n = len(buf)
    while True:
        pos = buf.find(b"mvhd", idx)
        if pos == -1 or pos < 4:
            break
        box_size = struct.unpack(">I", buf[pos - 4:pos])[0]
        if box_size >= 28 and pos + 20 <= n:
            version = buf[pos + 4]
            if version == 0 and pos + 24 <= n:
                timescale, duration = struct.unpack(">II", buf[pos + 16:pos + 24])
                if timescale > 0 and duration > 0:
                    secs = int(duration // timescale)
                    if 10 <= secs <= 36000:
                        return secs
            elif version == 1 and pos + 36 <= n:
                timescale, duration = struct.unpack(">IQ", buf[pos + 24:pos + 36])
                if timescale > 0 and duration > 0:
                    secs = int(duration // timescale)
                    if 10 <= secs <= 36000:
                        return secs
        idx = pos + 4
    return 0


def parse_mkv_duration_secs(buf):
    """Parses Matroska/WebM EBML Segment Info (`TimecodeScale` 0x2AD7B1 + `Duration` 0x4489) in seconds."""
    dur_pos = buf.find(b"\x44\x89")
    if dur_pos == -1 or dur_pos + 3 >= len(buf):
        return 0
    size_byte = buf[dur_pos + 2]
    dur_val = 0.0
    if size_byte == 0x84 and dur_pos + 7 <= len(buf):
        dur_val = struct.unpack(">f", buf[dur_pos + 3:dur_pos + 7])[0]
    elif size_byte == 0x88 and dur_pos + 11 <= len(buf):
        dur_val = struct.unpack(">d", buf[dur_pos + 3:dur_pos + 11])[0]
    if dur_val <= 0:
        return 0

    scale = 1_000_000  # default 1 ms in ns
    sc_pos = buf.find(b"\x2a\xd7\xb1")
    if sc_pos != -1 and sc_pos + 4 < len(buf):
        sc_sz = buf[sc_pos + 3] & 0x0F
        if 1 <= sc_sz <= 8 and sc_pos + 4 + sc_sz <= len(buf):
            raw_sc = int.from_bytes(buf[sc_pos + 4:sc_pos + 4 + sc_sz], "big")
            if raw_sc > 0:
                scale = raw_sc

    secs = int((dur_val * scale) / 1_000_000_000.0)
    return secs if 10 <= secs <= 36000 else 0


def probe_stream_container_duration_mins(stream_url):
    """Reads first 192 KB and last 192 KB via HTTP Range requests to get exact duration from MP4 moov/mvhd or MKV header."""
    if not stream_url or not stream_url.startswith("http"):
        return 0
    headers_base = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }
    try:
        # 1. Head probe (first 192 KB — covers fast-start MP4 moov and MKV EBML Info)
        h1 = dict(headers_base)
        h1["Range"] = "bytes=0-196607"
        r1 = requests.get(stream_url, headers=h1, timeout=(4, 7), allow_redirects=True)
        if r1.status_code in (200, 206) and r1.content:
            secs = parse_mp4_mvhd_duration_secs(r1.content) or parse_mkv_duration_secs(r1.content)
            if secs > 0:
                return max(1, secs // 60)

            # Parse total file size from Content-Range: bytes 0-196607/TOTAL
            cr = r1.headers.get("Content-Range") or ""
            total_size = 0
            if "/" in cr:
                try:
                    total_size = int(cr.rsplit("/", 1)[-1])
                except Exception:
                    total_size = 0

            # 2. Tail probe (last 256 KB — covers non-faststart MP4 files where moov atom sits at EOF)
            if total_size > 300_000:
                start_tail = max(0, total_size - 262_144)
                h2 = dict(headers_base)
                h2["Range"] = f"bytes={start_tail}-{total_size - 1}"
                r2 = requests.get(stream_url, headers=h2, timeout=(4, 7), allow_redirects=True)
                if r2.status_code in (200, 206) and r2.content:
                    secs = parse_mp4_mvhd_duration_secs(r2.content) or parse_mkv_duration_secs(r2.content)
                    if secs > 0:
                        return max(1, secs // 60)
    except Exception:
        pass
    return 0


def resolve_concert_runtime_mins(row):
    """Returns accurate duration in minutes: uses DB value if >= 25m, otherwise verifies via Archive.org JSON and MP4/MKV container probe."""
    db_dur = int(row.get("archive_runtime") or 0)
    if db_dur >= 25:
        return db_dur

    ident = str(row.get("archive_id") or "").split(",")[0].strip()
    stream_url = str(row.get("stream_url") or "").strip()

    meta_mins = 0
    if ident and not ident.startswith("http"):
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
                    best_secs = secs
                    break
                if secs > best_secs:
                    best_secs = secs
            if best_secs > 0:
                meta_mins = max(1, best_secs // 60)
        except Exception:
            pass

    # If metadata reports >= 25 mins, trust it
    if meta_mins >= 25:
        return meta_mins

    # Metadata was missing (0) or suspiciously short (e.g. 20-21 mins) -> probe actual MP4/MKV container header/tail!
    probed_mins = probe_stream_container_duration_mins(stream_url)
    if probed_mins > 0:
        return probed_mins

    return meta_mins or db_dur


def extract_artist_and_event(title):
    clean = re.sub(r"\(\d{4}\)", "", str(title or "")).strip()
    clean = re.sub(r"^[\s,.\-–—:;)\]]+", "", clean).strip()
    low = clean.lower()

    matched_artist = ""
    for artist in ALL_KNOWN_ARTISTS:
        if len(artist) >= 3 and re.search(rf"(?i)\b{re.escape(artist.lower())}\b", low):
            matched_artist = artist
            break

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

    tmdb_queries = []
    if artist and event_phrase:
        tmdb_queries.append(f"{artist} {event_phrase}")
    tmdb_queries.append(clean_title)
    for tq in dict.fromkeys(tmdb_queries):
        u = fetch_tmdb_concert_poster(tq, year, used_urls)
        if u:
            return u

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

    if artist:
        key = artist.lower()
        if key not in artist_pool_cache:
            pool = []
            pool.extend(fetch_wikipedia_page_images([artist, f"{artist} band"], set()))
            pool.extend(fetch_wikimedia_commons_photos(artist, set()))
            artist_pool_cache[key] = list(dict.fromkeys(pool))

        for u in artist_pool_cache.get(key, []):
            if u not in used_urls:
                return u

    return ""


def is_clean_full_concert(row, probe_runtime=True):
    raw_title = str(row.get("title") or "").strip()
    title = re.sub(r"^[\s,.\-–—:;)\]]+", "", raw_title).strip()
    ident = str(row.get("archive_id") or "").strip()
    stream_url = str(row.get("stream_url") or "").strip()

    if not title or len(title) < 4 or not stream_url:
        return False, "prazan naslov ili stream"
    if BROKEN_CONCERT_TITLE_RE.search(title) or GENERIC_CONCERT_TITLE_RE.match(title):
        return False, "neispravan naziv"
    if SINGLE_SONG_CLIP_RE.search(title):
        return False, "pojedinačna pjesma / najava"
    if STRICT_NON_CONCERT_JUNK_RE.search(f"{ident} {title}"):
        return False, "ne-koncertni sadržaj / dječje / sport / politika / Azija"

    is_whitelisted_artist = bool(SAFE_CONCERT_ARTIST_WHITELIST_RE.search(f"{ident} {title}"))
    if not is_whitelisted_artist:
        if contains_hentai_or_adult(ident, title) or contains_blocked_regional_or_arabic(ident, title):
            return False, "18+ ili blokirana regija"

    if CONCERT_JUNK_RE.search(f"{ident} {title}"):
        return False, "junk/intervju/trailer"
    if NON_MAINSTREAM_CONCERT_RE.search(f"{ident} {title}"):
        return False, "ne-mainstream jezik/regija"

    matched_artist, _, _ = extract_artist_and_event(title)
    is_live_event = bool(
        re.search(
            r"(?i)\b(live|concert|koncert|tour|unplugged|festival|wembley|budokan|montreux|ritz|scala|divas|wacken|glastonbury|woodstock|arena|stadium)\b",
            f"{ident} {title}",
        )
    ) or bool(KNOWN_CONCERT_RELEASE_TITLES_RE.search(title))

    if not is_live_event and not matched_artist:
        return False, "nema oznake koncerta ni poznatog izvođača"

    dur = resolve_concert_runtime_mins(row) if probe_runtime else int(row.get("archive_runtime") or 0)
    if dur > 0 and int(row.get("archive_runtime") or 0) != dur:
        row["archive_runtime"] = dur
        supabase_patch_row("catalog_items", row["id"], {"archive_runtime": dur})

    if 0 < dur < 22:
        return False, f"prekratko / glazbeni spot ({dur} min < 22 min)"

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
    title = str(row.get("title") or "").strip()
    ident = str(row.get("archive_id") or "").strip()
    rel_year = int(row.get("release_year") or 0)
    tmdb_id = int(row.get("tmdb_id") or 0)

    has_concert_word = bool(TRUE_CONCERT_EVENT_RE.search(f"{title} {ident}")) or bool(KNOWN_CONCERT_RELEASE_TITLES_RE.search(title))
    matched_artist, _, _ = extract_artist_and_event(title)

    if matched_artist:
        is_ambiguous = matched_artist.lower() in AMBIGUOUS_SINGLE_WORD_BANDS
        has_artist_prefix = bool(re.match(rf"(?i)^{re.escape(matched_artist.lower())}\s*[:\-–—]", title))
        if not is_ambiguous or has_artist_prefix or has_concert_word:
            return False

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

    is_animated = 16 in genre_ids

    is_music_doc = (99 in genre_ids) and (
        has_concert_word
        or 10402 in genre_ids
        or bool(re.search(r"(?i)\b(?:band|bend|glazb|rock|punk|metal|jazz|blues|singer|pjevač|turnej|album|koncert|festival|woodstock|pink\s+floyd|queen|metallica|nirvana|beatles|stones|bowie|megadeth|iron\s+maiden|ac/dc|radiohead)\b", f"{orig_t} {hr_t} {overview}"))
    )
    had_existing_movie_tmdb = int(row.get("tmdb_id") or 0) > 0
    if had_existing_movie_tmdb and not is_music_doc and not has_concert_word:
        pass
    else:
        is_concert_music_film = (10402 in genre_ids) and not is_animated and (
            has_concert_word or (99 in genre_ids) or (not had_existing_movie_tmdb and vote_cnt < 250)
        )
        if is_music_doc or is_concert_music_film:
            return False

    if has_concert_word and not is_animated:
        return False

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
    with state_lock:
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


def recover_mistakenly_disabled_concerts(all_concert_rows):
    """Vraća prave koncerte koji su bili ugašeni zbog netočnog 20-21 min podatka ili lažnog filtera (npr. Alice In Chains, Slip Knot, Guns N' Roses)."""
    disabled_candidates = [
        r for r in all_concert_rows
        if not r.get("is_valid", True) and str(r.get("stream_url") or "").strip()
    ]
    if not disabled_candidates:
        return

    recovered = [0]

    def check_recover_item(item):
        t_str = str(item.get("title") or "").strip()
        # First fast-filter out obvious junk without hitting network
        ok_fast, _ = is_clean_full_concert(item, probe_runtime=False)
        if not ok_fast and not RECOVER_CONCERT_TITLE_RE.search(t_str):
            return
        # Now probe actual container duration if runtime was < 25m
        ok_full, _ = is_clean_full_concert(item, probe_runtime=True)
        if ok_full or RECOVER_CONCERT_TITLE_RE.search(t_str):
            c_genre = classify_concert_genre(t_str, "", "", None)
            patch = {
                "media_type": "concert",
                "is_valid": True,
                "genres": [c_genre],
            }
            if int(item.get("archive_runtime") or 0) > 0:
                patch["archive_runtime"] = int(item["archive_runtime"])
            supabase_patch_row("catalog_items", item["id"], patch)
            item["is_valid"] = True
            item["genres"] = [c_genre]
            with state_lock:
                recovered[0] += 1
            print(f"  ↺ [VRAĆEN KONCERT] {t_str} ({item.get('archive_runtime') or '?'} min) -> [{c_genre}]", flush=True)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(check_recover_item, disabled_candidates))

    if recovered[0]:
        print(f"  ↺ Ukupno vraćeno {recovered[0]} koncerata.", flush=True)


def run_concerts_audit():
    start_ts = time.monotonic()
    print("=== [CONCERT AUDIT & UNIQUE POSTERS] Čišćenje koncerata, provjera kontejnera i dohvat plakata ===", flush=True)

    _, existing_movie_tmdb_ids, _, _ = fetch_existing_catalog_state("movie")
    _, _, _, all_rows = fetch_existing_catalog_state("concert")

    recover_mistakenly_disabled_concerts(all_rows)

    active_rows = [r for r in all_rows if r.get("is_valid", True)]
    print(f"  Ukupno koncerata u bazi: {len(all_rows)} | Aktivnih: {len(active_rows)}", flush=True)

    disabled_count = [0]
    reclassified_count = [0]
    kept_candidates = []

    def evaluate_row(row):
        if check_and_reclassify_non_concert_movie(row, existing_movie_tmdb_ids):
            with state_lock:
                reclassified_count[0] += 1
            return
        ok, reason = is_clean_full_concert(row, probe_runtime=True)
        if not ok:
            supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
            with state_lock:
                disabled_count[0] += 1
                cnt = disabled_count[0]
            if cnt <= 40 or cnt % 100 == 0:
                print(f"  ✕ Ugašen koncert ({reason}): {row.get('title')}", flush=True)
        else:
            with state_lock:
                kept_candidates.append(row)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(evaluate_row, active_rows))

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
        f"  Čišćenje završeno: prebačeno u filmove/crtiće {reclassified_count[0]}, ugašeno {disabled_count[0]} nekvalitetnih/kratkih + {dup_disabled} duplikata | "
        f"Ostalo {len(final_kept)} čistih koncerata.",
        flush=True,
    )

    final_kept.sort(
        key=lambda x: (
            -compute_concert_mainstream_bonus(x[0].get("archive_id") or "", x[0].get("title") or ""),
            -float(x[0].get("popularity_score") or 0),
        )
    )

    used_poster_urls = set()
    for row, _, _ in final_kept:
        p = (row.get("poster_url") or "").strip()
        if p and "archive.org/services/img/" not in p:
            used_poster_urls.add(p)

    artist_pool_cache = {}
    updated_count = [0]
    posters_found = [0]
    processed_count = [0]

    def enrich_and_patch_concert(item_tuple):
        row, clean_t, parsed_y = item_tuple
        row_id = row["id"]
        orig_title = (row.get("title") or "").strip()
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
            with state_lock:
                snapshot_used = set(used_poster_urls)
            found_u = find_unique_concert_poster(fixed_title, rel_year, snapshot_used, artist_pool_cache)
            if found_u:
                with state_lock:
                    if found_u not in used_poster_urls:
                        used_poster_urls.add(found_u)
                        new_poster = found_u
                        posters_found[0] += 1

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
            with state_lock:
                updated_count[0] += 1

        with state_lock:
            processed_count[0] += 1
            p_now = processed_count[0]
        if p_now % 200 == 0:
            print(
                f"  ... Obrađeno {p_now}/{len(final_kept)} koncerata | Ažurirano: {updated_count[0]}, novih jedinstvenih plakata: {posters_found[0]}",
                flush=True,
            )

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(enrich_and_patch_concert, final_kept))

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [CONCERT AUDIT ZAVRŠEN za {elapsed:.1f} min] Aktivno koncerata: {len(final_kept)} | "
        f"Ažurirano: {updated_count[0]} | Novih jedinstvenih plakata: {posters_found[0]} ===",
        flush=True,
    )


if __name__ == "__main__":
    run_concerts_audit()
