import os
import re
import sys
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sync_common import SUPABASE_SERVICE_KEY, SUPABASE_URL, supabase_patch_row

CHRISTMAS_FAMILY_RE = re.compile(
    r"(?i)(?:\b(?:božić|bozic|božićn[aieou]?|bozicn[aieou]?|christmas|xmas|santa\s+claus|djed\s+mraz|djed\s+božićnjak|grinch|sam\s+u\s+kući|home\s+alone|polar\s+express|polarni\s+ekspres|jingle\s+all\s+the\s+way|luda\s+božićna\s+zvona|miracle\s+on\s+34th|čudo\s+u\s+34|elf|vilenjak|a\s+christmas\s+carol|božićna\s+priča|it'?s\s+a\s+wonderful\s+life|divan\s+život|the\s+santa\s+clause|scrooged|the\s+holiday|ljubav\s+i\s+praznici|love\s+actually|zapravo\s+ljubav|white\s+christmas|bijeli\s+božić|holiday\s+inn|klaus|arthur\s+christmas|muppet\s+christmas|charlie\s+brown\s+christmas|rudolph\s+the\s+red|frosty\s+the\s+snowman|jack\s+frost|deck\s+the\s+halls|four\s+christmases|četiri\s+božića|noelle|spirited|fred\s+claus|national\s+lampoon'?s\s+christmas|najluđi\s+božić)\b)"
)


def tag_existing_christmas_movies():
    print("=== [BOŽIĆNI FILMOVI] Označavanje postojećih obiteljskih božićnih filmova u bazi ===", flush=True)
    headers = {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
    }
    offset = 0
    page_size = 1000
    tagged_count = 0
    seen_titles = []

    while True:
        h = dict(headers)
        h["Range"] = f"{offset}-{offset + page_size - 1}"
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items?select=id,title,archive_id,genres,description_hr,is_valid&media_type=eq.movie&is_valid=eq.true&order=id.asc",
            headers=h,
            timeout=(5, 20),
        )
        if r.status_code not in (200, 206):
            break
        batch = r.json() or []
        if not batch:
            break

        for row in batch:
            genres = list(row.get("genres") or [])
            g_low = {str(g).lower() for g in genres}
            if "horor" in g_low or "18+ soft" in g_low or "18+ hard" in g_low or "18+" in g_low:
                continue
            if "klasični crtići" in g_low or "disney kratki crtići" in g_low:
                continue
            if "božićni" in g_low:
                continue

            blob = f"{row.get('title') or ''} {row.get('archive_id') or ''} {row.get('description_hr') or ''}"
            if CHRISTMAS_FAMILY_RE.search(blob):
                new_genres = ["Božićni"] + genres[:2]
                supabase_patch_row("catalog_items", row["id"], {"genres": new_genres})
                tagged_count += 1
                seen_titles.append(row.get("title") or "")
                print(f"  🎄 + [Božićni] {row.get('title')} -> {new_genres}", flush=True)

        if len(batch) < page_size:
            break
        offset += page_size

    print(f"=== Gotovo! Označeno ukupno {tagged_count} obiteljskih božićnih filmova. ===", flush=True)


if __name__ == "__main__":
    tag_existing_christmas_movies()
