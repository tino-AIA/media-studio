import json
import os
import re
import signal
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import unquote

import requests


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

from sync_common import (
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_API_KEY,
    TMDB_BASE,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    clean_filename_to_title,
    compute_aspect_tier,
    extract_year_from_text,
    get_archive_item_details,
    get_tmdb_movie_details,
    is_future_release,
    normalize_for_exact_title_compare,
    pick_best_video_file,
    session,
    supabase_upsert,
    translate_to_croatian,
    verify_stream_url_playable,
)
from audit_mismatched_streams import _read_head_and_tail_full
from mine_adult_hd_movies import (
    BLOCKED_MALE_GAY_RE,
    HARDCORE_XXX_RE,
    NOISE_RE,
    SOFT_EROTIC_MAINSTREAM_RE,
    SPECIFIC_ADULT_STUDIO_OR_SERIES_RE,
    TRUSTED_ADULT_COLLECTIONS,
    fetch_movie_ids_without_disabling,
    resolve_adult_genres,
)

mem_lock = threading.RLock()
CHECKPOINT_ARCHIVE_ID = "checkpoint:adult_unexplored_niches_v1"
MIN_FILE_MB = 250
MAX_FILE_MB = 8500
MIN_RUNTIME_MIN = 35
MAX_RUNTIME_MIN = 210

IMDB_ID_RE = re.compile(r"\b(tt\d{7,8})\b", re.IGNORECASE)
_HTTP_SESSION = requests.Session()
_HTTP_SESSION.headers.update({"User-Agent": "MediaStudioAdultNiches/1.0 (+https://archive.org)"})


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
                "title": "Adult Unexplored Niches Checkpoint v1",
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


def lookup_tmdb_adult_by_imdb(imdb_id):
    if not imdb_id or not imdb_id.lower().startswith("tt"):
        return None
    try:
        r = _HTTP_SESSION.get(
            f"{TMDB_BASE}/find/{imdb_id.lower()}",
            params={"api_key": TMDB_API_KEY, "external_source": "imdb_id", "language": "en-US"},
            timeout=(4, 8),
        )
        if r.status_code == 200:
            for h in (r.json() or {}).get("movie_results") or []:
                if h.get("adult") is True:
                    return h
    except Exception:
        pass
    return None


def search_tmdb_adult_by_title(title_candidates, rel_year):
    cand_norms = {normalize_for_exact_title_compare(c) for c in title_candidates if c}
    cand_norms.discard("")
    for q in title_candidates[:2]:
        if len(q) < 3:
            continue
        params = {"api_key": TMDB_API_KEY, "query": q, "language": "en-US", "include_adult": "true"}
        if rel_year > 0:
            params["year"] = rel_year
        try:
            r = _HTTP_SESSION.get(f"{TMDB_BASE}/search/movie", params=params, timeout=(4, 8))
            results = (r.json() or {}).get("results") or [] if r.status_code == 200 else []
            for hit in results[:8]:
                if hit.get("adult") is not True or is_future_release(hit.get("release_date") or ""):
                    continue
                hy = extract_year_from_text(hit.get("release_date") or "")
                if rel_year > 0 and hy > 0 and abs(hy - rel_year) > 2:
                    continue
                n1 = normalize_for_exact_title_compare(hit.get("original_title") or "")
                n2 = normalize_for_exact_title_compare(hit.get("title") or "")
                if cand_norms and (n1 in cand_norms or n2 in cand_norms):
                    return hit
        except Exception:
            pass
    return None


ADULT_QUERY_TERMS = (
    '(collection:adultvhs OR collection:mensmagazines_post70s OR collection:vintage-erotica '
    'OR collection:classic_adult_films OR XXX OR Porno OR Porn OR Erotica OR Erotic '
    'OR Softcore OR "Adult Film" OR "Adult Video" OR "Alpha France" OR "Marc Dorcel" '
    'OR Dorcel OR "Tinto Brass" OR "Emmanuelle" OR "Emanuelle" OR "Vivamax" '
    'OR "Swedish Erotica" OR "Color Climax" OR "Private Media" OR "Mario Salieri" '
    'OR "Joe D\'Amato" OR "Jess Franco" OR "Jean Rollin" OR "Radley Metzger")'
)


def build_adult_niche_queries():
    """
    4 ciljane neistražene 18+ niše (AVI/MPEG/DivX/FLV derivati + lakši 250-450 MB ripovi + noviji 2017-2026).
    """
    base_excl = (
        '-subject:gay -subject:"gay porn" -subject:"gay men" -subject:twink '
        '-subject:wrestling -subject:news -subject:trailer -identifier:openpublica*'
    )
    return [
        # 1. Stariji formati (AVI/MPEG/DivX/QuickTime/FLV) uploadani 2017.-2026. koji imaju .ia.mp4 derivat
        (
            "adult_legacy_modern_2017_2026",
            f'mediatype:(movies OR data) AND format:("AVI" OR "MPEG" OR "DivX" OR "QuickTime" OR "Flash Video") '
            f'AND item_size:[250000000 TO 9000000000] AND publicdate:[2017-01-01T00:00:00Z TO 2026-12-31T23:59:59Z] '
            f'AND {ADULT_QUERY_TERMS} AND {base_excl}',
            "downloads desc",
        ),
        # 2. Stariji formati (2006.-2016.) — VHS i DVD ripovi s .ia.mp4 derivatom
        (
            "adult_legacy_2006_2016",
            f'mediatype:(movies OR data) AND format:("AVI" OR "MPEG" OR "DivX" OR "QuickTime" OR "Flash Video") '
            f'AND item_size:[250000000 TO 6000000000] AND publicdate:[2006-01-01T00:00:00Z TO 2016-12-31T23:59:59Z] '
            f'AND {ADULT_QUERY_TERMS} AND {base_excl}',
            "downloads desc",
        ),
        # 3. Lakši moderni 18+ ripovi (250 MB - 450 MB)
        (
            "adult_lightweight_250_450mb",
            f'mediatype:(movies OR data) AND format:("MPEG4" OR "h.264" OR "Matroska") '
            f'AND item_size:[250000000 TO 450000000] AND {ADULT_QUERY_TERMS} AND {base_excl}',
            "downloads desc",
        ),
        # 4. Izvan standardnih filmskih kolekcija (data/texts/opensource/web) >= 450 MB
        (
            "adult_disguised_non_movies",
            f'mediatype:(data OR texts OR software OR opensource OR web) '
            f'AND format:("MPEG4" OR "Matroska" OR "h.264" OR "AVI" OR "MPEG") '
            f'AND item_size:[250000000 TO 9000000000] AND {ADULT_QUERY_TERMS} AND {base_excl}',
            "downloads desc",
        ),
    ]


def run_adult_unexplored_niches():
    duration_min = _parse_cli_int("--minutes", 45)
    start_ts = time.monotonic()
    deadline_ts = start_ts + duration_min * 60
    print(f"=== [ADULT 18+ UNEXPLORED NICHES v1.1] Start (limit: {duration_min} min) ===", flush=True)

    existing_archive_ids, seen_tmdb_ids, seen_title_years = fetch_movie_ids_without_disabling()
    checkpoint = load_checkpoint()
    slice_pages = dict(checkpoint.get("slice_pages") or {})
    added_count = [0]
    stats = {}  # reason -> count
    def bump(reason):
        with mem_lock:
            stats[reason] = stats.get(reason, 0) + 1

    def process_candidate(doc, slice_name):
        if time.monotonic() > deadline_ts:
            return
        ident = (doc.get("identifier") or "").strip()
        if not ident or ident in existing_archive_ids or ident.lower().startswith(("youtube-", "yt-", "openpublica-")):
            bump("duplikat_ili_prefix")
            return

        raw_t = doc.get("title") or ident
        if isinstance(raw_t, list):
            raw_t = raw_t[0]
        item_blob = f"{ident} {raw_t} {doc.get('subject') or ''} {str(doc.get('description') or '')[:500]}"
        if NOISE_RE.search(item_blob) or BLOCKED_MALE_GAY_RE.search(item_blob):
            bump("noise_ili_gay")
            return

        videos, arch_md = get_archive_item_details(ident, min_size_mb=MIN_FILE_MB, allow_mkv=True)
        valid_vids = [
            v for v in (videos or [])
            if MIN_FILE_MB <= float(v.get("size_mb") or 0) <= MAX_FILE_MB
            and str(v.get("filename") or "").lower().endswith((".mp4", ".m4v", ".mkv"))
            and not NOISE_RE.search(str(v.get("filename") or ""))
            and not BLOCKED_MALE_GAY_RE.search(str(v.get("filename") or ""))
        ]
        if not valid_vids or len(valid_vids) > 8:
            bump("nema_videa_ili_previse_fajlova")
            return

        best = pick_best_video_file(valid_vids)
        if not best:
            return

        # Obvezna HEAD+TAIL provjera kontejnera (mrtvi streamovi, audio-only, stvarno trajanje)
        c_info = _read_head_and_tail_full(best["stream_url"], archive_id=ident)
        if c_info.get("confirmed_dead"):
            bump("mrtav_stream")
            return
        f_sz = int(c_info.get("file_size") or 0)
        if c_info.get("audio_count", 0) > 0 and c_info.get("video_count", 0) == 0 and (0 < f_sz < 220_000_000):
            bump("audio_only")
            return

        arch_rt = int(c_info.get("container_runtime_min") or best.get("duration_mins") or 0)
        if 0 < arch_rt < MIN_RUNTIME_MIN or arch_rt > MAX_RUNTIME_MIN:
            bump("trajanje_izvan_raspona")
            return
        if arch_rt <= 0 and float(best.get("size_mb") or 0) < 280.0:
            bump("nema_trajanja_i_malo_mb")
            return

        meta_blob = f"{item_blob} {arch_md.get('external-identifier') or ''}"
        imdb_m = IMDB_ID_RE.search(meta_blob)
        imdb_id = imdb_m.group(1).lower() if imdb_m else ""

        clean_t, y_from_t = clean_filename_to_title(str(raw_t), fallback_to_stem=False)
        rel_year = y_from_t or extract_year_from_text(str(arch_md.get("year") or doc.get("year") or ""))
        fn_clean, _ = clean_filename_to_title(str(best.get("filename") or ""), fallback_to_stem=False)
        title_cands = [c for c in [clean_t, fn_clean] if c and len(c) >= 3]
        if not title_cands:
            return

        chosen_hit = lookup_tmdb_adult_by_imdb(imdb_id) if imdb_id else None
        if not chosen_hit:
            chosen_hit = search_tmdb_adult_by_title(title_cands, rel_year)

        mid = 0
        final_title = title_cands[0]
        tmdb_rt = 0
        poster_url = f"https://archive.org/services/img/{ident}"
        backdrop_url = ""
        desc = ""
        rating = 0.0
        resolved_genres = []
        source_tag = f"ARCHIVE-XXX:{arch_rt}m"

        if chosen_hit is not None and chosen_hit.get("adult") is True:
            cand_mid = int(chosen_hit["id"])
            with mem_lock:
                if cand_mid in seen_tmdb_ids:
                    return
            details = get_tmdb_movie_details(cand_mid)
            if details and details.get("poster_path"):
                tmdb_rt = int(details.get("runtime") or 0)
                if tmdb_rt >= 55 and arch_rt > 0 and (arch_rt < int(tmdb_rt * 0.72) or arch_rt > int(tmdb_rt * 1.35)):
                    return
                mid = cand_mid
                final_title = details.get("orig_title") or details.get("hr_title") or final_title
                rel_year = extract_year_from_text(details.get("release_date") or "") or rel_year
                poster_url = f"{TMDB_IMG_POSTER}{details['poster_path']}"
                backdrop_url = f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details.get("backdrop_path") else ""
                desc = details.get("overview_hr") or str(arch_md.get("description") or "")[:400]
                rating = round(float(details.get("vote_average") or 0.0), 1)
                resolved_genres = resolve_adult_genres(details, ident, arch_md, final_title)
                source_tag = f"TMDB:{mid}"

        if not resolved_genres:
            colls = arch_md.get("collection") or doc.get("collection") or []
            if isinstance(colls, str):
                colls = [colls]
            in_adult_col = bool({str(c).strip().lower() for c in colls} & TRUSTED_ADULT_COLLECTIONS)
            signal_blob = f"{ident} {raw_t} {final_title} {arch_md.get('subject') or ''} {best.get('filename') or ''}"
            has_sig = bool(SPECIFIC_ADULT_STUDIO_OR_SERIES_RE.search(signal_blob)) or bool(SOFT_EROTIC_MAINSTREAM_RE.search(signal_blob))
            if not in_adult_col and not has_sig:
                bump("bez_adult_signala")
                return
            raw_desc = re.sub(r"<[^>]+>", " ", str(arch_md.get("description") or doc.get("description") or "")).strip()[:450]
            desc = translate_to_croatian(raw_desc) if raw_desc else ""
            resolved_genres = (
                ["18+ Soft"]
                if SOFT_EROTIC_MAINSTREAM_RE.search(f"{final_title} {best['filename']} {desc}")
                else ["18+ Hard"]
            )

        if not verify_stream_url_playable(best["stream_url"]):
            bump("neplayabilan_stream")
            return

        norm_t = normalize_for_exact_title_compare(final_title)
        ty_key = (norm_t, rel_year)
        with mem_lock:
            if ident in existing_archive_ids or (mid > 0 and mid in seen_tmdb_ids) or (norm_t and ty_key in seen_title_years):
                return
            existing_archive_ids.add(ident)
            if mid > 0:
                seen_tmdb_ids.add(mid)
            if norm_t:
                seen_title_years.add(ty_key)

        tier = max(best.get("aspect_tier", 1), compute_aspect_tier(f"{ident} {best['filename']}"))
        pop_score = (1500.0 if mid > 0 else 950.0) + (rel_year * 2) + (300.0 if tier == 2 else 0.0)

        supabase_upsert(
            "catalog_items",
            [{
                "archive_id": ident,
                "tmdb_id": mid,
                "title": final_title[:180],
                "media_type": "movie",
                "genres": resolved_genres,
                "release_year": rel_year,
                "rating": rating,
                "popularity_score": pop_score,
                "description_hr": desc,
                "poster_url": poster_url,
                "backdrop_url": backdrop_url,
                "stream_url": best["stream_url"],
                "is_featured": False,
                "is_valid": True,
                "tmdb_runtime": tmdb_rt,
                "archive_runtime": arch_rt,
            }],
            "archive_id",
        )
        with mem_lock:
            added_count[0] += 1
        print(
            f"  + [{slice_name} | {resolved_genres[0]} | {int(best['size_mb'])}MB | {source_tag}] {final_title} ({rel_year}) [{ident}]",
            flush=True,
        )

    for slice_name, q, sort_mode in build_adult_niche_queries():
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
                        "fl[]": ["identifier", "title", "year", "downloads", "description", "subject", "collection"],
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
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(process_candidate, d, slice_name) for d in docs_batch]
            for fut in as_completed(futs):
                try:
                    fut.result(timeout=1)
                except Exception:
                    pass
        save_checkpoint({"slice_pages": slice_pages})

    elapsed = (time.monotonic() - start_ts) / 60.0
    if stats:
        top_s = ", ".join(f"{k}={v}" for k, v in sorted(stats.items(), key=lambda x: -x[1]))
        print(f"  [SAŽETAK ODBACIVANJA] {top_s}", flush=True)
    print(f"=== [ADULT 18+ UNEXPLORED NICHES v1.1] Završeno za {elapsed:.1f} min | Dodano: {added_count[0]} naslova. ===", flush=True)


if __name__ == "__main__":
    run_adult_unexplored_niches()
    sys.stdout.flush()
    os._exit(0)
