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

# Isključivo pravi Walt Disney i Pixar studiji (bez Studio Ghibli, Blue Sky, 20th Century Fox, Touchstone)
STRICT_DISNEY_PIXAR_RE = re.compile(
    r"(?i)(?:walt\s+disney\s+pictures|walt\s+disney\s+animation|walt\s+disney\s+feature\s+animation|"
    r"walt\s+disney\s+productions|pixar|disneytoon|disney\s+television\s+animation|disney\s+channel)"
)

NON_DISNEY_STUDIO_OVERRIDE_RE = re.compile(
    r"(?i)(?:studio\s+ghibli|blue\s+sky\s+studios|20th\s+century\s+(?:fox|studios)\s+animation|"
    r"dreamworks|illumination|aardman|laika|cartoon\s+saloon|sony\s+pictures\s+animation|warner\s+bros)"
)

DISNEY_SHORT_CHAR_RE = re.compile(
    r"(?i)(?:\b(?:walt\s+disney|mickey\s+mouse|donald\s+duck|goofy|pluto|"
    r"silly\s+symphon\w*|steamboat\s+willie|oswald\s+the\s+lucky\s+rabbit|"
    r"chip\s*(?:and|'n'?)\s*dale|scrooge\s+mcduck|minnie\s+mouse|daisy\s+duck|winnie\s+the\s+pooh)\b)"
)

# Dječji, lutkarski i odrasli animirani naslovi koji nemaju TMDB žanr 16 (Animation), ali pripadaju pod Animirani filmovi
KIDS_PUPPET_OR_ANIM_RE = re.compile(
    r"(?i)(?:\b(?:barney(?:'s)?|sesame[\s._-]*street|ulica[\s._-]*sezam|elmo(?:'s)?|"
    r"thomas[\s._-]*(?:&|and)[\s._-]*friends|the[\s._-]*wiggles|peppa[\s._-]*pig|paw[\s._-]*patrol|"
    r"bob[\s._-]*the[\s._-]*builder|teletubbies|blue'?s[\s._-]*clues|baby[\s._-]*einstein|"
    r"veggietales|caillou|my[\s._-]*little[\s._-]*pony|muppet\w*|fraggle[\s._-]*rock|"
    r"bear[\s._-]*in[\s._-]*the[\s._-]*big[\s._-]*blue[\s._-]*house)\b)"
)

HEAVY_METAL_ANIM_RE = re.compile(r"(?i)^heavy\s+metal(?:\s*2000)?\b")

# Precizan regex samo za komentare, recenzije, predavanja, trailere i lažne zapise
COMMENTARY_OR_JUNK_RE = re.compile(
    r"(?i)(?:roosterteeth-\d+|"
    r"^20\d{2}[-_]\d{2}[-_]\d{2}[\s._-]+|"
    r"\b(?:review|reaction|commentary|watch[\s._-]*along|breakdown|explained|analysis|podcast|interview|trailer|teaser|"
    r"soultrain|lecture|on[\s._-]*ice|dvd[\s._-]*rom|black_neon)\b)"
)


def is_true_disney_or_pixar_company(companies):
    if not companies:
        return False
    blob = " | ".join(str(c) for c in companies if c)
    if NON_DISNEY_STUDIO_OVERRIDE_RE.search(blob):
        return False
    return bool(STRICT_DISNEY_PIXAR_RE.search(blob))


def fetch_tv_details(tmdb_id):
    if not tmdb_id:
        return None
    return safe_get(
        f"{TMDB_BASE}/tv/{tmdb_id}",
        {"api_key": TMDB_API_KEY, "language": "hr-HR"},
    )


def restore_accidentally_disabled_movies(all_movie_rows):
    """Vraća prave filmove (npr. Pjesma mora, Barbie i čarolija Pegaza) koje je prošli regex slučajno ugasio."""
    restored = 0
    for r in all_movie_rows:
        if r.get("is_valid", True):
            continue
        aid = str(r.get("archive_id") or "")
        s_url = str(r.get("stream_url") or "")
        mid = int(r.get("tmdb_id") or 0)
        g_low = {str(g).lower() for g in (r.get("genres") or [])}
        if mid <= 0 or not s_url.startswith("http"):
            continue
        if not (g_low & {"animirani klasici", "animirani filmovi", "disney i pixar klasici", "klasični crtići"}):
            continue
        if not COMMENTARY_OR_JUNK_RE.search(f"{aid} {s_url}"):
            supabase_patch_row("catalog_items", r["id"], {"is_valid": True})
            r["is_valid"] = True
            restored += 1
            print(f"  ♻ [VRAĆEN FILM] {r.get('title')} [{aid}]", flush=True)
    if restored:
        print(f"  Ukupno vraćeno {restored} greškom ugašenih animiranih filmova.", flush=True)


def run_disney_and_animation_audit():
    start_ts = time.monotonic()
    print("=== [DISNEY & PIXAR + ANIMIRANI AUDIT v3] Precizno razdvajanje Disney/Pixar, Ghibli/Fox i dječjih/lutkarskih ===", flush=True)

    _, _, _, all_movie_rows = fetch_existing_catalog_state("movie")
    _, _, _, all_series_rows = fetch_existing_catalog_state("series")

    restore_accidentally_disabled_movies(all_movie_rows)

    # 1. Vrati sve Barney / Sesame Street / Elmo / Thomas / Wiggles / Bob the Builder / Heavy Metal naslove
    #    koji su ranije prebačeni u Drama ili Koncerti natrag u Animirani filmovi
    restored_puppet_cnt = 0
    for r in all_movie_rows:
        if not r.get("is_valid", True):
            continue
        t_str = str(r.get("title") or "").strip()
        aid_str = str(r.get("archive_id") or "")
        g_low = {str(g).lower() for g in (r.get("genres") or [])}
        is_puppet_or_hm = bool(
            KIDS_PUPPET_OR_ANIM_RE.search(f"{t_str} {aid_str}")
            or (HEAVY_METAL_ANIM_RE.match(t_str) and not re.search(r"(?i)\b(?:live|concert|festival|tour)\b", f"{t_str} {aid_str}"))
        )
        if is_puppet_or_hm and "animirani klasici" not in g_low:
            supabase_patch_row("catalog_items", r["id"], {"genres": ["Animirani klasici", "Animirani filmovi"]})
            r["genres"] = ["Animirani klasici", "Animirani filmovi"]
            restored_puppet_cnt += 1
            print(f"  🧸 [VRAĆENO U ANIMIRANE/DJEČJE] {t_str} -> ['Animirani klasici', 'Animirani filmovi']", flush=True)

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

    print(f"  Pronađeno {len(disney_tagged_rows)} aktivnih zapisa s oznakom 'Disney i Pixar klasici'.", flush=True)

    stats = {
        "kept_disney_pixar": 0,
        "moved_to_general_anim": 0,
        "moved_to_live_action": 0,
        "disabled_commentary_or_junk": 0,
        "retagged_missing_disney": 0,
        "restored_puppet_or_hm": restored_puppet_cnt,
    }

    def inspect_disney_row(r):
        row_id = r["id"]
        aid = str(r.get("archive_id") or "")
        s_url = str(r.get("stream_url") or "")
        title = str(r.get("title") or "")
        mid = int(r.get("tmdb_id") or 0)
        rel_year = int(r.get("release_year") or 0)
        fn_url = unquote(s_url.split("/")[-1]) if "/" in s_url else aid

        if COMMENTARY_OR_JUNK_RE.search(f"{aid} {fn_url}"):
            supabase_patch_row("catalog_items", row_id, {"is_valid": False})
            with mem_lock:
                stats["disabled_commentary_or_junk"] += 1
            print(f"  ✕ [UGAŠEN KOMENTAR/LAŽNJAK] {title} [{aid}] -> {fn_url}", flush=True)
            return

        if mid <= 0:
            if DISNEY_SHORT_CHAR_RE.search(f"{title} {aid}"):
                supabase_patch_row("catalog_items", row_id, {"genres": ["Animirani klasici", "Klasični crtići", "Disney kratki crtići"]})
            else:
                supabase_patch_row("catalog_items", row_id, {"genres": ["Animirani klasici", "Animirani filmovi"]})
            with mem_lock:
                stats["moved_to_general_anim"] += 1
            return

        details = get_tmdb_movie_details(mid)
        if not details:
            return

        g_ids = set(details.get("genre_ids") or [])
        companies = details.get("companies") or []
        hr_title = details.get("hr_title") or title
        orig_title = details.get("orig_title") or title
        yr = extract_year_from_text(details.get("release_date") or "") or rel_year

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
            print(f"  🎬 [IZBAČEN IGRANI FILM IZ CRTIĆA] {hr_title} ({yr}) -> {new_genres}", flush=True)
            return

        if is_true_disney_or_pixar_company(companies):
            with mem_lock:
                stats["kept_disney_pixar"] += 1
        else:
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
        for f in as_completed([pool.submit(inspect_disney_row, r) for r in disney_tagged_rows]):
            try:
                f.result()
            except Exception:
                pass

    def inspect_other_anim_row(r):
        row_id = r["id"]
        aid = str(r.get("archive_id") or "")
        s_url = str(r.get("stream_url") or "")
        title = str(r.get("title") or "")
        mid = int(r.get("tmdb_id") or 0)
        rel_year = int(r.get("release_year") or 0)
        fn_url = unquote(s_url.split("/")[-1]) if "/" in s_url else aid

        if COMMENTARY_OR_JUNK_RE.search(f"{aid} {fn_url}"):
            supabase_patch_row("catalog_items", row_id, {"is_valid": False})
            with mem_lock:
                stats["disabled_commentary_or_junk"] += 1
            print(f"  ✕ [UGAŠEN KOMENTAR/LAŽNJAK] {title} [{aid}]", flush=True)
            return

        # Dječji/lutkarski naslovi (Sesame Street, Barney, Elmo...) i Heavy Metal uvijek ostaju pod Animirani filmovi
        if KIDS_PUPPET_OR_ANIM_RE.search(f"{title} {aid}") or HEAVY_METAL_ANIM_RE.match(title.strip()):
            cur_g = [str(g) for g in (r.get("genres") or [])]
            if cur_g != ["Animirani klasici", "Animirani filmovi"]:
                supabase_patch_row("catalog_items", row_id, {"genres": ["Animirani klasici", "Animirani filmovi"]})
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
        for f in as_completed([pool.submit(inspect_other_anim_row, r) for r in other_anim_rows]):
            try:
                f.result()
            except Exception:
                pass

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [DISNEY & PIXAR + ANIMIRANI AUDIT v3] Završeno za {elapsed:.1f} min! "
        f"Zadržano Disney/Pixar: {stats['kept_disney_pixar']} | "
        f"Prebačeno u Animirane (Ghibli/Blue Sky): {stats['moved_to_general_anim']} | "
        f"Vraćeno dječjih/lutkarskih/Heavy Metal: {stats['restored_puppet_or_hm']} | "
        f"Izbačeno igranih: {stats['moved_to_live_action']} | "
        f"Ugašeno komentara/lažnjaka: {stats['disabled_commentary_or_junk']} | "
        f"Dodano u Disney/Pixar: {stats['retagged_missing_disney']}. ===",
        flush=True,
    )


if __name__ == "__main__":
    run_disney_and_animation_audit()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
