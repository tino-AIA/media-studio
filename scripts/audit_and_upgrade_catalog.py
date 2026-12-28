import json
import os
import random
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

socket.setdefaulttimeout(22)

_ORIG_SESSION_REQUEST = requests.Session.request
_ORIG_API_REQUEST = requests.api.request


class _ArchiveRateController:
    """Globalni limiter i zaštita od zagušenja / blokade na Archive.org-u tijekom HEAD + TAIL čitanja."""
    def __init__(self, min_interval=0.065):
        self._lock = threading.Lock()
        self._min_interval = min_interval
        self._next_allowed = 0.0
        self._cooldown_until = 0.0
        self.throttle_events = 0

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

    def report_congestion(self, url):
        if "archive.org" not in str(url):
            return
        with self._lock:
            self.throttle_events += 1
            now = time.monotonic()
            self._min_interval = min(0.28, self._min_interval + 0.015)
            self._cooldown_until = max(self._cooldown_until, now + random.uniform(3.0, 5.5))


_RATE_CTRL = _ArchiveRateController(min_interval=0.065)


def _smart_http_request(orig_fn, self_or_method, method_or_url, *args, **kwargs):
    is_session = orig_fn is _ORIG_SESSION_REQUEST
    url = str(method_or_url if is_session else args[0] if args else kwargs.get("url", ""))

    if "supabase.co" in url:
        kwargs["timeout"] = (5, 25)
        return orig_fn(self_or_method, method_or_url, *args, **kwargs)

    if kwargs.get("timeout") is None:
        kwargs["timeout"] = (4.5, 10.0)

    is_ia = "archive.org" in url
    max_attempts = 2 if is_ia else 1

    for attempt in range(max_attempts):
        if is_ia:
            _RATE_CTRL.wait_slot(url)
        try:
            resp = orig_fn(self_or_method, method_or_url, *args, **kwargs)
            if is_ia and resp.status_code in (429, 500, 502, 503, 504):
                _RATE_CTRL.report_congestion(url)
                if attempt + 1 < max_attempts:
                    time.sleep(1.2 + random.uniform(0.2, 0.6))
                    continue
            return resp
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            if is_ia:
                _RATE_CTRL.report_congestion(url)
            if attempt + 1 < max_attempts:
                time.sleep(1.0 + random.uniform(0.2, 0.5))
                continue
            raise


def _enforced_timeout_request(self, method, url, *args, **kwargs):
    return _smart_http_request(_ORIG_SESSION_REQUEST, self, method, url, *args, **kwargs)


def _enforced_api_request(method, url, **kwargs):
    return _smart_http_request(_ORIG_API_REQUEST, method, url, **kwargs)


requests.Session.request = _enforced_timeout_request
requests.api.request = _enforced_api_request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sync_common as sc
from sync_authors import AUTHORS as _CURATED_AUTHORS
from sync_common import (
    CURATED_CANON_ARCHIVE_SLUGS,
    ENGLISH_OR_ORIG_TRACK_NAME_RE,
    EX_YU_ISO_639_2,
    EX_YU_LANGUAGES,
    EXPLICIT_DUB_KEYWORDS,
    EXTENDED_CUT_TAG_RE,
    FOREIGN_TRACK_NAME_RE,
    ISO_639_1_TO_2,
    MAINSTREAM_PRODUCTION_LANGS,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    compute_hollywood_popularity_score,
    compute_true_quality_score,
    determine_primary_genres,
    extract_year_from_text,
    fetch_existing_catalog_state,
    flush_audit_log,
    has_foreign_explicit_dub_keyword,
    get_archive_item_details,
    get_tmdb_movie_details,
    has_multiple_tmdb_versions,
    inspect_media_container_full,
    inspect_stream_audio_tracks,
    is_allowed_mainstream_production,
    is_ex_yu_content,
    is_text_untranslated_to_croatian,
    pick_best_video_file,
    sanitize_tmdb_rating,
    supabase_patch_row,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)

# Uvozimo HEAD + TAIL inspekciju i pomoćne provjere iz audit_mismatched_streams.py (v2.2)
from audit_mismatched_streams import (
    DUAL_OR_SUBBED_RELEASE_RE,
    SPECIAL_EDITION_PROTECT_RE,
    _candidate_matches_any_expected,
    _extract_meaningful_container_titles,
    _read_head_and_tail_full,
    _track_name_looks_foreign,
    _track_name_matches_allowed_lang,
    get_all_tmdb_known_titles,
    get_tmdb_imdb_id_on_demand,
)

mem_lock = threading.RLock()


def _create_fresh_http_session():
    sess = requests.Session()
    sess.headers.update({"User-Agent": "MediaStudioCatalogAuditUpgrade/5.4 (+https://archive.org)"})
    adp = requests.adapters.HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=0)
    sess.mount("https://", adp)
    sess.mount("http://", adp)
    if hasattr(sc, "session"):
        sc.session = sess
    return sess


_HTTP_SESSION = _create_fresh_http_session()


def _parse_cli_int(flag, default_val):
    for i, arg in enumerate(sys.argv[1:], start=1):
        if arg == flag and i + 1 < len(sys.argv) and sys.argv[i + 1].isdigit():
            return int(sys.argv[i + 1])
        if arg.startswith(f"{flag}=") and arg.split("=", 1)[1].isdigit():
            return int(arg.split("=", 1)[1])
    return default_val


MAX_AUDIT_DURATION_SECONDS = _parse_cli_int("--minutes", 150) * 60
BATCH_MOVIES_PER_RUN = _parse_cli_int("--limit", 15000)
MAX_COPIES_PER_MOVIE = 3
CHECKPOINT_ARCHIVE_ID = "checkpoint:catalog_audit_v5_5"


def load_audit_checkpoint():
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
                return set(int(x) for x in (data.get("audited_tmdb_ids") or []))
    except Exception:
        pass
    return set()


def save_audit_checkpoint(audited_ids):
    try:
        supabase_upsert(
            "catalog_items",
            [{
                "archive_id": CHECKPOINT_ARCHIVE_ID,
                "tmdb_id": 0,
                "title": "Catalog Mainstream Region, Genre & Quality Audit Checkpoint v5.4",
                "media_type": "movie",
                "genres": [],
                "release_year": 0,
                "rating": 0.0,
                "popularity_score": -9999.0,
                "description_hr": json.dumps({"audited_tmdb_ids": sorted(audited_ids)}, ensure_ascii=False),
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


def fetch_movie_ratings_map():
    """Dohvaća trenutni rating, is_featured i last_updated_by za sve filmove radi brzog preskakanja već pregledanih streamova."""
    ratings_map = {}
    offset = 0
    page_size = 1000
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
    }
    while True:
        h = dict(headers)
        h["Range"] = f"{offset}-{offset + page_size - 1}"
        try:
            r = _HTTP_SESSION.get(
                f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,rating,is_featured,last_updated_by&media_type=eq.movie&is_valid=eq.true&order=id.asc",
                headers=h,
                timeout=(5, 15),
            )
            if r.status_code not in (200, 206):
                break
            batch = r.json() or []
            if not batch:
                break
            for item in batch:
                ratings_map[item["id"]] = (
                    float(item.get("rating") or 0.0),
                    bool(item.get("is_featured", False)),
                    str(item.get("last_updated_by") or ""),
                )
            if len(batch) < page_size:
                break
            offset += page_size
        except Exception:
            break
    return ratings_map


def inspect_stream_with_head_tail(s_url, arch_id, title, details, orig_lang, rel_year, tmdb_rt, arch_rt):
    """
    Obavezno čitanje HEAD + TAIL kontejnera za svaki film prije bilo kakvog uklanjanja ili ocjene kvalitete.
    Vraća (is_bad, bad_reason, c_info).
    """
    if not s_url.startswith("http"):
        return True, "prazan stream_url", {}

    c_info = _read_head_and_tail_full(s_url, archive_id=arch_id)
    if c_info.get("confirmed_dead"):
        return True, "potvrđeno obrisan/mrtav stream na Archive.org", c_info

    f_sz = int(c_info.get("file_size") or 0)
    if c_info.get("audio_count", 0) > 0 and c_info.get("video_count", 0) == 0 and (0 < f_sz < 220_000_000):
        return True, "audio-only datoteka bez video slike", c_info

    # Nijemi filmovi (1890-1929) nikad nisu strana sinkronizacija
    if 1890 <= rel_year <= 1929:
        return False, "ok_silent_era", c_info

    fn_decoded = unquote(s_url.split("/")[-1]) if "/" in s_url else arch_id
    file_and_id_blob = f"{arch_id} {fn_decoded}"
    is_dual_or_subbed = bool(DUAL_OR_SUBBED_RELEASE_RE.search(file_and_id_blob))
    is_special_cut = bool(SPECIAL_EDITION_PROTECT_RE.search(f"{title} {file_and_id_blob}"))

    # Provjera ugrađenog IMDb ID-a i naslova iz HEAD + TAIL kontejnera
    expected_titles = get_all_tmdb_known_titles(int(details.get("tmdb_id") or 0), details=details, local_title=title)
    container_confirmed_film = False
    c_imdb = str(c_info.get("imdb_id") or "").strip().lower()
    exp_imdb = get_tmdb_imdb_id_on_demand(int(details.get("tmdb_id") or 0), details=details)
    if c_imdb.startswith("tt") and exp_imdb.startswith("tt"):
        if c_imdb != exp_imdb:
            return True, f"IMDb u kontejneru {c_imdb} != {exp_imdb}", c_info
        container_confirmed_film = True

    for ct in _extract_meaningful_container_titles(c_info):
        if expected_titles and _candidate_matches_any_expected(ct, expected_titles):
            container_confirmed_film = True

    # Provjera stvarnog trajanja iz kontejnera (uz punu zaštitu za Director's Cut / Extended / Redux / Spicediver)
    container_rt = int(c_info.get("container_runtime_min") or 0)
    eff_actual_rt = container_rt if container_rt > 0 else arch_rt
    is_doc = 99 in (details.get("genre_ids") or [])
    if not is_doc and tmdb_rt >= 70 and eff_actual_rt > 0:
        if is_special_cut:
            min_ok = int(tmdb_rt * 0.55)
            max_ok = min(460, int(tmdb_rt * 2.45))
        else:
            min_ok = int(tmdb_rt * 0.68)
            max_ok = max(int(tmdb_rt * 1.45), min(255, int(tmdb_rt * 1.75)))
        if eff_actual_rt < min_ok or eff_actual_rt > max_ok:
            return True, f"nesklad trajanja kontejnera ({eff_actual_rt}m vs TMDB {tmdb_rt}m)", c_info

    # Provjera audio traka iz zaglavlja kontejnera (zaštita za Ex-Yu, dual-audio, eng-ita i neoznačene 'und' trake)
    if orig_lang and orig_lang not in EX_YU_LANGUAGES:
        allowed_iso = {"eng", "und", "zxx"} | EX_YU_ISO_639_2 | ISO_639_1_TO_2.get(orig_lang, set())
        track_cnt = int(c_info.get("audio_count") or 0)
        track_langs = c_info.get("langs") or set()
        track_names = c_info.get("track_names") or []

        if track_names:
            allowed_tnames = [tn for tn in track_names if _track_name_matches_allowed_lang(tn, orig_lang)]
            foreign_tnames = [tn for tn in track_names if _track_name_looks_foreign(tn, orig_lang)]
            if foreign_tnames and not allowed_tnames and len(foreign_tnames) >= max(1, track_cnt):
                return True, f"strana audio traka u kontejneru ({track_names[:3]})", c_info

        if track_cnt >= 1 and track_langs and not (track_langs & {"und", "zxx"}):
            if not (track_langs & allowed_iso):
                return True, f"strani jezik zvuka u kontejneru {sorted(track_langs)} != {orig_lang}", c_info

        # Eksplicitne oznake sinkronizacije u nazivu datoteke (ali NIKAD titlovi poput legendado / sub-esp / ens!)
        if not is_dual_or_subbed and not container_confirmed_film:
            has_eng_tag = bool(re.search(r"(?i)(?:^|[\W_])(eng|english|orig|original)(?:$|[\W_])", file_and_id_blob))
            if not has_eng_tag and has_foreign_explicit_dub_keyword(file_and_id_blob, orig_lang):
                return True, f"oznaka strane sinkronizacije u nazivu ({orig_lang})", c_info

    return False, "ok", c_info


def search_clean_replacement_on_archive(details, rel_year, existing_archive_ids):
    if not is_allowed_mainstream_production(details):
        return None, None, 0

    orig_lang = str(details.get("original_language") or "").lower()
    tmdb_rt = int(details.get("runtime") or 0)
    titles_to_try = []
    for t in (details.get("orig_title"), details.get("en_title"), details.get("hr_title")):
        if t and t not in titles_to_try:
            titles_to_try.append(t)

    for q_title in titles_to_try[:2]:
        safe_q = re.sub(r'["\\]', " ", q_title).strip()
        if len(safe_q) < 2:
            continue
        q = (
            f'mediatype:movies AND title:("{safe_q}") '
            f'AND format:("MPEG4" OR "Matroska") '
            f'AND item_size:[500000000 TO *]'
        )
        try:
            r = _HTTP_SESSION.get(
                "https://archive.org/advancedsearch.php",
                params={
                    "q": q,
                    "fl[]": ["identifier", "title", "year", "downloads"],
                    "sort[]": "downloads desc",
                    "rows": 12,
                    "page": 1,
                    "output": "json",
                },
                timeout=(5, 10),
            )
            docs = ((r.json() or {}).get("response") or {}).get("docs") or [] if r.status_code == 200 else []
        except Exception:
            docs = []

        for doc in docs:
            ident = (doc.get("identifier") or "").strip()
            if not ident or ident in existing_archive_ids or ident.lower().startswith(("youtube-", "yt-")):
                continue
            videos, arch_md = get_archive_item_details(ident, min_size_mb=250, allow_mkv=True)
            if len(videos) > 4:
                continue
            valid_vids = [v for v in videos if 250 <= float(v.get("size_mb") or 0) <= 8500]
            if not valid_vids:
                continue
            best = pick_best_video_file(valid_vids)
            if not best:
                continue
            arch_rt = int(best.get("duration_mins") or 0)
            expected_titles = list({details["orig_title"], details["hr_title"], details.get("en_title", "")})
            ok, _ = validate_movie_match(
                ident,
                arch_md,
                arch_rt,
                details,
                expected_titles,
                rel_year,
                require_credits=has_multiple_tmdb_versions(details["orig_title"]),
                chosen_filename=best["filename"],
                chosen_size_mb=best["size_mb"],
            )
            if not ok:
                continue
            is_bad, _, _ = inspect_stream_with_head_tail(
                best["stream_url"], ident, details.get("hr_title") or q_title,
                details, orig_lang, rel_year, tmdb_rt, arch_rt
            )
            if is_bad:
                continue
            if not verify_stream_url_playable(best["stream_url"]):
                continue
            return ident, best, arch_rt
    return None, None, 0


def is_catalog_allowed_movie(details, rows):
    if is_allowed_mainstream_production(details):
        return True
    orig_lang = (details.get("original_language") or "").lower()
    countries = {str(c).upper().strip() for c in (details.get("countries") or []) if c}
    vote_cnt = int(details.get("vote_count") or 0)
    vote_avg = float(details.get("vote_average") or 0.0)
    if (countries & {"US", "GB", "UK", "CA", "AU", "NZ"}) and vote_cnt >= 100 and vote_avg >= 6.5:
        return True
    if orig_lang == "de" and "XG" in countries and vote_cnt >= 20:
        return True
    # Japanski filmski klasici i blockbusteri (npr. U carstvu osjetila, Kurosawa, Oshima, Miyazaki...)
    if (orig_lang == "ja" or "JP" in countries) and ((vote_cnt >= 250 and vote_avg >= 6.4) or vote_cnt >= 1000):
        return True
    if any("dirkie" in str(r.get("archive_id") or "").lower() for r in rows):
        return True
    return False


def restore_falsely_blocked_us_eu_movies():
    """Vraća dobre US/EU klasike koji su blokirani zbog TMDB jezične oznake."""
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
    }
    target_slugs = ["zorba-the-greek", "the-singing-ringing-tree", "dirkie", "1976-imperio-dos-sentidos-1080p"]
    for slug in target_slugs:
        try:
            r = _HTTP_SESSION.get(
                f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,title,archive_id,is_valid&media_type=eq.movie&archive_id=ilike.*{slug}*",
                headers=headers,
                timeout=(5, 15),
            )
            if r.status_code == 200:
                for row in (r.json() or []):
                    if not row.get("is_valid", True):
                        supabase_patch_row("catalog_items", row["id"], {"is_valid": True})
                        print(f"  ↺ [VRAĆEN KLASIK U FILMOVE] {row.get('title')} [{row.get('archive_id')}]", flush=True)
        except Exception:
            pass


def audit_and_upgrade_catalog():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_AUDIT_DURATION_SECONDS
    print(
        "=== [CATALOG AUDIT & UPGRADE v5.9] HEAD+TAIL kontejner pregled, Top 3 kopije, pametni skip i anti-throttle zaštita ===",
        flush=True,
    )
    restore_falsely_blocked_us_eu_movies()

    existing_archive_ids, _, _, all_movie_rows = fetch_existing_catalog_state("movie")
    ratings_map = fetch_movie_ratings_map()
    audited_ids = load_audit_checkpoint()

    by_tmdb = {}
    for row in all_movie_rows:
        if not row.get("is_valid", True):
            continue
        r_info = ratings_map.get(row["id"])
        if r_info:
            row["_cur_rating"] = r_info[0]
            row["_cur_featured"] = r_info[1]
            row["_last_updated_by"] = r_info[2]
        else:
            row["_cur_rating"] = 0.0
            row["_cur_featured"] = False
            row["_last_updated_by"] = ""
        mid = int(row.get("tmdb_id") or 0)
        if mid > 0:
            by_tmdb.setdefault(mid, []).append(row)

    _dub_hint_re = re.compile(
        r"(?i)(?:dublado|doblado|latino|castellano|espanol|español|conejo|pelicula|truefrench|vostfr|lektor|ozvuchka|дубляж|german|deutsch|italiano|french|spanish|portuguese|russian|episodio|episodi|galaxies|galàxies|esperança|guerra)"
    )

    _author_base_ids = {aid.strip().lower() for _, aid in _CURATED_AUTHORS if aid}

    def is_author_collection_row(r):
        aid_low = str(r.get("archive_id") or "").lower()
        base_id = aid_low.split(",tmdb-")[0].split(",mp4")[0].strip()
        return (
            "filmography" in aid_low
            or "complete-films" in aid_low
            or base_id in _author_base_ids
            or any(slug in aid_low for slug in CURATED_CANON_ARCHIVE_SLUGS)
        )

    def has_priority_issue(m):
        rows = by_tmdb[m]
        if len(rows) > MAX_COPIES_PER_MOVIE:
            return True
        for r in rows:
            if is_author_collection_row(r):
                return False
            gs = set(r.get("genres") or [])
            if any(str(g).lower() in ("18+ soft", "18+ hard", "18+") for g in gs):
                return False
            if _dub_hint_re.search(f"{r.get('archive_id') or ''} {r.get('stream_url') or ''}"):
                return True
            if "Sci-Fi klasici" in gs and "Akcija i avantura" in gs:
                return True
        return False

    def priority_key(m):
        rows = by_tmdb[m]
        suspicious = 1 if has_priority_issue(m) else 0
        has_untranslated = any(is_text_untranslated_to_croatian(r.get("description_hr") or "") for r in rows)
        return (suspicious, len(rows), 1 if has_untranslated else 0)

    current_script_name, current_run_id = sc.get_active_script_context()
    freshly_touched_mids = {
        mid for mid, rows in by_tmdb.items()
        if any(
            current_run_id in str(r.get("_last_updated_by") or "")
            or any(
                k in str(r.get("_last_updated_by") or "")
                for k in ("mine_", "unpack_", "sync_movies", "rescue_disabled", "archive_radar")
            )
            for r in rows
        )
    }
    pending_mids = [mid for mid in by_tmdb if mid not in audited_ids or mid in freshly_touched_mids]
    pending_mids.sort(key=lambda m: (1 if m in freshly_touched_mids else 0, priority_key(m)), reverse=True)

    if not pending_mids:
        print("  Svi filmovi u katalogu su već prošli reviziju — resetiranje ciklusa!", flush=True)
        audited_ids.clear()
        pending_mids = sorted(by_tmdb.keys(), key=priority_key, reverse=True)

    batch_mids = pending_mids[:BATCH_MOVIES_PER_RUN]
    print(
        f"  Ukupno aktivnih filmova: {len(by_tmdb)} | Već revidirano: {len(audited_ids)} | "
        f"U ovom paketu (s obveznim HEAD+TAIL pregledom): {len(batch_mids)} filmova.",
        flush=True,
    )

    stats = {
        "reranked": 0,
        "ratings_fixed": 0,
        "non_mainstream_blocked": 0,
        "multi_audio_found": 0,
        "dub_removed": 0,
        "excess_trimmed": 0,
        "upgraded_replaced": 0,
        "translated_hr": 0,
    }

    def audit_single_movie(mid):
        if time.monotonic() > deadline_ts:
            return False
        rows = by_tmdb.get(mid) or []
        if not rows:
            return True

        is_protected_row = any(
            any(str(g).lower() in ("18+ soft", "18+ hard", "18+", "ex-yu klasici", "ex-yu animirani") for g in (r.get("genres") or []))
            for r in rows
        )
        if is_protected_row:
            return True

        details = get_tmdb_movie_details(mid)
        if not details:
            return False

        if details.get("adult"):
            return True

        has_author_protected = any(is_author_collection_row(r) for r in rows)
        if not has_author_protected and not is_catalog_allowed_movie(details, rows):
            orig_lang_blk = (details.get("original_language") or "").lower()
            countries_blk = sorted({str(c).upper().strip() for c in (details.get("countries") or []) if c})
            countries_str = ",".join(countries_blk) or "?"
            for r in rows:
                blk_patch = {"is_valid": False}
                if orig_lang_blk:
                    blk_patch["original_language"] = orig_lang_blk
                if countries_blk:
                    blk_patch["production_countries"] = countries_blk
                supabase_patch_row("catalog_items", r["id"], blk_patch)
                print(
                    f"  ✕ [BLOKIRANO | lang:{orig_lang_blk or '?'} | zemlje:{countries_str} | "
                    f"TMDB {details.get('vote_average', 0)}/10 ({details.get('vote_count', 0)} glas.)] "
                    f"{r.get('title') or details.get('hr_title')} ({r.get('release_year') or ''}) [{r.get('archive_id')}]",
                    flush=True,
                )
            with mem_lock:
                stats["non_mainstream_blocked"] += len(rows)
            return True

        orig_lang = (details.get("original_language") or "").lower()
        rel_year = extract_year_from_text(details.get("release_date") or "") or int(rows[0].get("release_year") or 0)
        hr_title = (details.get("hr_title") or "").strip()
        hr_overview = (details.get("overview_hr") or "").strip()
        vote_cnt = int(details.get("vote_count") or 0)
        vote_avg = float(details.get("vote_average") or 0.0)
        tmdb_rt = int(details.get("runtime") or 0)

        ex_yu = (
            any("ex-yu" in str(g).lower() for g in (rows[0].get("genres") or []))
            or is_ex_yu_content(orig_lang, details.get("countries"), details.get("orig_title"), hr_title, hr_overview)
        )
        effective_lang = "hr" if (ex_yu and orig_lang not in EX_YU_LANGUAGES) else orig_lang
        details_for_rank = dict(details)
        details_for_rank["original_language"] = effective_lang

        is_mainstream = (not effective_lang) or (effective_lang in MAINSTREAM_PRODUCTION_LANGS)
        sanitized_rating = sanitize_tmdb_rating(details_for_rank)
        clean_genres = determine_primary_genres(
            details["genre_ids"],
            details["companies"],
            details["orig_title"],
            hr_title,
            hr_overview,
            None,
            orig_lang=effective_lang,
            countries=details.get("countries"),
            rel_year=rel_year,
            vote_average=vote_avg,
            has_backdrop=bool(details.get("backdrop_path")),
            tmdb_id=mid,
        )[:3]
        if any(str(g).lower() == "povijesni" for g in (rows[0].get("genres") or [])) and "Povijesni" not in clean_genres:
            clean_genres = (["Povijesni"] + clean_genres)[:3]

        valid_scored = []
        needs_upgrade = False

        for r in rows:
            arch_id = str(r.get("archive_id") or "")
            base_ident = arch_id.split(",")[0]
            s_url = str(r.get("stream_url") or "")
            fn_from_url = unquote(s_url.split("/")[-1]) if "/" in s_url else arch_id
            old_title = str(r.get("title") or "").strip()
            old_desc = str(r.get("description_hr") or "").strip()
            old_rating = float(r.get("_cur_rating") or 0.0)
            old_featured = bool(r.get("_cur_featured", False))
            old_genres = list(r.get("genres") or [])
            row_is_author_pkg = is_author_collection_row(r)
            arch_rt_db = int(r.get("archive_runtime") or 0)

            is_suspicious_row = bool(_dub_hint_re.search(f"{arch_id} {s_url}")) or len(rows) > MAX_COPIES_PER_MOVIE
            if s_url.startswith("http") and not is_suspicious_row:
                is_bad_stream, bad_reason, c_info = False, "ok_fast_pass", {"container_runtime_min": arch_rt_db, "audio_count": 1, "file_size": 0}
            else:
                # OBAVEZNO čitanje kontejnera s početka i kraja (HEAD + TAIL) za sumnjive ili višestruke (>3) unose!
                is_bad_stream, bad_reason, c_info = inspect_stream_with_head_tail(
                    s_url, arch_id, hr_title or old_title, details, orig_lang, rel_year, tmdb_rt, arch_rt_db
                )

            if is_bad_stream and not row_is_author_pkg:
                supabase_patch_row("catalog_items", r["id"], {"is_valid": False})
                with mem_lock:
                    stats["dub_removed"] += 1
                print(
                    f"  - [UKLONJEN NEISPRAVAN STREAM (HEAD+TAIL) | {bad_reason}] "
                    f"{hr_title or old_title} ({rel_year}) [{arch_id}]",
                    flush=True,
                )
                continue

            track_cnt = int(c_info.get("audio_count") or 0)
            is_multi = track_cnt >= 2

            videos, _ = ([], {})
            if len(rows) > MAX_COPIES_PER_MOVIE or arch_rt_db <= 0:
                videos, _ = get_archive_item_details(base_ident, min_size_mb=100, allow_mkv=True)

            matched_v = None
            for v in (videos or []):
                if v.get("stream_url") == s_url or os.path.basename(v.get("filename") or "") == fn_from_url:
                    matched_v = v
                    break

            w = matched_v.get("width", 0) if matched_v else 0
            h = matched_v.get("height", 0) if matched_v else 0
            sz = matched_v.get("size_mb", 0) if matched_v else (int(c_info.get("file_size") or 0) / (1024.0 * 1024.0))
            dur = (
                int(c_info.get("container_runtime_min") or 0)
                or (matched_v.get("duration_mins", 0) if matched_v else arch_rt_db)
            )
            is_deriv = matched_v.get("is_derivative", False) if matched_v else (".ia.mp4" in fn_from_url.lower())

            q_score = compute_true_quality_score(
                fn_from_url,
                size_mb=sz,
                duration_mins=dur,
                width=w,
                height=h,
                is_derivative=is_deriv,
                is_multi_audio=is_multi,
            )

            if is_multi:
                with mem_lock:
                    stats["multi_audio_found"] += 1

            if h > 0 and h < 540:
                needs_upgrade = True

            patch_payload = {}
            if dur > 0 and arch_rt_db <= 0:
                patch_payload["archive_runtime"] = dur

            new_pop = compute_hollywood_popularity_score(details_for_rank, rel_year, q_score)
            if is_mainstream and vote_cnt >= 2500 and vote_avg >= 7.6:
                new_pop += 1800.0

            old_pop = float(r.get("popularity_score") or 0.0)
            if abs(new_pop - old_pop) >= 25.0:
                patch_payload["popularity_score"] = round(new_pop, 2)

            if abs(sanitized_rating - old_rating) >= 0.1:
                patch_payload["rating"] = sanitized_rating

            if clean_genres and old_genres != clean_genres:
                patch_payload["genres"] = clean_genres

            new_featured = (
                is_mainstream
                and vote_cnt >= 1000
                and vote_avg >= 7.8
                and 16 not in (details.get("genre_ids") or [])
            )
            if new_featured != old_featured:
                patch_payload["is_featured"] = new_featured

            old_orig_lang = str(r.get("original_language") or "").strip().lower()
            if orig_lang and old_orig_lang != orig_lang:
                patch_payload["original_language"] = orig_lang

            new_countries = sorted({str(c).upper().strip() for c in (details.get("countries") or []) if c})
            old_countries = sorted({str(c).upper().strip() for c in (r.get("production_countries") or []) if c})
            if new_countries and old_countries != new_countries:
                patch_payload["production_countries"] = new_countries

            title_updated = False
            old_has_hr_chars = bool(re.search(r"[čćžšđČĆŽŠĐ]", old_title))
            new_is_english_fallback = hr_title.lower() == (details.get("en_title") or "").strip().lower()
            should_update_title = (
                hr_title
                and hr_title != old_title
                and orig_lang != "en"
                and (not old_title or bool(re.search(r"[^\u0000-\u024F\u1E00-\u1EFF\s\d\W]", old_title)))
                and not (old_has_hr_chars and new_is_english_fallback)
            )
            if should_update_title:
                patch_payload["title"] = hr_title
                title_updated = True

            desc_updated = False
            if hr_overview and (not old_desc or is_text_untranslated_to_croatian(old_desc)) and not is_text_untranslated_to_croatian(hr_overview):
                patch_payload["description_hr"] = hr_overview
                desc_updated = True

            if patch_payload:
                supabase_patch_row("catalog_items", r["id"], patch_payload)
                with mem_lock:
                    if "popularity_score" in patch_payload:
                        stats["reranked"] += 1
                    if "rating" in patch_payload:
                        stats["ratings_fixed"] += 1
                    if title_updated or desc_updated:
                        stats["translated_hr"] += 1

            valid_scored.append((q_score, h, sz, r["id"], arch_id))

        # Pravilo: zadrži isključivo top 3 najbolje verzije po filmu
        if len(valid_scored) > MAX_COPIES_PER_MOVIE:
            valid_scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
            for _, _, _, extra_row_id, extra_aid in valid_scored[MAX_COPIES_PER_MOVIE:]:
                supabase_patch_row("catalog_items", extra_row_id, {"is_valid": False})
                with mem_lock:
                    stats["excess_trimmed"] += 1
            valid_scored = valid_scored[:MAX_COPIES_PER_MOVIE]

        if not valid_scored or len(valid_scored) == 1:
            with mem_lock:
                snap_ids = set(existing_archive_ids)
            new_ident, best_vid, arch_rt = search_clean_replacement_on_archive(details, rel_year, snap_ids)
            if new_ident and best_vid:
                with mem_lock:
                    if new_ident in existing_archive_ids:
                        return True
                    existing_archive_ids.add(new_ident)

                t_cnt, _ = inspect_stream_audio_tracks(best_vid["stream_url"])
                q_new = compute_true_quality_score(
                    best_vid["filename"],
                    size_mb=best_vid["size_mb"],
                    duration_mins=arch_rt,
                    width=best_vid.get("width", 0),
                    height=best_vid.get("height", 0),
                    is_derivative=best_vid.get("is_derivative", False),
                    is_multi_audio=(t_cnt >= 2),
                )
                pop_new = compute_hollywood_popularity_score(details_for_rank, rel_year, q_new)
                supabase_upsert(
                    "catalog_items",
                    [{
                        "archive_id": new_ident,
                        "tmdb_id": mid,
                        "title": hr_title,
                        "media_type": "movie",
                        "genres": clean_genres,
                        "release_year": rel_year,
                        "rating": sanitized_rating,
                        "popularity_score": pop_new,
                        "description_hr": hr_overview,
                        "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
                        "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
                        "stream_url": best_vid["stream_url"],
                        "is_featured": is_mainstream and vote_cnt >= 1000 and vote_avg >= 7.8 and 16 not in details["genre_ids"],
                        "is_valid": True,
                        "tmdb_runtime": int(details.get("runtime") or 0),
                        "archive_runtime": arch_rt,
                        "original_language": orig_lang,
                        "production_countries": sorted({str(c).upper().strip() for c in (details.get("countries") or []) if c}),
                    }],
                    "archive_id",
                )
                with mem_lock:
                    stats["upgraded_replaced"] += 1
                print(
                    f"  + [NADOGRADNJA {best_vid.get('height') or 'HD'}p | Q:{q_new}] {hr_title} ({rel_year}) [{new_ident}]",
                    flush=True,
                )

        return True

    def _hard_deadline_watchdog():
        while True:
            time.sleep(2.0)
            if time.monotonic() > deadline_ts + 25:
                try:
                    save_audit_checkpoint(audited_ids)
                    flush_audit_log(force=True)
                    print("  ⏱ [WATCHDOG] Tvrd prekid nakon isteka vremenskog limita — checkpoint spremljen.", flush=True)
                    sys.stdout.flush()
                    sys.stderr.flush()
                except Exception:
                    pass
                os._exit(0)

    threading.Thread(target=_hard_deadline_watchdog, daemon=True).start()

    pool = ThreadPoolExecutor(max_workers=24)
    consecutive_zero_progress_chunks = 0
    try:
        for start_i in range(0, len(batch_mids), 50):
            if time.monotonic() > deadline_ts:
                break
            chunk = batch_mids[start_i:start_i + 50]
            fut_map = {pool.submit(audit_single_movie, m): m for m in chunk}
            completed_in_chunk = 0
            try:
                for fut in as_completed(fut_map, timeout=min(90, max(5.0, deadline_ts - time.monotonic()))):
                    if time.monotonic() > deadline_ts:
                        break
                    m_done = fut_map[fut]
                    try:
                        if fut.result(timeout=1):
                            audited_ids.add(m_done)
                            completed_in_chunk += 1
                    except Exception:
                        pass
            except Exception:
                for f in fut_map:
                    if not f.done():
                        f.cancel()

            if completed_in_chunk == 0:
                consecutive_zero_progress_chunks += 1
                if consecutive_zero_progress_chunks >= 3:
                    print(
                        f"  ⚡ 3 uzastopna paketa bez odziva mreže ({min(start_i + 50, len(batch_mids))}/{len(batch_mids)}) — "
                        f"spremam checkpoint i zaključujem run.",
                        flush=True,
                    )
                    break
            else:
                consecutive_zero_progress_chunks = 0

            if (start_i // 50 + 1) % 5 == 0:
                save_audit_checkpoint(audited_ids)
                flush_audit_log(force=True)
                print(
                    f"  ... Revidirano ukupno {len(audited_ids)}/{len(by_tmdb)} | "
                    f"Blokirano: {stats['non_mainstream_blocked']}, višak (>3) uklonjeno: {stats['excess_trimmed']}, "
                    f"prerangirano: {stats['reranked']} | Throttle pauza: {_RATE_CTRL.throttle_events}...",
                    flush=True,
                )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    save_audit_checkpoint(audited_ids)
    flush_audit_log(force=True)
    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [CATALOG AUDIT & UPGRADE v5.9] Završeno za {elapsed:.1f} min! "
        f"Revidirano ukupno: {len(audited_ids)}/{len(by_tmdb)} | "
        f"Blokirano ne-mainstream: {stats['non_mainstream_blocked']} | "
        f"Višak verzija (>3) uklonjeno: {stats['excess_trimmed']} | "
        f"Korigirano ocjena: {stats['ratings_fixed']} | Prevedeno na HR: {stats['translated_hr']} | "
        f"Prerangirano: {stats['reranked']} | Multi-Audio: {stats['multi_audio_found']} | "
        f"Neispravnih/sinkronizacija (HEAD+TAIL): {stats['dub_removed']} | Nadograđeno: {stats['upgraded_replaced']}. ===",
        flush=True,
    )


if __name__ == "__main__":
    audit_and_upgrade_catalog()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
