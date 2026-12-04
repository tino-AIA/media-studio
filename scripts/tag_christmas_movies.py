import os
import re
import sys
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sync_common import SUPABASE_SERVICE_KEY, SUPABASE_URL, supabase_patch_row

CHRISTMAS_TITLE_RE = re.compile(
    r"(?i)(?:\b(?:božić|bozic|božićn[aieou]?|bozicn[aieou]?|christmas|xmas|santa\s+claus|santa\s+clause|santa\s+buddies|santa\s+paws|djed\s+mraz|djed\s+božićnjak|grinch|sam\s+u\s+kući|home\s+alone|polar\s+express|polarni\s+ekspres|jingle\s+all\s+the\s+way|luda\s+božićna\s+zvona|miracle\s+on\s+34th|čudo\s+u\s+34|elf|vilenjak|christmas\s+carol|božićna\s+priča|it'?s\s+a\s+wonderful\s+life|divan\s+život|scrooge|scrooged|the\s+holiday|ljubav\s+i\s+praznici|love\s+actually|zapravo\s+ljubav|white\s+christmas|bijeli\s+božić|holiday\s+inn|klaus|arthur\s+christmas|arthur\s+božić|rudolph|frosty\s+the\s+snowman|legend\s+of\s+frosty|jack\s+frost|deck\s+the\s+halls|four\s+christmases|četiri\s+božića|noelle|fred\s+claus|national\s+lampoon'?s\s+christmas|najluđi\s+božić|prancer|nutcracker|orašar|noć\s+pred\s+božić|predbožićna\s+noćna\s+mora|nightmare\s+before\s+christmas|holiday\s+calendar|knight\s+before\s+christmas|muppet\s+christmas|muppeti\s*-\s*božićna|holidate|spirited)\b)"
)

NON_CHRISTMAS_EXCLUSIONS_RE = re.compile(
    r"(?i)(?:\b(?:spider-?man|chihiro|spirited\s+away|ted\b|iza\s+neprijateljskih\s+linija|behind\s+enemy\s+lines|cats\b|grease\s+live|hairspray\s+live|less\s+than\s+zero|newsies|wiz\s+live|sound\s+of\s+music\s+live|spongebob\s+musical|gospel\s+of\s+john|look\s+who'?s\s+talking|purani\s+u\s+bijegu|free\s+birds|once\s+upon\s+a\s+deadpool|die\s+hard|umri\s+muški|violent\s+night|divlja\s+noć|jeff\s+dunham)\b)"
)


def cleanup_and_tag_christmas_movies():
    print("=== [BOŽIĆNI FILMOVI v2] Čišćenje uljeza i strogo označavanje po naslovu ===", flush=True)
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
    }
    offset = 0
    page_size = 1000
    tagged_count = 0
    removed_count = 0

    while True:
        h = dict(headers)
        h["Range"] = f"{offset}-{offset + page_size - 1}"
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,title,archive_id,genres,is_valid&media_type=eq.movie&is_valid=eq.true&order=id.asc",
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
            genres = list(row.get("genres") or [])
            g_low = {str(g).lower() for g in genres}
            has_xmas_tag = any(str(g).lower() == "božićni" for g in genres)

            is_blocked_genre = bool(g_low & {"horor", "18+ soft", "18+ hard", "18+", "klasični crtići", "disney kratki crtići"})
            title_blob = f"{title} {aid}"
            is_true_xmas = (
                not is_blocked_genre
                and not NON_CHRISTMAS_EXCLUSIONS_RE.search(title_blob)
                and bool(CHRISTMAS_TITLE_RE.search(title_blob))
            )

            if is_true_xmas and not has_xmas_tag:
                new_genres = ["Božićni"] + genres[:2]
                supabase_patch_row("catalog_items", row["id"], {"genres": new_genres})
                tagged_count += 1
                print(f"  🎄 + [Božićni] {title} -> {new_genres}", flush=True)
            elif not is_true_xmas and has_xmas_tag:
                cleaned_genres = [g for g in genres if str(g).lower() != "božićni"]
                if not cleaned_genres:
                    cleaned_genres = ["Drama"]
                supabase_patch_row("catalog_items", row["id"], {"genres": cleaned_genres})
                removed_count += 1
                print(f"  🧹 - [Uklonjen Božićni] {title} -> {cleaned_genres}", flush=True)

        if len(batch) < page_size:
            break
        offset += page_size

    print(f"=== Gotovo! Dodano: {tagged_count} | Uklonjeno uljeza: {removed_count}. ===", flush=True)


if __name__ == "__main__":
    cleanup_and_tag_christmas_movies()
