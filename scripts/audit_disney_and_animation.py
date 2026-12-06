import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import unquote

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sync_common import (
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_API_KEY,
    TMDB_BASE,
    determine_primary_genres,
    extract_year_from_text,
    fetch_existing_catalog_state,
    get_tmdb_movie_details,
    safe_get,
    supabase_patch_row,
)

mem_lock = threading.RLock()

DISNEY_PIXAR_COMPANY_RE = re.compile(
    r"(?i)(?:walt\s+disney|pixar|disneytoon|disney\s+television\s+animation|"
    r"touchstone|hollywood\s+pictures|blue\s+sky\s+studios|20th\s+century\s+(?:fox|studios)\s+animation)"
)

DISNEY_SHORT_CHAR_RE = re.compile(
    r"(?i)(?:\b(?:walt\s+disney|mickey\s+mouse|donald\s+duck|goofy|pluto|"
    r"silly\s+symphon\w*|steamboat\s+willie|oswald\s+the\s+lucky\s+rabbit|"
    r"chip\s*(?:and|'n'?)\s*dale|scrooge\s+mcduck|minnie\s+mouse|daisy\s+duck|winnie\s+the\s+pooh)\b)"
)

COMMENTARY_OR_REVIEW_RE = re.compile(
    r"(?i)(?:^20\d{2}[-_]\d{2}[-_]\d{2}[\s._-]+|"
    r"\[(?:44200|\d{4,6})\]|"
    r"\b(?:review|reaction|commentary|watch[\s._-]*along|breakdown|explained|analysis|podcast|interview|trailer|teaser)\b)"
)


def is_true_disney_or_pixar_company(companies):
    if not companies:
        return False
    blob = " | ".join(str(c) for c in companies if c)
    return bool(DISNEY_PIXAR_COMPANY_RE.search(blob))


def fetch_tv_details(tmdb_id):
    if not tmdb_id:
        return None
    return safe_get(
        f"{TMDB_BASE}/tv/{tmdb_id}",
        {"api_key": TMDB_API_KEY, "language": "hr-HR"},
    )


def run_disney_and_animation_audit():
    start_ts = time.monotonic()
    print("=== [DISNEY & PIXAR + ANIMIRANI AUDIT] Izlistavanje svih 232+ naslova i čišćenje uljeza ===", flush=True)

    _, _, _, all_movie_rows = fetch_existing_catalog_state("movie")
    _, _, _, all_series_rows = fetch_existing_catalog_state("series")

    anim_tags = {
        "disney i pixar klasici",
        "disney kratki crtići",
        "animirani klasici",
        "animirani filmovi",
        "klasični crtići",
        "ex-yu crtići",
    }

    disney_tagged_rows = []
    other_anim_rows = []
    for r in all_movie_rows:
        if not r.get("is_valid", True):
            continue
        g_low = {str(g).lower() for g in (r.get("genres") or [])}
        if "disney i pixar klasici" in g_low:
            disney_tagged_rows.append(r)
        elif g_low & anim_tags:
            other_anim_rows.append(r)

    print(f"  Pronađeno ukupno {len(disney_tagged_rows)} aktivnih zapisa s oznakom 'Disney i Pixar klasici'.", flush=True)
    print("  --- POPIS SVIH NASLOVA U 'Disney i Pixar klasici' ---", flush=True)
    for idx, r in enumerate(sorted(disney_tagged_rows, key=lambda x: str(x.get("title") or "").lower()), start=1):
        print(
            f"    {idx:3d}. {r.get('title')} ({r.get('release_year') or 'N/A'}) "
            f"[tmdb:{r.get('tmdb_id') or 0} | id:{r.get('archive_id')} | žanrovi:{r.get('genres')}]",
            flush=True,
        )

    stats = {
        "kept_disney_pixar": 0,
        "moved_to_general_anim": 0,
        "moved_to_live_action": 0,
        "disabled_commentary_or_junk": 0,
        "retagged_missing_disney": 0,
    }

    def inspect_disney_row(r):
        row_id = r["id"]
        aid = str(r.get("archive_id") or "")
        s_url = str(r.get("stream_url") or "")
        title = str(r.get("title") or "")
        mid = int(r.get("tmdb_id") or 0)
        rel_year = int(r.get("release_year") or 0)
        fn_url = unquote(s_url.split("/")[-1]) if "/" in s_url else aid

        # 1. Provjeri je li zapis komentar/recenzija/podcast (npr. "2021-06-19 Luca [44200]")
        if COMMENTARY_OR_REVIEW_RE.search(f"{aid} {fn_url}"):
            supabase_patch_row("catalog_items", row_id, {"is_valid": False})
            with mem_lock:
                stats["disabled_commentary_or_junk"] += 1
            print(f"  ✕ [UGAŠEN KOMENTAR/RECENZIJA] {title} [{aid}] -> {fn_url}", flush=True)
            return

        if mid <= 0:
            if DISNEY_SHORT_CHAR_RE.search(f"{title} {aid}"):
                supabase_patch_row("catalog_items", row_id, {"genres": ["Animirani klasici", "Klasični crtići", "Disney kratki crtići"]})
                with mem_lock:
                    stats["moved_to_general_anim"] += 1
                print(f"  ↻ [PREBAČENO U DISNEY KRATKE CRTIĆE] {title} [{aid}]", flush=True)
            else:
                supabase_patch_row("catalog_items", row_id, {"genres": ["Animirani klasici", "Animirani filmovi"]})
                with mem_lock:
                    stats["moved_to_general_anim"] += 1
                print(f"  ↻ [PREBAČENO U ANIMIRANE FILMOVE (bez TMDB-a)] {title} [{aid}]", flush=True)
            return

        details = get_tmdb_movie_details(mid)
        if not details:
            return

        g_ids = set(details.get("genre_ids") or [])
        companies = details.get("companies") or []
        hr_title = details.get("hr_title") or title
        orig_title = details.get("orig_title") or title
        yr = extract_year_from_text(details.get("release_date") or "") or rel_year

        # 2. Ako film NIJE animirani (npr. igrani Disney Channel mjuzikl Lemonade Mouth ili triler Pi)
        if 16 not in g_ids:
            new_genres = determine_primary_genres(
                details["genre_ids"],
                companies,
                orig_title,
                hr_title,
                details.get("overview_hr") or "",
                None,
                orig_lang=details.get("original_language", ""),
                countries=details.get("countries"),
                rel_year=yr,
                vote_average=details.get("vote_average", 0.0),
                has_backdrop=bool(details.get("backdrop_path")),
            )[:3]
            if not new_genres or any("animiran" in g.lower() or "disney" in g.lower() for g in new_genres):
                new_genres = ["Drama"]
            supabase_patch_row("catalog_items", row_id, {"genres": new_genres})
            with mem_lock:
                stats["moved_to_live_action"] += 1
            print(f"  🎬 [IZBAČEN IGRANI FILM IZ CRTIĆA] {hr_title} ({yr}) [tmdb:{mid}] -> {new_genres}", flush=True)
            return

        # 3. Animirani film — provjeri pripada li stvarno Walt Disney / Pixar studijima
        if is_true_disney_or_pixar_company(companies):
            with mem_lock:
                stats["kept_disney_pixar"] += 1
        else:
            # Studio Ghibli (Chihiro, Pokretni dvorac, Kaguya, Marnie...), It's Such a Beautiful Day itd.
            supabase_patch_row("catalog_items", row_id, {"genres": ["Animirani klasici", "Animirani filmovi"]})
            with mem_lock:
                stats["moved_to_general_anim"] += 1
            comp_str = ", ".join(companies[:3]) if companies else "nepoznat studio"
            print(
                f"  🎨 [PREBAČENO U ANIMIRANE FILMOVE] {hr_title} ({yr}) "
                f"[studio: {comp_str}] -> ['Animirani klasici', 'Animirani filmovi']",
                flush=True,
            )

    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(inspect_disney_row, r) for r in disney_tagged_rows]
        for f in as_completed(futures):
            try:
                f.result()
            except Exception:
                pass

    # 4. Provjeri i ostale animirane filmove (da nije zalutao neki igrani film poput Pi, te da pravi Disney/Pixar filmovi dobiju oznaku)
    def inspect_other_anim_row(r):
        row_id = r["id"]
        aid = str(r.get("archive_id") or "")
        s_url = str(r.get("stream_url") or "")
        title = str(r.get("title") or "")
        mid = int(r.get("tmdb_id") or 0)
        rel_year = int(r.get("release_year") or 0)
        fn_url = unquote(s_url.split("/")[-1]) if "/" in s_url else aid

        if COMMENTARY_OR_REVIEW_RE.search(f"{aid} {fn_url}"):
            supabase_patch_row("catalog_items", row_id, {"is_valid": False})
            with mem_lock:
                stats["disabled_commentary_or_junk"] += 1
            print(f"  ✕ [UGAŠEN KOMENTAR/RECENZIJA] {title} [{aid}]", flush=True)
            return

        if mid <= 0:
            return
        details = get_tmdb_movie_details(mid)
        if not details:
            return
        g_ids = set(details.get("genre_ids") or [])
        companies = details.get("companies") or []
        yr = extract_year_from_text(details.get("release_date") or "") or rel_year

        if 16 not in g_ids:
            new_genres = determine_primary_genres(
                details["genre_ids"],
                companies,
                details.get("orig_title") or title,
                details.get("hr_title") or title,
                details.get("overview_hr") or "",
                None,
                orig_lang=details.get("original_language", ""),
                countries=details.get("countries"),
                rel_year=yr,
                vote_average=details.get("vote_average", 0.0),
                has_backdrop=bool(details.get("backdrop_path")),
            )[:3]
            if not new_genres or any("animiran" in g.lower() or "disney" in g.lower() for g in new_genres):
                new_genres = ["Drama"]
            supabase_patch_row("catalog_items", row_id, {"genres": new_genres})
            with mem_lock:
                stats["moved_to_live_action"] += 1
            print(f"  🎬 [IZBAČEN IGRANI FILM IZ ANIMIRANIH] {details.get('hr_title') or title} ({yr}) -> {new_genres}", flush=True)
        elif is_true_disney_or_pixar_company(companies):
            cur_g = [str(g) for g in (r.get("genres") or [])]
            if "Disney i Pixar klasici" not in cur_g and "Disney kratki crtići" not in cur_g:
                supabase_patch_row("catalog_items", row_id, {"genres": ["Animirani klasici", "Disney i Pixar klasici"]})
                with mem_lock:
                    stats["retagged_missing_disney"] += 1
                print(f"  ✨ [DODANO U DISNEY I PIXAR KLASIKE] {details.get('hr_title') or title} ({yr})", flush=True)

    with ThreadPoolExecutor(max_workers=10) as pool:
        futures2 = [pool.submit(inspect_other_anim_row, r) for r in other_anim_rows]
        for f in as_completed(futures2):
            try:
                f.result()
            except Exception:
                pass

    # 5. Provjeri i animirane serije da među njima nije neka igrana serija
    for sr in all_series_rows:
        if not sr.get("is_valid", True):
            continue
        g_low = {str(g).lower() for g in (sr.get("genres") or [])}
        if "animirane serije" not in g_low:
            continue
        tv_id = int(sr.get("tmdb_id") or 0)
        if tv_id <= 0:
            continue
        tv_det = fetch_tv_details(tv_id)
        if not tv_det:
            continue
        tv_gids = {g.get("id") for g in (tv_det.get("genres") or []) if g.get("id")}
        if 16 not in tv_gids:
            supabase_patch_row("catalog_items", sr["id"], {"genres": ["Dramske i obiteljske serije"]})
            print(f"  📺 [IZBAČENA IGRANA SERIJA IZ ANIMIRANIH SERIJA] {sr.get('title')} [tv:{tv_id}]", flush=True)

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [DISNEY & PIXAR + ANIMIRANI AUDIT] Završeno za {elapsed:.1f} min! "
        f"Zadržano Disney/Pixar: {stats['kept_disney_pixar']} | "
        f"Prebačeno u Animirane filmove (Ghibli/ostali): {stats['moved_to_general_anim']} | "
        f"Izbačeno igranih (Lemonade Mouth, Pi...): {stats['moved_to_live_action']} | "
        f"Ugašeno komentara/recenzija (Luca komentar...): {stats['disabled_commentary_or_junk']} | "
        f"Dodano u Disney/Pixar: {stats['retagged_missing_disney']}. ===",
        flush=True,
    )


if __name__ == "__main__":
    run_disney_and_animation_audit()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
