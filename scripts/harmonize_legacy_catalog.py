import os
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import requests.api

socket.setdefaulttimeout(15)

_ORIG_SESSION_REQUEST = requests.Session.request
_ORIG_API_REQUEST = requests.api.request


def _fast_timeout_request(self, method, url, *args, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (5, 25)
        return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)
    kwargs["timeout"] = (3, 6)
    return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)


def _fast_api_request(method, url, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (5, 25)
        return _ORIG_API_REQUEST(method, url, **kwargs)
    kwargs["timeout"] = (3, 6)
    return _ORIG_API_REQUEST(method, url, **kwargs)


requests.Session.request = _fast_timeout_request
requests.api.request = _fast_api_request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sync_common import (
    SB_HEADERS,
    SUPABASE_URL,
    compute_hollywood_popularity_score,
    compute_true_quality_score,
    determine_primary_genres,
    extract_year_from_text,
    flush_audit_log,
    get_tmdb_movie_details,
    is_allowed_mainstream_production,
    is_text_untranslated_to_croatian,
    sanitize_tmdb_rating,
    supabase_patch_row,
)
from sync_authors import AUTHORS

mem_lock = threading.RLock()
MAX_DURATION_SECONDS = 35 * 60

PROTECTED_GENRE_SET = {
    "18+ soft", "18+ hard", "18+",
    "ex-yu filmovi", "ex-yu crtići",
    "disney i pixar klasici", "disney kratki crtići",
    "božićni",
}

PROTECTED_AUTHOR_BASE_IDS = {aid.strip().lower() for _, aid in AUTHORS if aid}


def is_protected_author_item(archive_id):
    aid_low = str(archive_id or "").strip().lower()
    if not aid_low:
        return False
    if "filmography" in aid_low or "complete-films" in aid_low:
        return True
    base_ident = aid_low.split(",tmdb-")[0].split(",mp4")[0].strip()
    return base_ident in PROTECTED_AUTHOR_BASE_IDS


def fetch_disabled_id_set():
    """Brzo dohvaća ID-jeve redaka koji su trenutno is_valid=false (samo stupac id)."""
    disabled_ids = set()
    offset = 0
    page_size = 1000
    while True:
        h = dict(SB_HEADERS)
        h["Range"] = f"{offset}-{offset + page_size - 1}"
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id&is_valid=eq.false&order=id.asc",
            headers=h,
            timeout=(5, 20),
        )
        if r.status_code not in (200, 206):
            break
        batch = r.json() or []
        if not batch:
            break
        for row in batch:
            if row.get("id"):
                disabled_ids.add(row["id"])
        if len(batch) < page_size:
            break
        offset += page_size
    return disabled_ids


def fetch_all_active_rows():
    """Brzo dohvaća aktivne zapise odvojeno za filmove/koncerte (bez teških episodes) i serije."""
    rows = []
    # 1. Filmovi i koncerti (bez episodes stupca -> 10x brži prijenos)
    movie_cols = (
        "id,archive_id,tmdb_id,title,media_type,genres,release_year,rating,"
        "popularity_score,description_hr,stream_url,is_featured,is_valid,"
        "tmdb_runtime,archive_runtime,original_language,production_countries"
    )
    for mtype in ("movie", "concert"):
        offset = 0
        page_size = 1000
        while True:
            h = dict(SB_HEADERS)
            h["Range"] = f"{offset}-{offset + page_size - 1}"
            r = requests.get(
                f"{SUPABASE_URL}/rest/v1/catalog_items?select={movie_cols}&media_type=eq.{mtype}&is_valid=eq.true&order=id.asc",
                headers=h,
                timeout=(5, 25),
            )
            if r.status_code not in (200, 206):
                break
            batch = r.json() or []
            if not batch:
                break
            rows.extend(batch)
            if len(batch) < page_size:
                break
            offset += page_size

    # 2. Serije (uklj. episodes)
    series_cols = (
        "id,archive_id,tmdb_id,title,media_type,genres,release_year,rating,"
        "popularity_score,stream_url,episodes,is_featured,is_valid"
    )
    offset = 0
    page_size = 500
    while True:
        h = dict(SB_HEADERS)
        h["Range"] = f"{offset}-{offset + page_size - 1}"
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select={series_cols}&media_type=eq.series&is_valid=eq.true&order=id.asc",
            headers=h,
            timeout=(5, 25),
        )
        if r.status_code not in (200, 206):
            break
        batch = r.json() or []
        if not batch:
            break
        rows.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size

    return rows


def recover_falsely_deactivated_from_audit():
    """Paralelno vraća sve filmove koje je prethodni run harmonize_legacy_catalog.py ugasio,
    a trenutno su još ugašeni (is_valid=false) i prolaze ažurirana pravila."""
    print("0/2 Paralelna provjera i povrat ugašenih autorskih/dječjih/EU filmova iz audit loga...", flush=True)
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_audit_log",
            headers=SB_HEADERS,
            params={
                "select": "id,catalog_row_id,archive_id,tmdb_id,title",
                "script_name": "eq.harmonize_legacy_catalog.py",
                "action": "eq.DEACTIVATE",
                "order": "id.desc",
                "limit": 1000,
            },
            timeout=(5, 20),
        )
        if r.status_code != 200:
            return 0
        logs = r.json() or []
    except Exception:
        return 0

    disabled_now = fetch_disabled_id_set()
    unique_entries = []
    seen_row_ids = set()
    for entry in logs:
        rid = entry.get("catalog_row_id")
        if not rid or rid in seen_row_ids:
            continue
        seen_row_ids.add(rid)
        if rid in disabled_now:
            unique_entries.append(entry)

    if not unique_entries:
        print("  ✓ Nema zaostalih ugašenih zapisa za povrat.", flush=True)
        return 0

    print(f"  Provjeravam {len(unique_entries)} trenutno ugašenih zapisa iz audit loga (20 niti)...", flush=True)
    restored = [0]

    def check_and_restore(entry):
        rid = entry["catalog_row_id"]
        aid = str(entry.get("archive_id") or "")
        mid = int(entry.get("tmdb_id") or 0)
        title = str(entry.get("title") or "")

        if "los-abrazos-rotos-2009" in aid.lower():
            almo_det = get_tmdb_movie_details(21028)
            patch_almo = {
                "is_valid": True,
                "tmdb_id": 21028,
                "title": (almo_det or {}).get("hr_title") or "Slomljeni zagrljaji",
                "release_year": 2009,
                "original_language": "es",
                "production_countries": ["ES"],
                "genres": ["Drama", "Romantični", "Triler i misterija"],
            }
            if (almo_det or {}).get("overview_hr"):
                patch_almo["description_hr"] = almo_det["overview_hr"]
            supabase_patch_row("catalog_items", rid, patch_almo)
            with mem_lock:
                restored[0] += 1
            print(f"  ↺ [ALMODÓVAR ISPRAVAK + POVRAT] Slomljeni zagrljaji (2009) [{aid}]", flush=True)
            return

        should_restore = is_protected_author_item(aid)
        if not should_restore and mid > 0:
            det = get_tmdb_movie_details(mid)
            if det and is_allowed_mainstream_production(det):
                should_restore = True

        if should_restore:
            supabase_patch_row("catalog_items", rid, {"is_valid": True})
            with mem_lock:
                restored[0] += 1
            print(f"  ↺ [AUDIT ROLLBACK VRAĆEN] {title} [{aid}]", flush=True)

    pool = ThreadPoolExecutor(max_workers=20)
    try:
        for start_i in range(0, len(unique_entries), 50):
            chunk = unique_entries[start_i:start_i + 50]
            futs = [pool.submit(check_and_restore, e) for e in chunk]
            try:
                for fut in as_completed(futs, timeout=30):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                for f in futs:
                    if not f.done():
                        f.cancel()
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    flush_audit_log(force=True)
    print(f"  ✓ Vraćeno {restored[0]} autorskih/dječjih/EU filmova iz audit loga.", flush=True)
    return restored[0]


def run_harmonize_legacy_catalog():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_DURATION_SECONDS
    print("=== [HARMONIZE LEGACY CATALOG v3] Dovođenje svih starih zapisa pod špag (brza paralelna obrada) ===", flush=True)

    recover_falsely_deactivated_from_audit()

    all_active = fetch_all_active_rows()
    movies = [r for r in all_active if r.get("media_type") == "movie"]
    series = [r for r in all_active if r.get("media_type") == "series"]
    concerts = [r for r in all_active if r.get("media_type") == "concert"]

    print(
        f"  Učitano aktivnih zapisa: {len(all_active)} "
        f"(Filmovi: {len(movies)}, Serije: {len(series)}, Koncerti: {len(concerts)})",
        flush=True,
    )

    # 1. Zaštita i provjera svih aktivnih serija (uklj. Silo)
    series_fixed = 0
    for sr in series:
        eps = sr.get("episodes") or []
        if not isinstance(eps, list) or len(eps) == 0:
            supabase_patch_row("catalog_items", sr["id"], {"is_valid": False})
            series_fixed += 1
            print(f"  ✕ Ugašena prazna serija bez epizoda: {sr.get('title')} ({sr.get('archive_id')})", flush=True)
            continue

        dedup_eps = {}
        for ep in eps:
            if not isinstance(ep, dict):
                continue
            s = int(ep.get("season") or 1)
            e = int(ep.get("episode") or 0)
            u = str(ep.get("url") or "").strip()
            if s >= 1 and e >= 1 and u.startswith("http"):
                key = (s, e)
                prev = dedup_eps.get(key)
                if prev is None or (u.lower().endswith(".mp4") and not str(prev.get("url") or "").lower().endswith(".mp4")):
                    dedup_eps[key] = ep

        clean_eps = [dedup_eps[k] for k in sorted(dedup_eps.keys())]
        if clean_eps and len(clean_eps) != len(eps):
            supabase_patch_row(
                "catalog_items",
                sr["id"],
                {"episodes": clean_eps, "stream_url": clean_eps[0]["url"]},
            )
            series_fixed += 1
            print(f"  ↻ Uredno posložene epizode serije: {sr.get('title')} ({len(eps)} -> {len(clean_eps)} ep.)", flush=True)

    # 2. Filmovi koji imaju tmdb_id > 0 i nedostaje im original_language / production_countries ili imaju stare atribute
    target_movies = [
        m for m in movies
        if int(m.get("tmdb_id") or 0) > 0
        and (
            not str(m.get("original_language") or "").strip()
            or not (m.get("production_countries") or [])
            or float(m.get("rating") or 0.0) >= 9.5
            or is_text_untranslated_to_croatian(m.get("description_hr") or "")
        )
    ]

    print(
        f"  Pronađeno {len(target_movies)} aktivnih filmova sa starim/nepotpunim metapodacima za usklađivanje...",
        flush=True,
    )

    stats = {
        "enriched": 0,
        "blocked_non_mainstream": 0,
        "protected_kept": 0,
    }

    def harmonize_movie(row):
        if time.monotonic() > deadline_ts:
            return
        mid = int(row.get("tmdb_id") or 0)
        if mid <= 0:
            return

        aid = str(row.get("archive_id") or "")
        old_genres = list(row.get("genres") or [])
        protected_tags = [g for g in old_genres if str(g).lower() in PROTECTED_GENRE_SET]
        is_author_protected = is_protected_author_item(aid)
        is_protected = bool(protected_tags) or is_author_protected

        details = get_tmdb_movie_details(mid)
        if not details:
            return

        orig_lang = str(details.get("original_language") or "").lower().strip()
        countries = sorted({str(c).upper().strip() for c in (details.get("countries") or []) if c})
        rel_year = extract_year_from_text(details.get("release_date") or "") or int(row.get("release_year") or 0)
        hr_title = (details.get("hr_title") or "").strip()
        hr_overview = (details.get("overview_hr") or "").strip()

        if not is_protected and not is_allowed_mainstream_production(details):
            patch_blk = {"is_valid": False}
            if orig_lang:
                patch_blk["original_language"] = orig_lang
            if countries:
                patch_blk["production_countries"] = countries
            supabase_patch_row("catalog_items", row["id"], patch_blk)
            with mem_lock:
                stats["blocked_non_mainstream"] += 1
            print(
                f"  ✕ [LEGACY BLOKADA | lang:{orig_lang or '?'} | zemlje:{','.join(countries) or '?'}] "
                f"{row.get('title')} ({rel_year}) [{aid}]",
                flush=True,
            )
            return

        patch = {}
        if orig_lang and str(row.get("original_language") or "").strip().lower() != orig_lang:
            patch["original_language"] = orig_lang
        if countries and sorted(str(c).upper() for c in (row.get("production_countries") or [])) != countries:
            patch["production_countries"] = countries

        new_rating = sanitize_tmdb_rating(details)
        if abs(new_rating - float(row.get("rating") or 0.0)) >= 0.1:
            patch["rating"] = new_rating

        s_url = str(row.get("stream_url") or "")
        q_est = compute_true_quality_score(s_url, duration_mins=int(row.get("archive_runtime") or 0))
        new_pop = compute_hollywood_popularity_score(details, rel_year, q_est)
        if is_author_protected:
            new_pop = max(new_pop, 1800.0 + (float(details.get("vote_average") or 0.0) * 150.0))
        if abs(new_pop - float(row.get("popularity_score") or 0.0)) >= 50.0:
            patch["popularity_score"] = round(new_pop, 2)

        old_desc = str(row.get("description_hr") or "").strip()
        if hr_overview and (not old_desc or is_text_untranslated_to_croatian(old_desc)) and not is_text_untranslated_to_croatian(hr_overview):
            patch["description_hr"] = hr_overview

        if not protected_tags:
            computed_genres = determine_primary_genres(
                details["genre_ids"],
                details["companies"],
                details["orig_title"],
                hr_title,
                hr_overview,
                None,
                orig_lang=orig_lang,
                countries=countries,
                rel_year=rel_year,
                vote_average=float(details.get("vote_average") or 0.0),
                has_backdrop=bool(details.get("backdrop_path")),
            )[:3]
            if computed_genres and computed_genres != old_genres:
                patch["genres"] = computed_genres
        else:
            with mem_lock:
                stats["protected_kept"] += 1

        if patch:
            supabase_patch_row("catalog_items", row["id"], patch)
            with mem_lock:
                stats["enriched"] += 1

    pool = ThreadPoolExecutor(max_workers=22)
    try:
        for start_i in range(0, len(target_movies), 80):
            if time.monotonic() > deadline_ts:
                print("  ⏱ Dostignut vremenski limit harmonizacije — uredno spremam i završavam...", flush=True)
                break
            chunk = target_movies[start_i:start_i + 80]
            futs = [pool.submit(harmonize_movie, r) for r in chunk]
            try:
                for fut in as_completed(futs, timeout=45):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                for f in futs:
                    if not f.done():
                        f.cancel()
            if (start_i // 80 + 1) % 5 == 0:
                flush_audit_log(force=True)
                print(
                    f"  ... Obrada {min(start_i + 80, len(target_movies))}/{len(target_movies)} | "
                    f"Usklađeno: {stats['enriched']}, blokirano starih ne-mainstream: {stats['blocked_non_mainstream']}...",
                    flush=True,
                )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    flush_audit_log(force=True)
    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [HARMONIZE LEGACY CATALOG v3] Završeno za {elapsed:.1f} min! "
        f"Serije uređene: {series_fixed} | Filmovi usklađeni: {stats['enriched']} | "
        f"Zaštićene kategorije očuvane: {stats['protected_kept']} | "
        f"Stari ne-mainstream blokirani: {stats['blocked_non_mainstream']}. ===",
        flush=True,
    )


if __name__ == "__main__":
    run_harmonize_legacy_catalog()
    flush_audit_log(force=True)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
