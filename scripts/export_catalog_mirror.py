import gzip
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


def fetch_paginated_small(endpoint_with_query, page_size=250):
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


def main():
    if not all([SUPABASE_URL, SUPABASE_SERVICE_KEY, R2_ENDPOINT, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY]):
        raise RuntimeError("Nedostaju SUPABASE ili R2 environment varijable!")

    print("=== [R2 MIRROR] Izvoz kataloga iz Supabasea u privatni Cloudflare R2 ===", flush=True)

    # 1. Aktivni zapisi kataloga (lagana verzija bez teškog description_hr i episodes koje se učitavaju po potrebi)
    catalog_cols = (
        "id,archive_id,tmdb_id,title,media_type,genres,release_year,rating,"
        "popularity_score,poster_url,backdrop_url,stream_url,is_featured,"
        "original_language,production_countries"
    )
    catalog_items = fetch_paginated_small(
        f"catalog_items?select={catalog_cols}&is_valid=eq.true&order=popularity_score.desc",
        page_size=250,
    )
    print(f"  ✓ Dohvaćeno {len(catalog_items)} aktivnih stavki kataloga.", flush=True)

    # 2. Autori i franšize
    authors = fetch_paginated_small("authors?select=*&order=sort_order.asc", page_size=250)
    author_movies = fetch_paginated_small("author_movies?select=*&order=release_year.desc", page_size=250)
    franchises = fetch_paginated_small("franchises?select=*&order=sort_order.asc", page_size=250)
    franchise_movies = fetch_paginated_small("franchise_movies?select=*&order=chronological_order.asc", page_size=250)

    payload = {
        "generated_at": int(time.time()),
        "catalog_items": catalog_items,
        "authors": authors,
        "author_movies": author_movies,
        "franchises": franchises,
        "franchise_movies": franchise_movies,
    }

    raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    gz_json = gzip.compress(raw_json, compresslevel=6)

    print(
        f"  ✓ Veličina JSON-a: {len(raw_json) / 1024:.1f} KB | GZIP: {len(gz_json) / 1024:.1f} KB",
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
    )
    s3.put_object(
        Bucket=R2_BUCKET_NAME,
        Key="catalog.json.gz",
        Body=gz_json,
        ContentType="application/json; charset=utf-8",
        ContentEncoding="gzip",
    )
    print("=== [R2 MIRROR] Uspješno objavljeno na Cloudflare R2! ===", flush=True)


if __name__ == "__main__":
    main()
