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
    except Exception:
        pass
    os._exit(128 + signum)


for _sig_name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT"):
    if hasattr(signal, _sig_name):
        signal.signal(getattr(signal, _sig_name), _immediate_cancel_exit)

socket.setdefaulttimeout(20)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sync_common as sc
from sync_common import (
    EX_YU_ISO_639_2,
    EX_YU_LANGUAGES,
    ISO_639_1_TO_2,
    MAINSTREAM_PRODUCTION_LANGS,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_API_KEY,
    TMDB_BASE,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    clean_filename_to_title,
    compute_hollywood_popularity_score,
    compute_true_quality_score,
    determine_primary_genres,
    extract_year_from_text,
    fetch_existing_catalog_state,
    get_archive_item_details,
    get_tmdb_movie_details,
    has_foreign_explicit_dub_keyword,
    has_multiple_tmdb_versions,
    is_allowed_mainstream_production,
    is_future_release,
    normalize_for_exact_title_compare,
    pick_best_video_file,
    sanitize_tmdb_rating,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)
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
CHECKPOINT_ARCHIVE_ID = "checkpoint:unexplored_niches_v1"
MAX_RUN_SECONDS = 45 * 60
MIN_FILE_MB = 250
MAX_FILE_MB = 8500
MAX_COPIES_PER_TMDB = 3

IMDB_ID_RE = re.compile(r"\b(tt\d{7,8})\b", re.IGNORECASE)
_HTTP_SESSION = requests.Session()
_HTTP_SESSION.headers.update({"User-Agent": "MediaStudioUnexploredNiches/1.0 (+https://archive.org)"})


def _parse_cli_int(flag, default_val):
    for i, arg in enumerate(sys.argv[1:], start=1):
        if arg == flag and i + 1 < len(sys.argv) and sys.argv[i + 1].isdigit():
            return int(sys.argv[i + 1])
        if arg.startswith(f"{flag}=") and arg.split("=", 1)[1].isdigit():
            return int(arg.split("=", 1)[1])
    return default_val


def load_checkpoint():
    try:
        r = _HTTP_SESSION.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            params={"select": "description_hr", "archive_id": f"eq.{CHECKPOINT_ARCHIVE_ID}", "limit": 1},
            headers={
                "apikey": SUPABASE_SERVICE_KEY,
                **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
            },
            timeout=(5, 20),
        )
        if r.status_code == 200:
            rows = r.json() or []
            if rows and rows[0].get("description_hr"):
                return json.loads(rows[0]["description_hr"])
    except Exception:
        pass
    return {"slice_pages": {}}


def save_checkpoint(state):
    try:
        supabase_upsert(
            "catalog_items",
            [{
                "archive_id": CHECKPOINT_ARCHIVE_ID,
                "tmdb_id": 0,
                "title": "Unexplored Niches Miner Checkpoint v1",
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


def lookup_tmdb_by_imdb(imdb_id):
    if not imdb_id or not imdb_id.lower().startswith("tt"):
        return None
    try:
        r = _HTTP_SESSION.get(
            f"{TMDB_BASE}/find/{imdb_id.lower()}",
            params={"api_key": TMDB_API_KEY, "external_source": "imdb_id", "language": "en-US"},
            timeout=(4, 8),
        )
        if r.status_code == 200:
            hits = (r.json() or {}).get("movie_results") or []
            if hits:
                return hits[0]
    except Exception:
        pass
    return None


def search_tmdb_by_title(title_candidates, rel_year):
    cand_norms = {normalize_for_exact_title_compare(c) for c in title_candidates if c}
    cand_norms.discard("")
    for q in title_candidates[:2]:
        if len(q) < 2:
            continue
        params = {"api_key": TMDB_API_KEY, "query": q, "language": "en-US"}
        if rel_year > 0:
            params["year"] = rel_year
        try:
            r = _HTTP_SESSION.get(f"{TMDB_BASE}/search/movie", params=params, timeout=(4, 8))
            results = (r.json() or {}).get("results") or [] if r.status_code == 200 else []
            for hit in results[:6]:
                if hit.get("adult") or is_future_release(hit.get("release_date") or ""):
                    continue
                hy = extract_year_from_text(hit.get("release_date") or "")
                if rel_year > 0 and hy > 0 and abs(hy - rel_year) > 1:
                    continue
                n1 = normalize_for_exact_title_compare(hit.get("original_title") or "")
                n2 = normalize_for_exact_title_compare(hit.get("title") or "")
                if cand_norms and (n1 in cand_norms or n2 in cand_norms):
                    return hit
        except Exception:
            pass
    return None


def is_allowed_niche_movie(details):
    if is_allowed_mainstream_production(details):
        return True
    orig_lang = (details.get("original_language") or "").lower()
    countries = {str(c).upper().strip() for c in (details.get("countries") or []) if c}
    vote_cnt = int(details.get("vote_count") or 0)
    vote_avg = float(details.get("vote_average") or 0.0)
    if (countries & {"US", "GB", "UK", "CA", "AU", "NZ"}) and vote_cnt >= 100 and vote_avg >= 6.5:
        return True
    if (orig_lang == "ja" or "JP" in countries) and ((vote_cnt >= 250 and vote_avg >= 6.4) or vote_cnt >= 1000):
        return True
    return False


def build_niche_queries():
    """
    4 ciljane neistražene niše s podjelom po veličini datoteke (bez udaranja u plafon od 10.000 rezultata).
    """
    return [
        # 1. Stariji formati (AVI/MPEG/DivX/QuickTime/FLV) uploadani 2017.-2026., ali ISKLJUČIVO filmovi od 1970. nadalje
        (
            "legacy_formats_modern_2017_2026",
            'mediatype:movies AND format:("AVI" OR "MPEG" OR "DivX" OR "QuickTime" OR "Flash Video") '
            'AND item_size:[250000000 TO 9000000000] AND year:[1970 TO 2026] '
            'AND publicdate:[2017-01-01T00:00:00Z TO 2026-12-31T23:59:59Z]',
            "downloads desc",
        ),
        # 2. Stariji formati (AVI/MPEG/DivX/QuickTime/FLV) koji na Archive.org često imaju .ia.mp4 derivat
        (
            "legacy_formats_with_derivative",
            'mediatype:movies AND format:("AVI" OR "MPEG" OR "DivX" OR "QuickTime" OR "Flash Video") '
            'AND item_size:[250000000 TO 6000000000] AND publicdate:[2006-01-01T00:00:00Z TO 2016-12-31T23:59:59Z]',
            "downloads desc",
        ),
        # 3. Lakši moderni ripovi (250 MB - 450 MB) za kraće filmove i rezervne kopije pod ⚙ Verzije
        (
            "lightweight_250_450mb",
            'mediatype:movies AND format:("MPEG4" OR "h.264" OR "Matroska") '
            'AND item_size:[250000000 TO 450000000] AND -subject:trailer AND -subject:short',
            "downloads desc",
        ),
        # 4. Specijalizirane kolekcije (film_noir, scifi_horror, prelinger, silent_films)
        (
            "specialty_collections_250_1500mb",
            'mediatype:movies AND (collection:film_noir OR collection:scifi_horror OR collection:prelinger OR collection:silent_films) '
            'AND item_size:[250000000 TO 1500000000]',
            "downloads desc",
        ),
    ]


def verify_container_head_tail(s_url, arch_id, title, details, orig_lang, rel_year, tmdb_rt, arch_rt):
    """Puna HEAD+TAIL provjera kontejnera (identični sigurnosni standard kao u audit_and_upgrade_catalog.py)."""
    c_info = _read_head_and_tail_full(s_url, archive_id=arch_id)
    if c_info.get("confirmed_dead"):
        return False, "mrtav stream", c_info

    f_sz = int(c_info.get("file_size") or 0)
    if c_info.get("audio_count", 0) > 0 and c_info.get("video_count", 0) == 0 and (0 < f_sz < 220_000_000):
        return False, "audio-only datoteka", c_info

    if 1890 <= rel_year <= 1929:
        return True, "ok_silent_era", c_info

    fn_decoded = unquote(s_url.split("/")[-1]) if "/" in s_url else arch_id
    file_and_id_blob = f"{arch_id} {fn_decoded}"
    is_dual_or_subbed = bool(DUAL_OR_SUBBED_RELEASE_RE.search(file_and_id_blob))
    is_special_cut = bool(SPECIAL_EDITION_PROTECT_RE.search(f"{title} {file_and_id_blob}"))

    expected_titles = get_all_tmdb_known_titles(int(details.get("tmdb_id") or 0), details=details, local_title=title)
    c_imdb = str(c_info.get("imdb_id") or "").strip().lower()
    exp_imdb = get_tmdb_imdb_id_on_demand(int(details.get("tmdb_id") or 0), details=details)
    if c_imdb.startswith("tt") and exp_imdb.startswith("tt") and c_imdb != exp_imdb:
        return False, f"IMDb u kontejneru {c_imdb} != {exp_imdb}", c_info

    container_rt = int(c_info.get("container_runtime_min") or 0)
    eff_rt = container_rt if container_rt > 0 else arch_rt
    is_doc = 99 in (details.get("genre_ids") or [])
    if not is_doc and tmdb_rt >= 70 and eff_rt > 0:
        if is_special_cut:
            min_ok, max_ok = int(tmdb_rt * 0.55), min(460, int(tmdb_rt * 2.45))
        else:
            min_ok, max_ok = int(tmdb_rt * 0.68), max(int(tmdb_rt * 1.45), min(255, int(tmdb_rt * 1.75)))
        if eff_rt < min_ok or eff_rt > max_ok:
            return False, f"nesklad trajanja ({eff_rt}m vs TMDB {tmdb_rt}m)", c_info

    if orig_lang and orig_lang not in EX_YU_LANGUAGES:
        allowed_iso = {"eng", "und", "zxx"} | EX_YU_ISO_639_2 | ISO_639_1_TO_2.get(orig_lang, set())
        track_cnt = int(c_info.get("audio_count") or 0)
        track_langs = c_info.get("langs") or set()
        track_names = c_info.get("track_names") or []
        if track_names:
            allowed_tnames = [tn for tn in track_names if _track_name_matches_allowed_lang(tn, orig_lang)]
            foreign_tnames = [tn for tn in track_names if _track_name_looks_foreign(tn, orig_lang)]
            if foreign_tnames and not allowed_tnames and len(foreign_tnames) >= max(1, track_cnt):
                return False, f"strana audio traka ({track_names[:2]})", c_info
        if track_cnt >= 1 and track_langs and not (track_langs & {"und", "zxx"}) and not (track_langs & allowed_iso):
            return False, f"strani jezik zvuka {sorted(track_langs)}", c_info
        if not is_dual_or_subbed and not (c_imdb.startswith("tt") and c_imdb == exp_imdb):
            has_eng_tag = bool(re.search(r"(?i)(?:^|[\W_])(eng|english|orig|original)(?:$|[\W_])", file_and_id_blob))
            if not has_eng_tag and has_foreign_explicit_dub_keyword(file_and_id_blob, orig_lang):
                return False, f"strana sinkronizacija u nazivu ({orig_lang})", c_info

    return True, "ok", c_info


def run_unexplored_niches_miner():
    duration_min = _parse_cli_int("--minutes", 45)
    start_ts = time.monotonic()
    deadline_ts = start_ts + duration_min * 60
    print(f"=== [UNEXPLORED NICHES MINER v1.2] Start (limit: {duration_min} min) ===", flush=True)

    existing_archive_ids, _, _, all_movie_rows = fetch_existing_catalog_state("movie")
    tmdb_copy_counts = {}
    for row in all_movie_rows:
        if row.get("is_valid", True):
            mid = int(row.get("tmdb_id") or 0)
            if mid > 0:
                tmdb_copy_counts[mid] = tmdb_copy_counts.get(mid, 0) + 1

    checkpoint = load_checkpoint()
    slice_pages = dict(checkpoint.get("slice_pages") or {})
    added_count = [0]

    def process_candidate(doc, slice_name):
        if time.monotonic() > deadline_ts:
            return
        ident = (doc.get("identifier") or "").strip()
        if not ident or ident in existing_archive_ids or ident.lower().startswith(("youtube-", "yt-")):
            return

        # 1. Dohvat video datoteka (uključuje .ia.mp4 derivate za starije AVI/MPEG iteme)
        videos, arch_md = get_archive_item_details(ident, min_size_mb=MIN_FILE_MB, allow_mkv=True)
        valid_vids = [
            v for v in (videos or [])
            if MIN_FILE_MB <= float(v.get("size_mb") or 0) <= MAX_FILE_MB
            and str(v.get("filename") or "").lower().endswith((".mp4", ".m4v", ".mkv"))
        ]
        if not valid_vids or len(valid_vids) > 6:
            return

        best = pick_best_video_file(valid_vids)
        if not best:
            return
        arch_rt = int(best.get("duration_mins") or 0)

        # 2. Pronalazak IMDb ID-a ili naslova
        meta_blob = f"{ident} {doc.get('title') or ''} {doc.get('description') or ''} {arch_md.get('external-identifier') or ''}"
        imdb_m = IMDB_ID_RE.search(meta_blob)
        imdb_id = imdb_m.group(1).lower() if imdb_m else ""

        raw_t = arch_md.get("title") or doc.get("title") or ident
        if isinstance(raw_t, list):
            raw_t = raw_t[0]
        clean_t, y_from_t = clean_filename_to_title(str(raw_t), fallback_to_stem=False)
        rel_year = y_from_t or extract_year_from_text(str(arch_md.get("year") or doc.get("year") or ""))
        title_cands = [c for c in [clean_t, clean_filename_to_title(best.get("filename") or "", fallback_to_stem=False)[0]] if c]

        tmdb_hit = lookup_tmdb_by_imdb(imdb_id) if imdb_id else None
        if not tmdb_hit and title_cands:
            tmdb_hit = search_tmdb_by_title(title_cands, rel_year)
        if not tmdb_hit:
            return

        mid = int(tmdb_hit.get("id") or 0)
        if mid <= 0:
            return
        with mem_lock:
            if tmdb_copy_counts.get(mid, 0) >= MAX_COPIES_PER_TMDB:
                return

        details = get_tmdb_movie_details(mid)
        if not details or details.get("adult") or not details.get("poster_path"):
            return
        if not is_allowed_niche_movie(details):
            return

        orig_lang = str(details.get("original_language") or "").lower()
        tmdb_rt = int(details.get("runtime") or 0)
        eff_year = extract_year_from_text(details.get("release_date") or "") or rel_year
        if slice_name == "legacy_formats_modern_2017_2026" and eff_year < 1970:
            return
        hr_title = (details.get("hr_title") or details.get("orig_title") or "").strip()
        expected_titles = list({details.get("orig_title", ""), hr_title, details.get("en_title", "")})

        # 3. Stroga provjera podudaranja naslova, godine i trajanja
        ok_match, _ = validate_movie_match(
            ident, arch_md, arch_rt, details, expected_titles, eff_year,
            require_credits=has_multiple_tmdb_versions(details.get("orig_title") or hr_title),
            chosen_filename=best["filename"],
            chosen_size_mb=best["size_mb"],
        )
        if not ok_match:
            return

        # 4. Puna HEAD + TAIL inspekcija kontejnera
        ok_c, reason_c, c_info = verify_container_head_tail(
            best["stream_url"], ident, hr_title, details, orig_lang, eff_year, tmdb_rt, arch_rt
        )
        if not ok_c:
            return

        # 5. Provjera da je stream stvarno reproducibilan
        if not verify_stream_url_playable(best["stream_url"]):
            return

        q_score = compute_true_quality_score(
            best["filename"],
            size_mb=best["size_mb"],
            duration_mins=int(c_info.get("container_runtime_min") or arch_rt),
            width=best.get("width", 0),
            height=best.get("height", 0),
            is_derivative=best.get("is_derivative", False),
            is_multi_audio=(int(c_info.get("audio_count") or 0) >= 2),
        )
        pop_score = compute_hollywood_popularity_score(details, eff_year, q_score)
        clean_genres = determine_primary_genres(
            details["genre_ids"], details["companies"], details["orig_title"], hr_title,
            details.get("overview_hr") or "", None, orig_lang=orig_lang,
            countries=details.get("countries"), rel_year=eff_year,
            vote_average=float(details.get("vote_average") or 0.0),
            has_backdrop=bool(details.get("backdrop_path")), tmdb_id=mid,
        )[:3]

        with mem_lock:
            if ident in existing_archive_ids or tmdb_copy_counts.get(mid, 0) >= MAX_COPIES_PER_TMDB:
                return
            existing_archive_ids.add(ident)
            tmdb_copy_counts[mid] = tmdb_copy_counts.get(mid, 0) + 1

        supabase_upsert(
            "catalog_items",
            [{
                "archive_id": ident,
                "tmdb_id": mid,
                "title": hr_title[:180],
                "media_type": "movie",
                "genres": clean_genres,
                "release_year": eff_year,
                "rating": sanitize_tmdb_rating(details),
                "popularity_score": round(pop_score, 2),
                "description_hr": (details.get("overview_hr") or "").strip(),
                "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
                "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details.get("backdrop_path") else "",
                "stream_url": best["stream_url"],
                "is_featured": False,
                "is_valid": True,
                "tmdb_runtime": tmdb_rt,
                "archive_runtime": int(c_info.get("container_runtime_min") or arch_rt),
                "original_language": orig_lang,
                "production_countries": sorted({str(c).upper().strip() for c in (details.get("countries") or []) if c}),
            }],
            "archive_id",
        )
        with mem_lock:
            added_count[0] += 1
        print(
            f"  + [{slice_name} | {int(best['size_mb'])}MB | Q:{q_score}] {hr_title} ({eff_year}) [{ident}]",
            flush=True,
        )

    for slice_name, q, sort_mode in build_niche_queries():
        if time.monotonic() > deadline_ts:
            break
        start_pg = int(slice_pages.get(slice_name) or 1)
        docs_batch = []
        next_pg = start_pg
        for pg in range(start_pg, start_pg + 10):
            try:
                r = _HTTP_SESSION.get(
                    "https://archive.org/advancedsearch.php",
                    params={
                        "q": q,
                        "fl[]": ["identifier", "title", "year", "downloads", "description"],
                        "sort[]": sort_mode,
                        "rows": 100,
                        "page": pg,
                        "output": "json",
                    },
                    timeout=(5, 10),
                )
                docs = ((r.json() or {}).get("response") or {}).get("docs") or [] if r.status_code == 200 else []
                if not docs:
                    next_pg = 1
                    break
                docs_batch.extend(docs)
                next_pg = pg + 1
            except Exception:
                break
        slice_pages[slice_name] = next_pg
        print(f"· Sloj '{slice_name}' (str. {start_pg}->{max(start_pg, next_pg - 1)}): {len(docs_batch)} kandidata", flush=True)
        with ThreadPoolExecutor(max_workers=10) as pool:
            futs = [pool.submit(process_candidate, d, slice_name) for d in docs_batch]
            for fut in as_completed(futs):
                try:
                    fut.result(timeout=1)
                except Exception:
                    pass
        save_checkpoint({"slice_pages": slice_pages})

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(f"=== [UNEXPLORED NICHES MINER v1.2] Završeno za {elapsed:.1f} min | Dodano: {added_count[0]} filmova. ===", flush=True)


if __name__ == "__main__":
    run_unexplored_niches_miner()
    sys.stdout.flush()
    os._exit(0)
