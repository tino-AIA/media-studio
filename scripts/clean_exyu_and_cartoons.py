import os
import re
import sys
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sync_common import (
    EX_YU_KEYWORDS,
    EX_YU_LANGUAGES,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_API_KEY,
    TMDB_BASE,
    supabase_patch_row,
)

FALSE_POSITIVE_EXYU_RE = re.compile(
    r"(?i)(?:odred\s+otpisanih|suicide\s+squad|kralj\s+arthur|king\s+arthur|\banna\s*\(|vrisak\s*2|scream\s*2|red\s+tails|\blockout\b|iza\s+neprijateljskih\s+linija|behind\s+enemy\s+lines|fritz\s+lang|\bm\s*-\s*potraga|\bm\s*\(1931\)|underworld|august\s+underground|underground:\s*the\s+julian|dirty\s+dozen|american\s+scumbags|tempi\s+di\s+guerra|visions\s+of\s+europe|graveyard\s+shift|i\s+brod\s+dalje\s+plovi|transylvania\s+6-5000|zlato\s+za\s+odvažne|kelly'?s\s+heroes|tin\s+drum|limeni\s+bubanj|mrtvi\s+su\s+živi|avenger|leon\s+profesionalac|l[eé]on:?\s+the\s+professional|pod\s+zelenim\s+zastavama|under\s+ten\s+flags)"
)

EXTRA_REAL_EXYU_TITLES_RE = re.compile(
    r"(?i)(?:^|\b)(?:walter\s+brani\s+sarajevo|valter\s+brani\s+sarajevo|dom\s+za\s+vješanje|dom\s+za\s+vešanje|pad\s+italije|maršal|rane|grbavica|leptirica|kekec|deveti\s+krug|murina|dara\s+iz\s+jasenovca|zimovanje\s+u\s+jakobsfeldu|kako\s+sam\s+sistematski\s+uništen\s+od\s+idiota|prije\s+kiše|četverored|sonja\s+i\s+bik|klip\b|nevjeste\s+dolaze|neka\s+čudna\s+zemlja|1\s+na\s+1|oslobođenje\s+skoplja|punk\s+nije\s+mrtav|štićenik|elegija\s+lovora|yumex|jugoslovanska\s+mehika|na\s+drugi\s+strani\s+reke|zradirani|dan\s+više)(?:$|\b)"
)

FEATURE_EXYU_ANIM_RE = re.compile(
    r"(?i)(?:čudesna\s+šuma|cudesna\s+suma|čarobnjakov\s+šešir|carobnjakov\s+sesir|čudnovate\s+zgode\s+šegrta\s+hlapića|šegrt\s+hlapić|segrt\s+hlapic|cvrčak\s+i\s+mravica|cvrcak\s+i\s+mravica)"
)


def is_tmdb_exyu(tmdb_id):
    if not tmdb_id or int(tmdb_id) <= 0:
        return False
    try:
        r = requests.get(
            f"{TMDB_BASE}/movie/{int(tmdb_id)}",
            params={"api_key": TMDB_API_KEY, "language": "en-US"},
            timeout=(4, 8),
        )
        if r.status_code == 200:
            data = r.json() or {}
            orig_lang = str(data.get("original_language") or "").lower().strip()
            countries = {str(c).upper() for c in (data.get("origin_country") or [])}
            prod_countries = {str(c.get("iso_3166_1") or "").upper() for c in (data.get("production_countries") or [])}
            all_c = countries | prod_countries
            if orig_lang in EX_YU_LANGUAGES:
                return True
            if all_c & {"YU", "HR", "RS", "BA", "SI", "MK", "ME"}:
                return True
    except Exception:
        pass
    return False


def clean_exyu_and_cartoons_in_db():
    print("=== [EX-YU ČIŠĆENJE v2] Vraćanje svih pravih Ex-Yu filmova i dugometražnih crtića ===", flush=True)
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
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,tmdb_id,title,archive_id,media_type,genres,tmdb_runtime,archive_runtime,episodes,is_valid&is_valid=eq.true&order=id.asc",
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
            tmdb_id = int(row.get("tmdb_id") or 0)
            mtype = row.get("media_type") or "movie"
            genres = list(row.get("genres") or [])
            g_low = {str(g).lower() for g in genres}
            blob = f"{title} {aid}".lower()
            rt = int(row.get("tmdb_runtime") or 0) or int(row.get("archive_runtime") or 0)
            eps = row.get("episodes") or []

            # 1) Dugometražni Ex-Yu crtići (>= 55 min, npr. Čudnovate zgode šegrta Hlapića, Čudesna šuma, Čarobnjakov šešir)
            if mtype == "movie" and FEATURE_EXYU_ANIM_RE.search(blob) and (rt == 0 or rt >= 55):
                if "ex-yu crtići" not in g_low:
                    supabase_patch_row("catalog_items", row["id"], {"genres": ["Animirani klasici", "Ex-Yu crtići"]})
                    promoted_exyu += 1
                    print(f"  🎨 + [Ex-Yu dugometražni crtić] {title}", flush=True)
                continue

            # Kratki crtići ne idu u Ex-Yu crtići
            if "ex-yu crtići" in g_low:
                if mtype == "series" or len(eps) >= 2:
                    supabase_patch_row("catalog_items", row["id"], {"media_type": "series", "genres": ["Animirane serije"]})
                else:
                    new_g = [g for g in genres if str(g).lower() != "ex-yu crtići"]
                    if "Klasični crtići" not in new_g:
                        new_g.append("Klasični crtići")
                    supabase_patch_row("catalog_items", row["id"], {"genres": new_g})
                moved_short_cartoons += 1
                print(f"  🎨 ↻ [Premješten kratki crtić iz Ex-Yu crtići] {title}", flush=True)
                continue

            if mtype != "movie" or (g_low & {"animirani klasici", "klasični crtići", "disney kratki crtići", "disney i pixar klasici"}):
                continue

            is_fp = bool(FALSE_POSITIVE_EXYU_RE.search(blob))
            is_kw_real = (
                not is_fp
                and (
                    any(kw in blob for kw in EX_YU_KEYWORDS)
                    or bool(EXTRA_REAL_EXYU_TITLES_RE.search(title.strip()))
                    or bool(re.match(r"(?i)^(?:underground|profesionalac)(?:\s*\(\d{4}\))?$", title.strip()))
                )
            )

            has_exyu_tag = bool(g_low & {"ex-yu filmovi", "ex-yu klasici"})
            if is_fp and has_exyu_tag:
                new_g = [g for g in genres if str(g).lower() not in {"ex-yu filmovi", "ex-yu klasici"}] or ["Drama"]
                supabase_patch_row("catalog_items", row["id"], {"genres": new_g})
                fixed_false_exyu += 1
                print(f"  🧹 - [Uklonjen lažni Ex-Yu] {title} -> {new_g}", flush=True)
            elif not is_fp and not has_exyu_tag:
                if is_kw_real or is_tmdb_exyu(tmdb_id):
                    new_g = ["Ex-Yu filmovi"] + [g for g in genres if str(g).lower() not in {"ex-yu filmovi", "ex-yu klasici"}][:2]
                    supabase_patch_row("catalog_items", row["id"], {"genres": new_g})
                    promoted_exyu += 1
                    print(f"  🎬 + [Ex-Yu filmovi] {title} -> {new_g}", flush=True)

        if len(batch) < page_size:
            break
        offset += page_size

    print(
        f"=== Gotovo! Očišćeno lažnih Ex-Yu: {fixed_false_exyu} | Vraćeno/označeno pravih Ex-Yu: {promoted_exyu} | Premješteno kratkih crtića: {moved_short_cartoons}. ===",
        flush=True,
    )


if __name__ == "__main__":
    clean_exyu_and_cartoons_in_db()
