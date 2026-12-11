import os
import re
import socket
import sys
import time
import requests
import requests.api

socket.setdefaulttimeout(12)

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
    is_archive_outage_active,
    verify_archive_org_available,
    SB_HEADERS,
    SUPABASE_URL,
    TMDB_API_KEY,
    TMDB_BASE,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    clean_filename_to_title,
    compute_hollywood_popularity_score,
    flush_audit_log,
    format_duration_text,
    get_archive_item_details,
    is_foreign_dub_without_english,
    sanitize_tmdb_rating,
    supabase_patch_row,
    supabase_upsert,
    verify_stream_url_playable,
)
from sync_series_and_cartoons import (
    direct_json_get,
    ensure_croatian_overview,
    fetch_tmdb_series_guide,
    parse_season_and_episodes,
)

SILO_TMDB_ID = 125988

SILO_SEED_IDENTIFIERS = [
    "silo_season-1",
    "silo-season-1",
    "silo_s01",
    "silo_season-2",
    "silo-season-2",
    "silo_s02",
    "silo-2023-s02",
    "silo.2023.s02",
    "silo.-s-02",
    "silo.-s-02-e-04.1080p.-atvp.-web-dl",
    "silo.-s-02-e-05.1080p.-atvp.-web-dl",
    "silo.-s-02-e-06.1080p.-atvp.-web-dl",
    "silo.-s-02-e-07.1080p.-atvp.-web-dl",
    "silo.-s-02-e-08.1080p.-atvp.-web-dl",
    "silo.-s-02-e-09.1080p.-atvp.-web-dl",
    "silo.-s-02-e-10.1080p.-atvp.-web-dl",
    "silo_season-3",
    "silo-season-3",
    "silo_s03",
    "silo-2023-s03",
    "silo.2023.s03",
    "silo.-s-03-e-01.1080p.-atvp.-web-dl",
    "silo.-s-03-e-02.1080p.-atvp.-web-dl",
    "silo.-s-03-e-03.1080p.-atvp.-web-dl",
    "silo.-s-03-e-04.1080p.-atvp.-web-dl",
    "silo.-s-03-e-05.1080p.-atvp.-web-dl",
    "silo.-s-03-e-06.1080p.-atvp.-web-dl",
    "silo.s03e07.1080p.web",
    "silo.s03e08.1080p.web",
    "silo.s03e09.1080p.web",
]

# Wildcard upiti (silo*) + nazivi epizoda S02E04-E10 jer uploadi s točkama/crticama (silo.s02e04 / silo.-s-02-e-04)
# nisu pogodeni obicnim upitom title:"Silo"
SILO_ARCHIVE_QUERIES = [
    '(title:silo* OR identifier:silo*) AND (s02* OR s-02* OR "season 2" OR season-2 OR 2x0* OR 2x10) AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer',
    '(title:silo* OR identifier:silo*) AND ("Harmonium" OR "Descent" OR "Barricades" OR "The Dive" OR "Book of Quinn" OR "Safeguard" OR "Into the Fire") AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer',
    '(title:silo* OR identifier:silo*) AND (s03* OR s-03* OR "season 3" OR season-3 OR 3x0* OR 3x10) AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer',
    '(title:silo* OR identifier:silo*) AND (s01* OR s-01* OR "season 1" OR season-1 OR 1x0* OR 1x10) AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer',
    'title:"Silo" AND (year:2023 OR year:2024 OR year:2025 OR year:2026) AND mediatype:(movies OR data OR texts OR software OR opensource OR web) AND -subject:trailer',
]

NON_SILO_NOISE_RE = re.compile(
    r"(?i)(?:grain\s+silo|missile\s+silo|silo\s+am|podcast|interview|trailer|teaser|review|recap|reaction|explained|behind\s+the\s+scenes)"
)


def fetch_existing_silo_rows():
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/catalog_items",
        headers=SB_HEADERS,
        params={
            "select": "id,archive_id,tmdb_id,title,media_type,genres,release_year,rating,popularity_score,description_hr,poster_url,backdrop_url,stream_url,episodes,is_valid",
            "tmdb_id": f"eq.{SILO_TMDB_ID}",
            "media_type": "eq.series",
            "order": "id.asc",
        },
        timeout=(5, 20),
    )
    if r.status_code == 200:
        return r.json() or []
    return []


def summarize_episodes(eps):
    by_s = {}
    for ep in eps:
        if not isinstance(ep, dict):
            continue
        s = int(ep.get("season") or 0)
        e = int(ep.get("episode") or 0)
        if s >= 1 and e >= 1:
            by_s.setdefault(s, []).append(e)
    return {s: sorted(set(v)) for s, v in sorted(by_s.items())}


def run_silo_sync():
    start_ts = time.monotonic()
    print("=== [SILO DEDICATED SYNC v2] Wildcard pretraga (S01 / S02E01-10 / S03) ===", flush=True)
    if not verify_archive_org_available(max_rounds=3, pause_between_rounds=12.0):
        return

    existing_rows = fetch_existing_silo_rows()
    print(f"1/4 Pronađeno {len(existing_rows)} postojećih redaka u bazi za Silos (tmdb_id={SILO_TMDB_ID}).", flush=True)

    best_by_se = {}
    best_mp4_by_se = {}

    for row in existing_rows:
        eps = row.get("episodes") or []
        print(f"  · Redak id={row['id']} [{row.get('archive_id')}] is_valid={row.get('is_valid')}: {summarize_episodes(eps)}", flush=True)
        for ep in eps:
            if not isinstance(ep, dict):
                continue
            s = int(ep.get("season") or 0)
            e = int(ep.get("episode") or 0)
            u = str(ep.get("url") or "").strip()
            fb = str(ep.get("fallback_url") or "").strip()
            if s >= 1 and e >= 1 and u.startswith("http"):
                key = (s, e)
                is_mp4 = u.lower().split("?")[0].endswith((".mp4", ".m4v"))
                q_score = 4500.0 if is_mp4 else 3500.0
                if key not in best_by_se or q_score > best_by_se[key]["quality_score"]:
                    best_by_se[key] = {
                        "season": s,
                        "episode": e,
                        "title": ep.get("title") or f"S{s:02d}E{e:02d}",
                        "url": u,
                        "duration": ep.get("duration") or "",
                        "quality_score": q_score,
                    }
                if is_mp4:
                    best_mp4_by_se[key] = {"url": u, "quality_score": q_score}
                elif fb.startswith("http"):
                    best_mp4_by_se[key] = {"url": fb, "quality_score": 4000.0}

    tv_basic = direct_json_get(f"{TMDB_BASE}/tv/{SILO_TMDB_ID}", {"api_key": TMDB_API_KEY, "language": "hr-HR"})
    tv_en = direct_json_get(f"{TMDB_BASE}/tv/{SILO_TMDB_ID}", {"api_key": TMDB_API_KEY, "language": "en-US"})
    if not tv_basic and not tv_en:
        print("  ! TMDB nije vratio podatke za Silos.", flush=True)
        return

    src_tv = tv_basic or tv_en
    total_seasons = max(int((src_tv or {}).get("number_of_seasons") or 3), 3)
    episode_guide, _, avg_rt, overview_hr, _ = fetch_tmdb_series_guide(SILO_TMDB_ID, list(range(1, total_seasons + 1)), tv_details=src_tv)
    if not overview_hr:
        overview_hr = ensure_croatian_overview((tv_en or {}).get("overview") or "", tmdb_id=SILO_TMDB_ID)

    print("2/4 Pretraga Archive.org s wildcardima (title:silo* / identifier:silo*) za sve epizode...", flush=True)
    docs_by_id = {}
    for sid in SILO_SEED_IDENTIFIERS:
        docs_by_id[sid] = {"identifier": sid, "title": "Silo"}

    for q in SILO_ARCHIVE_QUERIES:
        data = direct_json_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": q,
                "fl[]": ["identifier", "title", "year", "downloads"],
                "sort[]": "downloads desc",
                "rows": 120,
                "output": "json",
            },
        )
        for doc in (data or {}).get("response", {}).get("docs", []):
            ident = str(doc.get("identifier") or "").strip()
            if ident and ident not in docs_by_id:
                docs_by_id[ident] = doc

    print(f"  Pronađeno {len(docs_by_id)} kandidata na Archive.org-u za provjeru datoteka...", flush=True)

    checked_items = 0
    for ident, doc in docs_by_id.items():
        if ident.lower().startswith(("youtube-", "yt-")):
            continue
        raw_t = doc.get("title") or ident
        if isinstance(raw_t, list):
            raw_t = raw_t[0]
        if NON_SILO_NOISE_RE.search(f"{ident} {raw_t}"):
            continue

        videos, arch_md = get_archive_item_details(ident, min_size_mb=40, allow_mkv=True)
        if not videos:
            continue
        checked_items += 1
        item_title_meta = arch_md.get("title") or raw_t
        if isinstance(item_title_meta, list):
            item_title_meta = item_title_meta[0]

        for m in videos:
            fn = m.get("filename") or ""
            if NON_SILO_NOISE_RE.search(fn):
                continue
            if is_foreign_dub_without_english(arch_md, ident, fn, orig_lang="en"):
                continue

            s_num, ep_nums = parse_season_and_episodes(str(item_title_meta), fn, total_seasons_hint=total_seasons)
            if s_num < 1 or s_num > total_seasons or not ep_nums:
                s_num, ep_nums = parse_season_and_episodes(ident, fn, total_seasons_hint=total_seasons)
            if s_num < 1 or s_num > total_seasons or not ep_nums:
                continue

            dur = int(m.get("duration_mins") or 0)
            if dur > 0 and (dur < 25 or dur > 110):
                continue

            fn_low = fn.lower()
            is_mp4 = fn_low.endswith((".mp4", ".m4v"))
            aspect_bonus = int(m.get("aspect_tier", 1)) * 3000.0
            orig_bonus = 2200.0 if (not m.get("is_derivative") and is_mp4) else (1700.0 if not m.get("is_derivative") else 600.0)
            q_score = min(float(m.get("size_mb") or 0), 4000.0) + aspect_bonus + orig_bonus

            for e_no in ep_nums:
                if e_no < 1 or e_no > 15:
                    continue
                key = (s_num, e_no)
                if is_mp4:
                    if key not in best_mp4_by_se or q_score > best_mp4_by_se[key]["quality_score"]:
                        best_mp4_by_se[key] = {"url": m["stream_url"], "quality_score": q_score}
                if key not in best_by_se or q_score > best_by_se[key]["quality_score"]:
                    guide_entry = episode_guide.get(key)
                    clean_fn_t, _ = clean_filename_to_title(fn)
                    ep_name = (guide_entry[0] if guide_entry and guide_entry[0] else "") or clean_fn_t or f"Epizoda {e_no}"
                    prefix = f"S{s_num:02d}E{e_no:02d}"
                    disp_title = f"{prefix} - {ep_name}" if not ep_name.upper().startswith(prefix) else ep_name
                    best_by_se[key] = {
                        "season": s_num,
                        "episode": e_no,
                        "title": disp_title,
                        "url": m["stream_url"],
                        "duration": format_duration_text(dur or avg_rt),
                        "quality_score": q_score,
                        "source_ident": ident,
                    }

    print(f"3/4 Pregledano {checked_items} Archive.org paketa. Provjera dostupnosti streamova i slaganje epizoda...", flush=True)

    final_episodes = []
    for key in sorted(best_by_se.keys()):
        ep = best_by_se[key]
        url = ep["url"]
        fb_obj = best_mp4_by_se.get(key)
        fb_url = fb_obj["url"] if (fb_obj and fb_obj["url"] != url) else ""

        if not verify_stream_url_playable(url):
            if fb_url and verify_stream_url_playable(fb_url):
                url = fb_url
                fb_url = ""
            else:
                print(f"  ! Nedostupan stream za {ep['title']}: {url}", flush=True)
                continue

        entry = {
            "season": ep["season"],
            "episode": ep["episode"],
            "title": ep["title"],
            "url": url,
            "duration": ep["duration"],
        }
        if fb_url:
            entry["fallback_url"] = fb_url
        final_episodes.append(entry)
        src_note = f" (izvor: {ep['source_ident']})" if ep.get("source_ident") else " (iz baze)"
        print(f"  ✓ {ep['title']} [{ep['duration'] or '?'}]{src_note}", flush=True)

    if not final_episodes:
        print("  ! Nema pronađenih dostupnih epizoda za Silos.", flush=True)
        return

    poster_path = (src_tv or {}).get("poster_path") or (tv_en or {}).get("poster_path") or ""
    backdrop_path = (src_tv or {}).get("backdrop_path") or (tv_en or {}).get("backdrop_path") or ""
    pop_score = compute_hollywood_popularity_score(src_tv or tv_en or {}, 2023, 80) + (len(final_episodes) * 20.0)

    canonical_row = {
        "archive_id": f"tmdb-tv-{SILO_TMDB_ID}",
        "tmdb_id": SILO_TMDB_ID,
        "title": "Silos (2023)",
        "media_type": "series",
        "genres": ["Sci-Fi i fantastika serije"],
        "release_year": 2023,
        "rating": sanitize_tmdb_rating(src_tv or tv_en or {}),
        "popularity_score": pop_score,
        "description_hr": overview_hr,
        "poster_url": f"{TMDB_IMG_POSTER}{poster_path}" if poster_path else "",
        "backdrop_url": f"{TMDB_IMG_BACKDROP}{backdrop_path}" if backdrop_path else "",
        "stream_url": final_episodes[0]["url"],
        "episodes": final_episodes,
        "is_featured": True,
        "is_valid": True,
        "tmdb_runtime": 0,
        "archive_runtime": 0,
    }

    supabase_upsert("catalog_items", [canonical_row], "archive_id")

    for old_r in existing_rows:
        if str(old_r.get("archive_id") or "") != f"tmdb-tv-{SILO_TMDB_ID}" and old_r.get("is_valid", True):
            supabase_patch_row("catalog_items", old_r["id"], {"is_valid": False})

    flush_audit_log(force=True)
    elapsed = time.monotonic() - start_ts
    print(
        f"=== [SILO DEDICATED SYNC v2] Završeno za {elapsed:.1f}s! "
        f"Stanje u bazi po sezonama: {summarize_episodes(final_episodes)} (ukupno {len(final_episodes)} ep.). ===",
        flush=True,
    )


if __name__ == "__main__":
    run_silo_sync()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
