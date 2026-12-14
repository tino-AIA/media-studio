import gzip
import hashlib

R2_EXPORT_CHECKPOINT_ID = "checkpoint:r2_mirror_export_v1"


def load_last_r2_export_hash():
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            headers=SB_HEADERS,
            params={
                "select": "description_hr",
                "archive_id": f"eq.{R2_EXPORT_CHECKPOINT_ID}",
                "limit": 1,
            },
            timeout=(5, 15),
        )
        if r.status_code == 200:
            rows = r.json() or []
            if rows and rows[0].get("description_hr"):
                data = json.loads(rows[0]["description_hr"])
                return str(data.get("payload_sha256") or "")
    except Exception:
        pass
    return ""


def save_last_r2_export_hash(payload_sha256, total_items):
    try:
        requests.post(
            f"{SUPABASE_URL}/rest/v1/catalog_items?on_conflict=archive_id",
            headers={**SB_HEADERS, "Prefer": "resolution=merge-duplicates,return=minimal"},
            json=[{
                "archive_id": R2_EXPORT_CHECKPOINT_ID,
                "tmdb_id": 0,
                "title": "R2 Mirror Export Fingerprint v1",
                "media_type": "movie",
                "genres": [],
                "release_year": 0,
                "rating": 0.0,
                "popularity_score": -9999.0,
                "description_hr": json.dumps({
                    "payload_sha256": payload_sha256,
                    "total_items": total_items,
                    "exported_at": int(time.time()),
                }),
                "poster_url": "",
                "backdrop_url": "",
                "stream_url": "",
                "is_featured": False,
                "is_valid": False,
            }],
            timeout=(5, 15),
        )
    except Exception:
        pass

import json
import os
import time
import boto3
import requests
from botocore.config import Config

RAW_SB_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_URL = RAW_SB_URL[:-8] if RAW_SB_URL.endswith("/rest/v1") else RAW_SB_URL
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "").strip()

R2_ENDPOINT = os.environ.get("R2_ENDPOINT", "").strip()
R2_ACCESS_KEY_ID = os.environ.get("R2_ACCESS_KEY_ID", "").strip()
R2_SECRET_ACCESS_KEY = os.environ.get("R2_SECRET_ACCESS_KEY", "").strip()
R2_BUCKET_NAME = os.environ.get("R2_BUCKET_NAME", "media-studio-catalog").strip()

SB_HEADERS = {
    "apikey": SUPABASE_SERVICE_KEY,
    "Content-Type": "application/json",
}
if SUPABASE_SERVICE_KEY and not SUPABASE_SERVICE_KEY.startswith("sb_"):
    SB_HEADERS["Authorization"] = f"Bearer {SUPABASE_SERVICE_KEY}"


def fetch_paginated_small(endpoint_with_query, page_size=500):
    all_items = []
    offset = 0
    while True:
        headers = dict(SB_HEADERS)
        headers["Range"] = f"{offset}-{offset + page_size - 1}"
        url = f"{SUPABASE_URL}/rest/v1/{endpoint_with_query}"
        batch = None
        for attempt in range(3):
            try:
                r = requests.get(url, headers=headers, timeout=(6, 20))
                if r.status_code in (200, 206):
                    batch = r.json()
                    break
            except Exception:
                pass
            time.sleep(1.2 * (attempt + 1))

        if batch is None:
            raise RuntimeError(f"Neuspjelo dohvaćanje stranice offset={offset} za {endpoint_with_query}")
        if not batch:
            break
        all_items.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return all_items


def build_home_lite_items(catalog_items):
    """Izdvaja top ~1.100 JEDINSTVENIH stavki za instantno otvaranje početne stranice (<320 KB GZIP)."""
    selected = []
    seen_ids = set()
    seen_media_tmdb = set()
    seen_title_keys = set()

    def add_unique_slice(items_slice, limit_count):
        added = 0
        for it in items_slice:
            if added >= limit_count:
                break
            aid = it.get("archive_id")
            if not aid or aid in seen_ids:
                continue
            mtype = it.get("media_type") or "movie"
            mid = int(it.get("tmdb_id") or 0)
            if mid > 0:
                mt_key = (mtype, mid)
                if mt_key in seen_media_tmdb:
                    continue
                seen_media_tmdb.add(mt_key)
            t_norm = "".join(ch for ch in str(it.get("title") or "").lower() if ch.isalnum())
            yr = int(it.get("release_year") or 0)
            if t_norm:
                tk = (mtype, t_norm, yr)
                if tk in seen_title_keys:
                    continue
                seen_title_keys.add(tk)
            seen_ids.add(aid)
            selected.append(it)
            added += 1

    movies = [x for x in catalog_items if x.get("media_type") == "movie"]
    series = [x for x in catalog_items if x.get("media_type") == "series"]
    concerts = [x for x in catalog_items if x.get("media_type") == "concert"]

    # Featured + Top 650 jedinstvenih filmova/crtića po popularnosti
    add_unique_slice([x for x in movies if x.get("is_featured")], 80)
    add_unique_slice(movies, 650)
    # Top 250 jedinstvenih serija
    add_unique_slice(series, 250)
    # Top 250 jedinstvenih koncerata
    add_unique_slice(concerts, 250)

    return selected


def main():
    if not all([SUPABASE_URL, SUPABASE_SERVICE_KEY, R2_ENDPOINT, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY]):
        raise RuntimeError("Nedostaju SUPABASE ili R2 environment varijable!")

    print("=== [R2 MIRROR] Izvoz kataloga iz Supabasea u privatni Cloudflare R2 ===", flush=True)

    # 1. Aktivni zapisi kataloga (filmovi i koncerti bez teških polja; za serije provjeravamo episodes prije izvoza)
    base_cols = (
        "id,archive_id,tmdb_id,title,media_type,genres,release_year,rating,"
        "popularity_score,poster_url,backdrop_url,stream_url,is_featured,"
        "original_language,production_countries"
    )
    movies_and_concerts = fetch_paginated_small(
        f"catalog_items?select={base_cols}&media_type=neq.series&is_valid=eq.true&order=popularity_score.desc",
        page_size=500,
    )
    raw_series = fetch_paginated_small(
        f"catalog_items?select={base_cols},episodes&media_type=eq.series&is_valid=eq.true&order=popularity_score.desc",
        page_size=250,
    )

    tmdb_api_key = os.environ.get("TMDB_API_KEY", "").strip()
    tmdb_s1_expected_cache = {}

    def get_expected_s1_episode_count(tmdb_id):
        mid = int(tmdb_id or 0)
        if mid <= 0 or not tmdb_api_key:
            return 0
        if mid in tmdb_s1_expected_cache:
            return tmdb_s1_expected_cache[mid]
        try:
            r_tv = requests.get(
                f"https://api.themoviedb.org/3/tv/{mid}/season/1",
                params={"api_key": tmdb_api_key, "language": "en-US"},
                timeout=(3, 6),
            )
            if r_tv.status_code == 200:
                eps_meta = (r_tv.json() or {}).get("episodes") or []
                cnt = len([e for e in eps_meta if int(e.get("episode_number") or 0) >= 1])
                tmdb_s1_expected_cache[mid] = cnt
                return cnt
        except Exception:
            pass
        tmdb_s1_expected_cache[mid] = 0
        return 0

    valid_series = []
    skipped_empty_series = 0
    for s_item in raw_series:
        eps = s_item.pop("episodes", None)
        s_url = str(s_item.get("stream_url") or "").strip()
        if not s_url.startswith("http") or not isinstance(eps, list) or len(eps) == 0:
            skipped_empty_series += 1
            continue
        s1_ep_nums = sorted({
            int(e.get("episode") or 0)
            for e in eps
            if isinstance(e, dict)
            and int(e.get("season") or 0) == 1
            and int(e.get("episode") or 0) >= 1
            and str(e.get("url") or "").startswith("http")
        })
        if not s1_ep_nums:
            skipped_empty_series += 1
            continue

        expected_s1 = get_expected_s1_episode_count(s_item.get("tmdb_id"))
        if expected_s1 > 0:
            min_required = (expected_s1 - 1) if expected_s1 >= 18 else expected_s1
            if len(s1_ep_nums) < min_required:
                skipped_empty_series += 1
                continue
        else:
            # Bez TMDB ključa: zahtijevaj kontinuitet od 1. epizode bez rupa (1..max)
            max_e = s1_ep_nums[-1]
            if s1_ep_nums[0] != 1 or len(s1_ep_nums) < max_e:
                skipped_empty_series += 1
                continue

        valid_series.append(s_item)

    if skipped_empty_series > 0:
        print(f"  ⚠ Preskočeno {skipped_empty_series} serija bez valjanih epizoda u Sezoni 1 (zaštita R2 mirrora).", flush=True)

    catalog_items = movies_and_concerts + valid_series
    catalog_items.sort(key=lambda x: float(x.get("popularity_score") or 0.0), reverse=True)

    # Ukloni backdrop_url sa stavki koje nisu featured (štedi ~2.2 MB JSON-a na Fire TV Sticku)
    for item in catalog_items:
        if not item.get("is_featured"):
            item["backdrop_url"] = ""

    print(f"  ✓ Dohvaćeno {len(catalog_items)} aktivnih stavki kataloga.", flush=True)

    # 2. Autori i franšize
    authors = fetch_paginated_small("authors?select=*&order=sort_order.asc", page_size=500)
    author_movies = fetch_paginated_small("author_movies?select=*&order=release_year.desc", page_size=500)
    franchises = fetch_paginated_small("franchises?select=*&order=sort_order.asc", page_size=500)
    franchise_movies = fetch_paginated_small("franchise_movies?select=*&order=chronological_order.asc", page_size=500)

    # Provjera je li se katalog u Supabaseu promijenio od zadnjeg R2 izvoza (bez volatile timestampa)
    fingerprint_obj = {
        "catalog_items": catalog_items,
        "authors": authors,
        "author_movies": author_movies,
        "franchises": franchises,
        "franchise_movies": franchise_movies,
    }
    fingerprint_bytes = json.dumps(fingerprint_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    current_sha256 = hashlib.sha256(fingerprint_bytes).hexdigest()
    force_export = "--force" in os.sys.argv if hasattr(os, "sys") else False
    if not force_export:
        last_sha256 = load_last_r2_export_hash()
        if last_sha256 and last_sha256 == current_sha256:
            print(
                f"=== [R2 MIRROR] Katalog u Supabaseu je nepromijenjen ({len(catalog_items)} stavki, sha256={current_sha256[:12]}) — "
                f"preskačem nepotreban upload na Cloudflare R2! ===",
                flush=True,
            )
            return

    gen_ts = int(time.time())

    # Puni paket
    full_payload = {
        "generated_at": gen_ts,
        "catalog_items": catalog_items,
        "authors": authors,
        "author_movies": author_movies,
        "franchises": franchises,
        "franchise_movies": franchise_movies,
    }
    raw_json = json.dumps(full_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    gz_json = gzip.compress(raw_json, compresslevel=6)

    # Lagani Home paket za instantno pokretanje na Fire TV Sticku (cold start <2s)
    home_items = build_home_lite_items(catalog_items)
    home_payload = {
        "generated_at": gen_ts,
        "is_home_lite": True,
        "catalog_items": home_items,
        "authors": authors,
        "franchises": franchises,
    }
    home_raw = json.dumps(home_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    home_gz = gzip.compress(home_raw, compresslevel=6)

    print(
        f"  ✓ Puni JSON: {len(raw_json) / 1024:.1f} KB (GZIP: {len(gz_json) / 1024:.1f} KB) | "
        f"Home Lite ({len(home_items)} stavki): {len(home_raw) / 1024:.1f} KB (GZIP: {len(home_gz) / 1024:.1f} KB)",
        flush=True,
    )

    s3 = boto3.client(
        "s3",
        endpoint_url=R2_ENDPOINT,
        aws_access_key_id=R2_ACCESS_KEY_ID,
        aws_secret_access_key=R2_SECRET_ACCESS_KEY,
        config=Config(signature_version="s3v4"),
        region_name="auto",
    )

    s3.put_object(
        Bucket=R2_BUCKET_NAME,
        Key="catalog.json",
        Body=raw_json,
        ContentType="application/json; charset=utf-8",
        CacheControl="public, max-age=120",
    )
    s3.put_object(
        Bucket=R2_BUCKET_NAME,
        Key="catalog.json.gz",
        Body=gz_json,
        ContentType="application/json; charset=utf-8",
        ContentEncoding="gzip",
        CacheControl="public, max-age=120",
    )
    s3.put_object(
        Bucket=R2_BUCKET_NAME,
        Key="catalog_home.json.gz",
        Body=home_gz,
        ContentType="application/json; charset=utf-8",
        ContentEncoding="gzip",
        CacheControl="public, max-age=120",
    )
    save_last_r2_export_hash(current_sha256, len(catalog_items))
    print("=== [R2 MIRROR] Uspješno objavljeno (catalog.json.gz + catalog_home.json.gz) na Cloudflare R2! ===", flush=True)


if __name__ == "__main__":
    main()
