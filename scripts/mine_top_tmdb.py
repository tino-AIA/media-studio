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

from sync_common import (
    is_archive_outage_active,
    verify_archive_org_available,
    PRO_WRESTLING_AND_PPV_RE,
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
    has_sequel_number_mismatch,
    is_allowed_mainstream_production,
    is_foreign_dub_without_english,
    is_future_release,
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    pick_best_video_file,
    safe_get,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)

mem_lock = threading.RLock()

CHECKPOINT_ARCHIVE_ID = "checkpoint:tmdb_first_miner"
MAX_MINE_DURATION_SECONDS = 40 * 60
TARGET_CANDIDATES_PER_RUN = 1600
MIN_HD_FILE_SIZE_MB = 280
DEFAULT_MAX_FILE_SIZE_MB = 15000
EPIC_MAX_FILE_SIZE_MB = 38000
MIN_ITEM_SIZE_BYTES = 290_000_000

PART2_ONLY_RE = re.compile(r"(?i)(?:^|[\s._(\[-])(?:part|pt|disc|disk|cd|side)[\s._-]*([2-9])\b")
PART1_MARKER_RE = re.compile(r"(?i)(?:^|[\s._(\[-])(?:part|pt|disc|disk|cd|side)[\s._-]*1\b")
EPISODE_MARKER_RE = re.compile(
    r"(?i)(?:\b\d{1,2}x(?!264\b|265\b|480\b|540\b|576\b|720\b|1080\b)\d{2,3}\b|\bs\d{1,2}e\d{1,3}\b|\bseason\s*\d+\b|\bepisode\s*\d+\b)"
)
JUNK_NOISE_RE = re.compile(
    r"(?i)(?:\b(?:trailer|sample|teaser|cam|hdcam|camrip|ts|hdts|tc|telesync|telecine|featurette|parody|rifftrax|"
    r"commentary|walkthrough|longplay|gameplay|playthrough|speedrun|podcast|vlog|karaoke|review|reaction|recap|"
    r"appendices|book[\s._-]*edit|fan[\s._-]*edit)\b|"
    r"making[\s._-]+of|making[\s._-]+off|behind[\s._-]+the[\s._-]+scenes)"
)
EXPLICIT_DUB_RE = re.compile(
    r"(?i)(?:^|[\s._(\[-])(?:lat|latino|castellano|doblado|espanol|español|audio[\s._-]*esp|"
    r"dublado|vff|vfq|truefrench|italian[\s._-]*dub|german[\s._-]*dub|russian[\s._-]*dub|"
    r"hindi[\s._-]*dub|lektor|dubbed)(?:$|[\s._)\]-])"
)
FOREIGN_TAG_RE = re.compile(
    r"(?i)(?:^|[\s._(\[-])(?:esp|spa|spanish|french|fra|fre|italian|ita|german|ger|deu|deutsch|"
    r"russian|rus|portuguese|por|pt[\s._-]*br|hindi|hin|tamil|telugu|turkish|tur|arabic|ara|"
    r"polish|pol|pl|dutch|nld|swedish|swe|korean|kor|japanese|jap|jpn|chinese|chi|mandarin|cantonese|valencian|catalan)(?:$|[\s._)\]-])"
)
ENGLISH_OR_DUAL_RE = re.compile(
    r"(?i)(?:^|[\s._(\[-])(?:eng|english|dual|dual[\s._-]*audio|multi|multi[\s._-]*audio|vostfr|ensub|ensubbed|subbed|subs|subtitles)(?:$|[\s._)\]-])"
)
SITE_PREFIX_RE = re.compile(r"(?i)^(?:sanet\.st|www\.[a-z0-9\-]+\.[a-z]{2,4})[\s._-]+")


def load_tmdb_miner_state():
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return {"year_cursor": 2026, "page_cursor": 1, "mode": "vote_count"}
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            headers={
                "apikey": SUPABASE_SERVICE_KEY,
                **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
            },
            params={
                "select": "description_hr",
                "archive_id": f"eq.{CHECKPOINT_ARCHIVE_ID}",
                "limit": 1,
            },
            timeout=(5, 15),
        )
        rows = r.json() if r.status_code == 200 else []
        if rows and rows[0].get("description_hr"):
            data = json.loads(rows[0]["description_hr"])
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {"year_cursor": 2026, "page_cursor": 1, "mode": "vote_count"}


def save_tmdb_miner_state(state):
    supabase_upsert(
        "catalog_items",
        [{
            "archive_id": CHECKPOINT_ARCHIVE_ID,
            "tmdb_id": 0,
            "title": "TMDB-First Miner Checkpoint",
            "media_type": "movie",
            "genres": [],
            "release_year": 0,
            "rating": 0.0,
            "popularity_score": -9999.0,
            "description_hr": json.dumps(state),
            "poster_url": "",
            "backdrop_url": "",
            "stream_url": "",
            "is_featured": False,
            "is_valid": False,
        }],
        "archive_id",
    )


def has_non_original_dub(arch_md, ident, filename, raw_title, orig_lang):
    if is_foreign_dub_without_english(arch_md, ident, filename, orig_lang):
        return True
    fn_clean = unquote(str(filename or ""))
    combined = f"{ident} {fn_clean} {raw_title}"
    lang_norm = (orig_lang or "").lower()

    if EXPLICIT_DUB_RE.search(combined) and not re.search(r"(?i)\b(?:dual|multi)\b", combined):
        return True
    if lang_norm == "en":
        if FOREIGN_TAG_RE.search(combined) and not ENGLISH_OR_DUAL_RE.search(combined):
            return True
    elif lang_norm:
        if lang_norm != "pl" and re.search(r"(?i)(?:^|[\s._(\[-])(?:pl|pol|polish)(?:$|[\s._)\]-])", combined):
            if not ENGLISH_OR_DUAL_RE.search(combined):
                return True
        if lang_norm != "es" and re.search(r"(?i)(?:^|[\s._(\[-])(?:esp|spa|spanish|lat)(?:$|[\s._)\]-])", combined):
            if not ENGLISH_OR_DUAL_RE.search(combined):
                return True
    return False


def collect_missing_tmdb_targets(seen_tmdb_ids, state, deadline_ts):
    """Prikuplja najpopularnije igrane filmove kombinirajući više desetljeća (2024–1950) u svakom ciklusu."""
    targets = []
    seen_local = set()
    page_cursor = int(state.get("page_cursor") or 1)
    mode = state.get("mode") or "vote_count"
    sort_by = "vote_count.desc" if mode == "vote_count" else "popularity.desc"

    # Umjesto da zapne samo u 2026., svaki prolaz miješa blokove po 5 godina od 2024. do 1950.
    decade_windows = [
        ("2020-01-01", "2024-12-31"),
        ("2015-01-01", "2019-12-31"),
        ("2010-01-01", "2014-12-31"),
        ("2005-01-01", "2009-12-31"),
        ("2000-01-01", "2004-12-31"),
        ("1995-01-01", "1999-12-31"),
        ("1990-01-01", "1994-12-31"),
        ("1980-01-01", "1989-12-31"),
        ("1970-01-01", "1979-12-31"),
        ("1950-01-01", "1969-12-31"),
    ]

    while len(targets) < TARGET_CANDIDATES_PER_RUN and time.monotonic() < deadline_ts:
        any_results = False
        for d_gte, d_lte in decade_windows:
            if len(targets) >= TARGET_CANDIDATES_PER_RUN or time.monotonic() >= deadline_ts:
                break
            data = safe_get(
                f"{TMDB_BASE}/discover/movie",
                {
                    "api_key": TMDB_API_KEY,
                    "language": "en-US",
                    "sort_by": sort_by,
                    "include_adult": "false",
                    "include_video": "false",
                    "primary_release_date.gte": d_gte,
                    "primary_release_date.lte": d_lte,
                    "without_genres": "16,99,10402",
                    "vote_count.gte": 120,
                    "page": page_cursor,
                },
            )
            results = (data or {}).get("results") or []
            if results:
                any_results = True
            for item in results:
                mid = int(item.get("id") or 0)
                if mid <= 0 or mid in seen_tmdb_ids or mid in seen_local:
                    continue
                if is_future_release(item.get("release_date") or ""):
                    continue
                seen_local.add(mid)
                targets.append(mid)
                if len(targets) >= TARGET_CANDIDATES_PER_RUN:
                    break

        page_cursor += 1
        if not any_results or page_cursor > 25:
            page_cursor = 1
            mode = "popularity" if mode == "vote_count" else "vote_count"
            sort_by = "vote_count.desc" if mode == "vote_count" else "popularity.desc"

    return targets, {
        "year_cursor": 2024,
        "page_cursor": page_cursor,
        "mode": mode,
    }


def search_archive_single_combined_query(details):
    """1 brzi kombinirani upit (movies + data) bez krutog format: filtra kako bi uhvatio i h.264/data uploadove."""
    rel_year = extract_year_from_text(details.get("release_date") or "")
    orig_t = (details.get("orig_title") or "").strip()
    en_t = (details.get("en_title") or "").strip()

    or_clauses = []
    seen_terms = set()
    for t in (orig_t, en_t):
        cleaned = re.sub(r"[^\w\s:'\-&]", " ", t).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if len(cleaned) >= 2 and cleaned.lower() not in seen_terms:
            seen_terms.add(cleaned.lower())
            slug_part = re.sub(r"[^a-z0-9]+", "*", cleaned.lower()).strip("*")
            if rel_year > 0:
                or_clauses.append(f'(title:"{cleaned}" AND "{rel_year}")')
                if len(slug_part) >= 4:
                    or_clauses.append(f'(identifier:*{slug_part}*)')
            else:
                or_clauses.append(f'title:"{cleaned}"')
            if ":" in cleaned and rel_year > 0:
                sub_t = cleaned.split(":", 1)[1].strip()
                if len(sub_t) >= 6:
                    or_clauses.append(f'("{sub_t}" AND "{rel_year}")')

    if not or_clauses:
        return []

    q = (
        f'mediatype:(movies OR data OR texts OR software OR opensource OR web) AND ({" OR ".join(or_clauses)}) '
        f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO *] '
        f'AND -subject:trailer AND -subject:news AND -subject:"video games" AND -subject:television'
    )

    data = safe_get(
        "https://archive.org/advancedsearch.php",
        params={
            "q": q,
            "fl[]": ["identifier", "title", "year", "downloads", "subject"],
            "sort[]": "downloads desc",
            "rows": 12,
            "output": "json",
        },
    )
    return (data or {}).get("response", {}).get("docs", [])[:12]


def pick_matching_video_from_multi_item(videos, expected_titles, rel_year, max_size_mb):
    valid_sized = [v for v in videos if MIN_HD_FILE_SIZE_MB <= float(v.get("size_mb") or 0) <= max_size_mb]
    if not valid_sized:
        return None, False

    stems = {os.path.splitext(os.path.basename(v.get("filename") or ""))[0].lower() for v in valid_sized}
    if len(stems) > 3:
        expected_norms = [normalize_for_exact_title_compare(t) for t in expected_titles if t]
        matched_vids = []
        for v in valid_sized:
            fn_clean = SITE_PREFIX_RE.sub("", os.path.basename(v.get("filename") or "")).strip()
            parsed_t, parsed_y = clean_filename_to_title(fn_clean, fallback_to_stem=True)
            norm_fn = normalize_for_exact_title_compare(parsed_t)
            if not norm_fn:
                continue
            if any(en and (en == norm_fn or (len(en) >= 5 and en in norm_fn)) for en in expected_norms):
                if rel_year <= 0 or parsed_y <= 0 or abs(parsed_y - rel_year) <= 1:
                    matched_vids.append(v)
        if not matched_vids:
            return None, False
        mp4_m = [v for v in matched_vids if v["filename"].lower().endswith((".mp4", ".m4v"))]
        best = pick_best_video_file(mp4_m) if mp4_m else pick_best_video_file(matched_vids)
        return best, False

    part1_videos = [v for v in valid_sized if PART1_MARKER_RE.search(v.get("filename") or "")]
    if part1_videos:
        mp4_p1 = [v for v in part1_videos if v["filename"].lower().endswith((".mp4", ".m4v"))]
        best = pick_best_video_file(mp4_p1) if mp4_p1 else pick_best_video_file(part1_videos)
        return best, True

    non_part2 = [v for v in valid_sized if not PART2_ONLY_RE.search(v.get("filename") or "")]
    if not non_part2:
        return None, False
    mp4_np2 = [v for v in non_part2 if v["filename"].lower().endswith((".mp4", ".m4v"))]
    best = pick_best_video_file(mp4_np2) if mp4_np2 else pick_best_video_file(non_part2)
    return best, False


def mine_top_tmdb():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_MINE_DURATION_SECONDS
    print("=== [TMDB-FIRST MINER v3] Pametno ciljano rudarenje kroz sva desetljeća (1950–2024) ===", flush=True)
    if not verify_archive_org_available(max_rounds=3, pause_between_rounds=12.0):
        return

    existing_archive_ids, seen_tmdb_ids, seen_title_years, _ = fetch_existing_catalog_state("movie")
    state = load_tmdb_miner_state()

    targets, next_state = collect_missing_tmdb_targets(seen_tmdb_ids, state, start_ts + 180)
    print(
        f"  Aktivnih filmova u bazi: {len(seen_tmdb_ids)} | "
        f"Prikupljeno {len(targets)} novih TMDB kandidata (kurs: {state.get('year_cursor')}, str. {state.get('page_cursor')}, {state.get('mode')}).",
        flush=True,
    )

    added_count = [0]
    checked_count = [0]

    def process_tmdb_movie(mid):
        if time.monotonic() > deadline_ts:
            return

        details = get_tmdb_movie_details(mid)
        if not details or not details.get("poster_path"):
            return
        g_ids = set(details.get("genre_ids") or [])
        if 16 in g_ids or 99 in g_ids or 10402 in g_ids:
            return
        if is_future_release(details.get("release_date") or ""):
            return
        if PRO_WRESTLING_AND_PPV_RE.search(
            f"{details.get('orig_title') or ''} {details.get('hr_title') or ''} {details.get('overview_hr') or ''}"
        ):
            return
        if not is_allowed_mainstream_production(details):
            return

        tmdb_rt = int(details.get("runtime") or 0)
        if 0 < tmdb_rt < 60:
            return

        rel_year = extract_year_from_text(details.get("release_date") or "")
        max_size_for_movie = EPIC_MAX_FILE_SIZE_MB if tmdb_rt >= 145 else DEFAULT_MAX_FILE_SIZE_MB

        candidate_docs = search_archive_single_combined_query(details)
        with mem_lock:
            checked_count[0] += 1
            if checked_count[0] % 150 == 0:
                print(
                    f"  ... Obrađeno {checked_count[0]}/{len(targets)} TMDB filmova (pronađeno novih: {added_count[0]})...",
                    flush=True,
                )

        if not candidate_docs:
            return

        expected_titles = list({
            details.get("orig_title") or "",
            details.get("hr_title") or "",
            details.get("en_title") or "",
        } - {""})

        best_bundle = None

        for doc in candidate_docs:
            if time.monotonic() > deadline_ts:
                break
            ident = doc.get("identifier") or ""
            if not ident or ident.lower().startswith(("youtube-", "yt-")):
                continue

            multi_archive_id = f"{ident},tmdb-{mid}"
            if ident in existing_archive_ids and multi_archive_id in existing_archive_ids:
                continue

            raw_title = doc.get("title") or ident
            if isinstance(raw_title, list):
                raw_title = raw_title[0]
            clean_raw_title = SITE_PREFIX_RE.sub("", str(raw_title)).strip()

            blob = f"{ident} {clean_raw_title} {doc.get('subject') or ''}"
            if EPISODE_MARKER_RE.search(blob) or JUNK_NOISE_RE.search(blob) or EXPLICIT_DUB_RE.search(blob):
                continue

            videos, arch_md = get_archive_item_details(ident, min_size_mb=MIN_HD_FILE_SIZE_MB, allow_mkv=True)
            if not videos:
                continue

            ep_hits = sum(1 for v in videos if EPISODE_MARKER_RE.search(v.get("filename") or ""))
            if ep_hits >= 2:
                continue

            best, is_part1 = pick_matching_video_from_multi_item(videos, expected_titles, rel_year, max_size_for_movie)
            if not best or float(best.get("size_mb") or 0) > max_size_for_movie:
                continue
            if JUNK_NOISE_RE.search(best["filename"]):
                continue

            arch_rt = int(best.get("duration_mins") or 0)
            if tmdb_rt >= 65 and arch_rt > 0:
                min_ratio = 0.44 if is_part1 else 0.78
                max_ratio = 1.45
                if not (int(tmdb_rt * min_ratio) <= arch_rt <= int(tmdb_rt * max_ratio)):
                    continue

            clean_fn = SITE_PREFIX_RE.sub("", os.path.basename(best["filename"])).strip()
            if has_sequel_number_mismatch(expected_titles, ident, clean_fn, clean_raw_title):
                continue

            _, file_year = clean_filename_to_title(clean_fn, fallback_to_stem=True)
            if not file_year:
                file_year = extract_year_from_text(f"{ident} {clean_fn}")
            if rel_year > 0 and file_year > 0 and abs(file_year - rel_year) > 1:
                continue

            ok, _ = validate_movie_match(
                ident,
                arch_md,
                arch_rt,
                details,
                expected_titles,
                rel_year,
                require_credits=False,
                chosen_filename=clean_fn,
                chosen_size_mb=best["size_mb"],
            )
            if not ok:
                continue

            if has_non_original_dub(arch_md, ident, clean_fn, clean_raw_title, details.get("original_language", "")):
                continue

            if not verify_stream_url_playable(best["stream_url"]):
                continue

            q_score = best.get("quality_score") or compute_true_quality_score(
                best["filename"],
                best.get("size_mb", 0),
                arch_rt,
                best.get("width", 0),
                best.get("height", 0),
                best.get("is_derivative", False),
            )
            is_mp4 = 1 if best["filename"].lower().endswith((".mp4", ".m4v")) else 0
            rank_key = (is_mp4, q_score, float(best.get("size_mb") or 0))

            if best_bundle is None or rank_key > best_bundle[0]:
                best_bundle = (rank_key, ident, best, videos, q_score, arch_rt)
                if is_mp4 == 1 and q_score >= 75:
                    break

        if best_bundle is None:
            return

        _, ident, best, videos, q_score, arch_rt = best_bundle
        save_archive_id = ident if ident not in existing_archive_ids else f"{ident},tmdb-{mid}"
        norm_t = normalize_for_exact_title_compare(details["hr_title"])
        ty_key = (norm_t, rel_year)

        with mem_lock:
            if save_archive_id in existing_archive_ids or mid in seen_tmdb_ids:
                return
            existing_archive_ids.add(save_archive_id)
            seen_tmdb_ids.add(mid)
            if norm_t:
                seen_title_years.add(ty_key)

        genres = determine_primary_genres(
            details["genre_ids"],
            details["companies"],
            details["orig_title"],
            details["hr_title"],
            details["overview_hr"],
            None,
        )[:3]

        pop_score = compute_hollywood_popularity_score(details, rel_year, arch_rt) + (q_score * 10.0)
        is_mp4_only = best["filename"].lower().endswith((".mp4", ".m4v"))

        rows = [{
            "archive_id": save_archive_id,
            "tmdb_id": mid,
            "title": details["hr_title"],
            "media_type": "movie",
            "genres": genres,
            "release_year": rel_year,
            "rating": round(details["vote_average"], 1),
            "popularity_score": pop_score,
            "description_hr": details["overview_hr"],
            "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
            "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
            "stream_url": best["stream_url"],
            "is_featured": details["vote_average"] >= 7.8,
            "is_valid": True,
            "tmdb_runtime": tmdb_rt,
            "archive_runtime": arch_rt,
        }]

        if not is_mp4_only:
            mp4_alt = pick_best_mp4_alternative(videos, exclude_url=best["stream_url"])
            if mp4_alt and mp4_alt.get("stream_url") and f"{save_archive_id},mp4" not in existing_archive_ids:
                with mem_lock:
                    existing_archive_ids.add(f"{save_archive_id},mp4")
                rows.append({
                    "archive_id": f"{save_archive_id},mp4",
                    "tmdb_id": mid,
                    "title": details["hr_title"],
                    "media_type": "movie",
                    "genres": genres,
                    "release_year": rel_year,
                    "rating": round(details["vote_average"], 1),
                    "popularity_score": pop_score - 50.0,
                    "description_hr": details["overview_hr"],
                    "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
                    "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
                    "stream_url": mp4_alt["stream_url"],
                    "is_featured": False,
                    "is_valid": True,
                    "tmdb_runtime": tmdb_rt,
                    "archive_runtime": mp4_alt.get("duration_mins") or arch_rt,
                })

        supabase_upsert("catalog_items", rows, "archive_id")
        with mem_lock:
            added_count[0] += 1
        res_lbl = f"{best['height']}p" if best.get("height") else "SD/HD"
        print(
            f"  + [{int(best['size_mb'])}MB | {res_lbl} | Q:{q_score}] "
            f"{details['hr_title']} ({rel_year}) [{os.path.basename(best['filename'])}]",
            flush=True,
        )

    with ThreadPoolExecutor(max_workers=20) as pool:
        futures = [pool.submit(process_tmdb_movie, mid) for mid in targets]
        for fut in as_completed(futures):
            try:
                fut.result()
            except Exception:
                pass

    save_tmdb_miner_state(next_state)
    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [TMDB-FIRST MINER v2] Završeno za {elapsed:.1f} min! Dodano {added_count[0]} novih filmova "
        f"(sljedeći kurs: {next_state.get('year_cursor')}, str. {next_state.get('page_cursor')}). ===",
        flush=True,
    )


if __name__ == "__main__":
    mine_top_tmdb()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
