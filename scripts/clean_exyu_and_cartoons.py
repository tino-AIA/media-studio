import os
import re
import sys
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sync_common import (
    EX_YU_KEYWORDS,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    supabase_patch_row,
)

FALSE_POSITIVE_EXYU_RE = re.compile(
    r"(?i)(?:odred\s+otpisanih|suicide\s+squad|kralj\s+arthur|king\s+arthur|\banna\s*\(|vrisak\s*2|scream\s*2|red\s+tails|\blockout\b|iza\s+neprijateljskih\s+linija|behind\s+enemy\s+lines|fritz\s+lang|\bm\s*-\s*potraga|\bm\s*\(1931\)|underworld)"
)

FEATURE_EXYU_ANIM_RE = re.compile(
    r"(?i)(?:čudesna\s+šuma|cudesna\s+suma|čarobnjakov\s+šešir|carobnjakov\s+sesir|šegrt\s+hlapić|segrt\s+hlapic|cvrčak\s+i\s+mravica|cvrcak\s+i\s+mravica)"
)


def clean_exyu_and_cartoons_in_db():
    print("=== [EX-YU ČIŠĆENJE] Uklanjanje lažnih Ex-Yu oznaka i razdvajanje dugometražnih crtića od serija ===", flush=True)
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
    }
    offset = 0
    page_size = 1000
    fixed_false_exyu = 0
    promoted_exyu = 0
    moved_short_cartoons = 0

    while True:
        h = dict(headers)
        h["Range"] = f"{offset}-{offset + page_size - 1}"
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,title,archive_id,media_type,genres,tmdb_runtime,archive_runtime,episodes,is_valid&is_valid=eq.true&order=id.asc",
            headers=h,
            timeout=(5, 20),
        )
        if r.status_code not in (200, 206):
            break
        batch = r.json() or []
        if not batch:
            break

        for row in batch:
            title = row.get("title") or ""
            aid = row.get("archive_id") or ""
            mtype = row.get("media_type") or "movie"
            genres = list(row.get("genres") or [])
            g_low = {str(g).lower() for g in genres}
            blob = f"{title} {aid}".lower()
            rt = int(row.get("tmdb_runtime") or 0) or int(row.get("archive_runtime") or 0)
            eps = row.get("episodes") or []

            # 1) Makni lažne "Ex-Yu filmovi" / "Ex-Yu klasici" oznake sa stranih filmova
            if g_low & {"ex-yu filmovi", "ex-yu klasici"}:
                is_fp = bool(FALSE_POSITIVE_EXYU_RE.search(blob))
                is_real = any(kw in blob for kw in EX_YU_KEYWORDS)
                if is_fp or not is_real:
                    new_g = [g for g in genres if str(g).lower() not in {"ex-yu filmovi", "ex-yu klasici"}]
                    if not new_g:
                        new_g = ["Drama"]
                    supabase_patch_row("catalog_items", row["id"], {"genres": new_g})
                    fixed_false_exyu += 1
                    print(f"  🧹 - [Uklonjen lažni Ex-Yu] {title} -> {new_g}", flush=True)
                    continue

            # 2) Dodaj "Ex-Yu filmovi" pravim Ex-Yu igranim filmovima koji ga još nemaju
            if mtype == "movie" and not (g_low & {"ex-yu filmovi", "ex-yu klasici", "animirani klasici", "ex-yu crtići"}):
                if not FALSE_POSITIVE_EXYU_RE.search(blob) and any(kw in blob for kw in EX_YU_KEYWORDS):
                    new_g = ["Ex-Yu filmovi"] + genres[:2]
                    supabase_patch_row("catalog_items", row["id"], {"genres": new_g})
                    promoted_exyu += 1
                    print(f"  🎬 + [Ex-Yu filmovi] {title} -> {new_g}", flush=True)

            # 3) Ex-Yu crtići: samo dugometražni (>=55 min); kratki serijali idu u Animirane serije / Klasični crtići
            if "ex-yu crtići" in g_low:
                is_feature = bool(FEATURE_EXYU_ANIM_RE.search(blob)) and (rt == 0 or rt >= 55)
                if not is_feature:
                    if mtype == "series" or len(eps) >= 2:
                        supabase_patch_row("catalog_items", row["id"], {"media_type": "series", "genres": ["Animirane serije"]})
                    else:
                        new_g = [g for g in genres if str(g).lower() != "ex-yu crtići"]
                        if "Klasični crtići" not in new_g:
                            new_g.append("Klasični crtići")
                        supabase_patch_row("catalog_items", row["id"], {"genres": new_g})
                    moved_short_cartoons += 1
                    print(f"  🎨 ↻ [Premješten kratki crtić iz Ex-Yu crtići] {title}", flush=True)
            elif mtype == "movie" and FEATURE_EXYU_ANIM_RE.search(blob) and (rt == 0 or rt >= 55):
                if "ex-yu crtići" not in g_low:
                    supabase_patch_row("catalog_items", row["id"], {"genres": ["Animirani klasici", "Ex-Yu crtići"]})
                    promoted_exyu += 1
                    print(f"  🎨 + [Ex-Yu dugometražni crtić] {title}", flush=True)

        if len(batch) < page_size:
            break
        offset += page_size

    print(
        f"=== Gotovo! Očišćeno lažnih Ex-Yu: {fixed_false_exyu} | Označeno pravih Ex-Yu: {promoted_exyu} | Premješteno kratkih crtića: {moved_short_cartoons}. ===",
        flush=True,
    )


if __name__ == "__main__":
    clean_exyu_and_cartoons_in_db()
