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

import sync_common as sc
from sync_common import (
    ISO_639_1_TO_2,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    compute_true_quality_score,
    determine_primary_genres,
    extract_year_from_text,
    fetch_existing_catalog_state,
    get_archive_item_details,
    get_tmdb_movie_details,
    has_multiple_tmdb_versions,
    inspect_stream_audio_tracks,
    is_foreign_dub_without_english,
    is_text_untranslated_to_croatian,
    pick_best_video_file,
    supabase_patch_row,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)

mem_lock = threading.RLock()


def _create_fresh_http_session():
    sess = requests.Session()
    adp = requests.adapters.HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=0)
    sess.mount("https://", adp)
    sess.mount("http://", adp)
    if hasattr(sc, "session"):
        sc.session = sess
    return sess


_HTTP_SESSION = _create_fresh_http_session()

MAX_AUDIT_DURATION_SECONDS = 48 * 60
BATCH_MOVIES_PER_RUN = 1800
CHECKPOINT_ARCHIVE_ID = "checkpoint:catalog_audit_v1"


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
                "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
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
                "title": "Catalog Audio, Quality & Translation Audit Checkpoint v1",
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


def search_clean_replacement_on_archive(details, rel_year, existing_archive_ids):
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
                    "rows": 15,
                    "page": 1,
                    "output": "json",
                },
                timeout=(3, 5),
            )
            docs = ((r.json() or {}).get("response") or {}).get("docs") or [] if r.status_code == 200 else []
        except Exception:
            docs = []

        for doc in docs:
            ident = (doc.get("identifier") or "").strip()
            if not ident or ident in existing_archive_ids or ident.lower().startswith(("youtube-", "yt-")):
                continue
            videos, arch_md = get_archive_item_details(ident, min_size_mb=420, allow_mkv=True)
            valid_vids = [v for v in videos if 420 <= float(v.get("size_mb") or 0) <= 8500]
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
            if is_foreign_dub_without_english(arch_md, ident, best["stream_url"], details.get("original_language", "")):
                continue
            if not verify_stream_url_playable(best["stream_url"]):
                continue
            return ident, best, arch_rt
    return None, None, 0


def audit_and_upgrade_catalog():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_AUDIT_DURATION_SECONDS
    print("=== [CATALOG AUDIT & UPGRADE] Provjera audija, Multi-Audio, HD ranga i HR prijevoda ===", flush=True)

    existing_archive_ids, _, _, all_movie_rows = fetch_existing_catalog_state("movie")
    audited_ids = load_audit_checkpoint()

    by_tmdb = {}
    for row in all_movie_rows:
        if not row.get("is_valid", True):
            continue
        mid = int(row.get("tmdb_id") or 0)
        if mid > 0:
            by_tmdb.setdefault(mid, []).append(row)

    def priority_key(m):
        rows = by_tmdb[m]
        has_untranslated = any(is_text_untranslated_to_croatian(r.get("description_hr") or "") for r in rows)
        return (len(rows), 1 if has_untranslated else 0)

    pending_mids = [mid for mid in by_tmdb if mid not in audited_ids]
    pending_mids.sort(key=priority_key, reverse=True)

    if not pending_mids:
        print("  Svi filmovi u katalogu su već prošli reviziju — resetiranje ciklusa!", flush=True)
        audited_ids.clear()
        pending_mids = sorted(by_tmdb.keys(), key=priority_key, reverse=True)

    batch_mids = pending_mids[:BATCH_MOVIES_PER_RUN]
    print(
        f"  Ukupno aktivnih filmova: {len(by_tmdb)} | Već revidirano: {len(audited_ids)} | "
        f"U ovom paketu: {len(batch_mids)} filmova.",
        flush=True,
    )

    stats = {
        "reranked": 0,
        "multi_audio_found": 0,
        "dub_removed": 0,
        "upgraded_replaced": 0,
        "translated_hr": 0,
    }

    def audit_single_movie(mid):
        if time.monotonic() > deadline_ts:
            return False
        rows = by_tmdb.get(mid) or []
        if not rows:
            return True

        details = get_tmdb_movie_details(mid)
        if not details:
            return False

        orig_lang = (details.get("original_language") or "").lower()
        allowed_iso = {"eng", "und", "zxx"} | ISO_639_1_TO_2.get(orig_lang, set())
        rel_year = extract_year_from_text(details.get("release_date") or "") or int(rows[0].get("release_year") or 0)
        hr_title = (details.get("hr_title") or "").strip()
        hr_overview = (details.get("overview_hr") or "").strip()

        valid_scored = []
        needs_upgrade = False

        for r in rows:
            arch_id = str(r.get("archive_id") or "")
            base_ident = arch_id.split(",")[0]
            s_url = str(r.get("stream_url") or "")
            fn_from_url = unquote(s_url.split("/")[-1]) if "/" in s_url else arch_id
            old_title = str(r.get("title") or "").strip()
            old_desc = str(r.get("description_hr") or "").strip()

            track_cnt, track_langs = inspect_stream_audio_tracks(s_url)
            is_multi = track_cnt >= 2

            is_bad_dub = False
            if track_cnt >= 1 and track_langs and not (track_langs & {"und", "zxx"}):
                if not (track_langs & allowed_iso):
                    is_bad_dub = True

            videos, arch_md = get_archive_item_details(base_ident, min_size_mb=100, allow_mkv=True)
            if not is_bad_dub and arch_md:
                if is_foreign_dub_without_english(arch_md, base_ident, s_url, orig_lang):
                    is_bad_dub = True

            if is_bad_dub:
                supabase_patch_row("catalog_items", r["id"], {"is_valid": False})
                with mem_lock:
                    stats["dub_removed"] += 1
                print(
                    f"  - [UKLONJENA SINKRONIZACIJA | trake:{list(track_langs)}] {hr_title} ({rel_year}) [{arch_id}]",
                    flush=True,
                )
                continue

            matched_v = None
            for v in videos:
                if v.get("stream_url") == s_url or os.path.basename(v.get("filename") or "") == fn_from_url:
                    matched_v = v
                    break

            w = matched_v.get("width", 0) if matched_v else 0
            h = matched_v.get("height", 0) if matched_v else 0
            sz = matched_v.get("size_mb", 0) if matched_v else 0
            dur = matched_v.get("duration_mins", 0) if matched_v else int(r.get("archive_runtime") or 0)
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
            new_pop = max(float(details["popularity"]) * 100.0, 2500.0) + (rel_year * 2) + (q_score * 10.0)
            old_pop = float(r.get("popularity_score") or 0.0)
            if abs(new_pop - old_pop) >= 5.0:
                patch_payload["popularity_score"] = new_pop

            title_updated = False
            if hr_title and hr_title != old_title and orig_lang != "en":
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
                    if title_updated or desc_updated:
                        stats["translated_hr"] += 1
                if title_updated or desc_updated:
                    print(f"  🌐 [HR PRIJEVOD] {old_title} -> {hr_title} ({rel_year})", flush=True)

            valid_scored.append((q_score, h, arch_id))

        if not valid_scored or (len(valid_scored) == 1 and needs_upgrade):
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
                pop_new = max(float(details["popularity"]) * 100.0, 2500.0) + (rel_year * 2) + (q_new * 10.0)
                genres = determine_primary_genres(
                    details["genre_ids"],
                    details["companies"],
                    details["orig_title"],
                    hr_title,
                    hr_overview,
                    None,
                )[:3]
                supabase_upsert(
                    "catalog_items",
                    [{
                        "archive_id": new_ident,
                        "tmdb_id": mid,
                        "title": hr_title,
                        "media_type": "movie",
                        "genres": genres,
                        "release_year": rel_year,
                        "rating": round(details["vote_average"], 1),
                        "popularity_score": pop_new,
                        "description_hr": hr_overview,
                        "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
                        "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
                        "stream_url": best_vid["stream_url"],
                        "is_featured": details["vote_average"] >= 7.8 and 16 not in details["genre_ids"],
                        "is_valid": True,
                        "tmdb_runtime": int(details.get("runtime") or 0),
                        "archive_runtime": arch_rt,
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

    pool = ThreadPoolExecutor(max_workers=12)
    try:
        for start_i in range(0, len(batch_mids), 16):
            if time.monotonic() > deadline_ts:
                break
            chunk = batch_mids[start_i:start_i + 16]
            fut_map = {pool.submit(audit_single_movie, m): m for m in chunk}
            try:
                for fut in as_completed(fut_map, timeout=min(35, max(2.0, deadline_ts - time.monotonic()))):
                    m_done = fut_map[fut]
                    try:
                        if fut.result(timeout=1):
                            audited_ids.add(m_done)
                    except Exception:
                        pass
            except Exception:
                for f in fut_map:
                    f.cancel()

            if (start_i // 16 + 1) % 10 == 0:
                save_audit_checkpoint(audited_ids)
                print(
                    f"  ... Revidirano ukupno {len(audited_ids)}/{len(by_tmdb)} | "
                    f"HR prijevodi: {stats['translated_hr']}, prerangirano: {stats['reranked']}, "
                    f"nadograđeno: {stats['upgraded_replaced']}...",
                    flush=True,
                )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    save_audit_checkpoint(audited_ids)
    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [CATALOG AUDIT & UPGRADE] Završeno za {elapsed:.1f} min! "
        f"Revidirano ukupno: {len(audited_ids)}/{len(by_tmdb)} | "
        f"Prevedeno na HR: {stats['translated_hr']} | Prerangirano verzija: {stats['reranked']} | "
        f"Multi-Audio potvrđeno: {stats['multi_audio_found']} | Uklonjeno sinkronizacija: {stats['dub_removed']} | "
        f"Nadograđeno/zamijenjeno: {stats['upgraded_replaced']}. ===",
        flush=True,
    )


if __name__ == "__main__":
    audit_and_upgrade_catalog()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
