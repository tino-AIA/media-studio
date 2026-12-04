import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sync_common import SUPABASE_URL, SUPABASE_SERVICE_KEY, supabase_patch_row

HEADERS = {
    "apikey": SUPABASE_SERVICE_KEY,
    **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
}

session = requests.Session()
adapter = requests.adapters.HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=1)
session.mount("https://", adapter)
session.mount("http://", adapter)

lock = threading.RLock()

ARCHIVE_HEALTH_PROBES = [
    "https://archive.org/advancedsearch.php?q=identifier:prelinger&fl[]=identifier&rows=1&output=json",
    "https://archive.org/metadata/night_of_the_living_dead",
    "https://archive.org/metadata/his_girl_friday",
    "https://archive.org/metadata/plan_9_from_outer_space",
]


def verify_archive_org_healthy():
    """Provjerava na 4 neovisne točke radi li Archive.org normalno prije nego što skripta krene provjeravati streamove."""
    ok_probes = 0
    for probe_url in ARCHIVE_HEALTH_PROBES:
        for attempt in range(2):
            try:
                r = session.get(
                    probe_url,
                    headers={"User-Agent": "MediaStudioHealthCheck/1.0"},
                    timeout=(5, 10),
                )
                if r.status_code == 200 and len(r.text or "") > 20:
                    ok_probes += 1
                    break
            except Exception:
                pass
            time.sleep(1.5)
    print(
        f"  [ARCHIVE.ORG HEALTH CHECK] Uspješnih probnih upita: {ok_probes}/{len(ARCHIVE_HEALTH_PROBES)}",
        flush=True,
    )
    return ok_probes >= 3


def fetch_all_valid_items():
    rows = []
    offset = 0
    page_size = 1000
    while True:
        h = dict(HEADERS)
        h["Range"] = f"{offset}-{offset + page_size - 1}"
        r = session.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items"
            f"?select=id,archive_id,tmdb_id,title,media_type,release_year,stream_url"
            f"&is_valid=eq.true&order=release_year.desc.nullslast,id.asc",
            headers=h,
            timeout=(5, 20),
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


def check_url_alive(url, archive_id=""):
    if not url or not str(url).startswith("http"):
        return False, "EMPTY_URL"
    try:
        r = session.get(
            url,
            headers={"Range": "bytes=0-1", "User-Agent": "MediaStudioLinkCheck/1.0"},
            allow_redirects=True,
            stream=True,
            timeout=(5, 10),
        )
        status = r.status_code
        ctype = (r.headers.get("Content-Type") or "").lower()
        r.close()

        # Privremeni zastoji servera ili rate-limit -> NIKAD ne gasiti
        if status in (429, 500, 502, 503, 504):
            return True, f"TEMP_UNAVAILABLE_{status}"

        if status in (200, 206) and "text/html" not in ctype:
            return True, "OK"

        # Sumnja na mrtav link (401/403/404/410/451 ili HTML stranica umjesto videa)
        # Dodatna potvrda preko Archive.org Metadata API-ja
        base_ident = str(archive_id or "").split(",")[0].strip()
        if not base_ident and "/download/" in url:
            base_ident = url.split("/download/", 1)[1].split("/", 1)[0]

        if base_ident:
            meta_r = session.get(
                f"https://archive.org/metadata/{base_ident}",
                timeout=(5, 10),
            )
            if meta_r.status_code in (404, 410):
                return False, f"CONFIRMED_DEAD_META_{meta_r.status_code}"
            if meta_r.status_code == 200:
                meta = meta_r.json() or {}
                if not meta or meta.get("is_dark") is True:
                    return False, "CONFIRMED_DARK_ITEM"
                files = meta.get("files") or []
                if files and status in (404, 410):
                    return False, f"FILE_DELETED_{status}"

        if status in (401, 403, 404, 410, 451):
            return False, f"HTTP_{status}"
        return True, f"HTTP_{status}"
    except Exception as e:
        # Mrežni timeout -> privremeni problem, ne gasiti
        return True, f"NET_TIMEOUT_SKIP:{type(e).__name__}"


def run_dead_stream_audit():
    print("=== [PROVJERA MRTVIH LINKOVA] Pokrećem provjeru dostupnosti Archive.org servera... ===", flush=True)
    if not verify_archive_org_healthy():
        print(
            "  ⚠ [SIGURNOSNI PREKID] Archive.org je trenutno nedostupan ili usporen. "
            "Prekidam provjeru bez mijenjanja ijednog zapisa u bazi!",
            flush=True,
        )
        return

    items = fetch_all_valid_items()
    print(f"  Ukupno aktivnih stavki za provjeru: {len(items)}", flush=True)

    checked = [0]
    disabled = [0]
    temp_skipped = [0]
    consecutive_net_errors = [0]
    abort_event = threading.Event()

    def worker(row):
        if abort_event.is_set():
            return
        alive, reason = check_url_alive(
            row.get("stream_url") or "",
            row.get("archive_id") or "",
        )
        with lock:
            if abort_event.is_set():
                return
            checked[0] += 1
            if reason.startswith(("TEMP_UNAVAILABLE", "NET_TIMEOUT_SKIP")):
                temp_skipped[0] += 1
                consecutive_net_errors[0] += 1
                if consecutive_net_errors[0] >= 40:
                    abort_event.set()
                    print(
                        "  ⚠ [SIGURNOSNI PREKID] Otkriveno 40 uzastopnih mrežnih grešaka/timeouta — "
                        "Archive.org je pao usred provjere. Zaustavljam skriptu!",
                        flush=True,
                    )
                    return
            else:
                consecutive_net_errors[0] = 0

            if checked[0] % 250 == 0:
                print(
                    f"  ... Provjereno {checked[0]}/{len(items)} | "
                    f"Deaktivirano mrtvih: {disabled[0]} | Privremeno nedostupno (preskočeno): {temp_skipped[0]}",
                    flush=True,
                )
        if not alive and not abort_event.is_set():
            supabase_patch_row("catalog_items", row["id"], {"is_valid": False})
            with lock:
                disabled[0] += 1
            print(
                f"  ✕ [MRTVI LINK | {reason}] id={row['id']} | {row.get('title')} ({row.get('release_year')}) "
                f"[{row.get('archive_id')}]",
                flush=True,
            )

    with ThreadPoolExecutor(max_workers=20) as pool:
        futures = [pool.submit(worker, row) for row in items]
        for f in as_completed(futures):
            try:
                f.result()
            except Exception:
                pass

    status_tag = "SIGURNOSNO PREKINUTO" if abort_event.is_set() else "ZAVRŠENO"
    print(
        f"=== [{status_tag}] Provjereno: {checked[0]} | Ugašeno trajno mrtvih: {disabled[0]} | "
        f"Preskočeno zbog privremenog zastoja: {temp_skipped[0]} ===",
        flush=True,
    )


if __name__ == "__main__":
    run_dead_stream_audit()
