import os
import time
import requests

OLD_URL = os.environ["OLD_SUPABASE_URL"].rstrip("/")
OLD_KEY = os.environ["OLD_SUPABASE_KEY"]
NEW_URL = os.environ["NEW_SUPABASE_URL"].rstrip("/")
NEW_KEY = os.environ["NEW_SUPABASE_KEY"]

BATCH_SIZE = 500

TABLES = [
    "authors",
    "franchises",
    "trusted_uploaders",
    "author_movies",
    "franchise_movies",
    "catalog_items",
]

def fetch_batch(table: str, start: int, end: int):
    url = f"{OLD_URL}/rest/v1/{table}?select=*&order=id.asc"
    headers = {
        "apikey": OLD_KEY,
        "Authorization": f"Bearer {OLD_KEY}",
        "Range": f"{start}-{end}",
        "Range-Unit": "items",
    }
    for attempt in range(1, 8):
        try:
            r = requests.get(url, headers=headers, timeout=45)
            if r.status_code in (200, 206):
                return r.json()
            print(f"  [WARN] {table} ({start}-{end}) status {r.status_code}, pokušaj {attempt}/7...")
        except Exception as e:
            print(f"  [WARN] {table} ({start}-{end}) greška: {e}, pokušaj {attempt}/7...")
        time.sleep(min(2 * attempt, 15))
    raise RuntimeError(f"Neuspješno čitanje {table} ({start}-{end}) nakon 7 pokušaja.")

def upsert_batch(table: str, rows: list):
    if not rows:
        return
    url = f"{NEW_URL}/rest/v1/{table}?on_conflict=id"
    headers = {
        "apikey": NEW_KEY,
        "Authorization": f"Bearer {NEW_KEY}",
        "Content-Type": "application/json",
        "Prefer": "resolution=merge-duplicates,return=minimal",
    }
    for attempt in range(1, 6):
        try:
            r = requests.post(url, headers=headers, json=rows, timeout=45)
            if r.status_code in (200, 201, 204):
                return
            print(f"  [WARN] Upsert {table} status {r.status_code}: {r.text[:200]}")
        except Exception as e:
            print(f"  [WARN] Upsert {table} greška: {e}")
        time.sleep(2 * attempt)
    raise RuntimeError(f"Neuspješan upis u novi Supabase za tablicu {table}.")

def migrate_table(table: str):
    print(f"\n=== Migracija tablice: {table} ===")
    offset = 0
    total = 0
    while True:
        rows = fetch_batch(table, offset, offset + BATCH_SIZE - 1)
        if not rows:
            break
        upsert_batch(table, rows)
        total += len(rows)
        if total % 5000 == 0 or len(rows) < BATCH_SIZE:
            print(f"  ✓ {table}: prebačeno {total} redaka...")
        if len(rows) < BATCH_SIZE:
            break
        offset += BATCH_SIZE
        time.sleep(0.25)
    print(f"=== Završeno {table}: ukupno {total} redaka ===")

if __name__ == "__main__":
    for tbl in TABLES:
        migrate_table(tbl)
    print("\nSVE TABLICE SU USPJEŠNO PREBAČENE!")
