import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sync_common import (
    fetch_existing_catalog_state,
    get_tmdb_movie_details,
    supabase_patch_row,
)

HARDCORE_XXX_RE = re.compile(
    r"(?i)(?:\b(?:xxx|hardcore|hard[\s._-]*core|porno?|pornography|vintage[\s._-]*porn|"
    r"adult[\s._-]*vhs|adultvhs|alpha[\s._-]*france|dorcel|private[\s._-]*gold|"
    r"vivid|hustler|penthouse|playboy|taboo|deep[\s._-]*throat|behind[\s._-]*the[\s._-]*green[\s._-]*door|"
    r"devil[\s._-]*in[\s._-]*miss[\s._-]*jones|insatiable|emmanuelle[\s._-]*in[\s._-]*america|"
    r"orgy|fetish|bdsm|anal|blowjob|cumshot|gangbang|swinger|erotic[\s._-]*tales)\b)"
)

SOFT_EROTIC_MAINSTREAM_RE = re.compile(
    r"(?i)(?:\b(?:showgirls|basic[\s._-]*instinct|sirove[\s._-]*strasti|"
    r"9[\s½1/2]*weeks|nine[\s½1/2]*weeks|devet[\s._-]*i[\s._-]*pol[\s._-]*tjedana|"
    r"last[\s._-]*tango[\s._-]*in[\s._-]*paris|posljednji[\s._-]*tango|"
    r"emmanuelle|caligula|kaligula|fifty[\s._-]*shades|pedeset[\s._-]*nijansi|"
    r"365[\s._-]*days|365[\s._-]*dana|belle[\s._-]*de[\s._-]*jour|ljepotica[\s._-]*dana|"
    r"sal[oò]|henry[\s&i]+june|realm[\s._-]*of[\s._-]*the[\s._-]*senses|carstvo[\s._-]*čula|"
    r"romance[\s._-]*x|anatomy[\s._-]*of[\s._-]*hell|jeune[\s&]+jolie|young[\s&]+beautiful|"
    r"below[\s._-]*her[\s._-]*mouth|room[\s._-]*in[\s._-]*rome|soba[\s._-]*u[\s._-]*rimu|"
    r"shortbus|brown[\s._-]*bunny|histoire[\s._-]*d['’]?o|story[\s._-]*of[\s._-]*o|"
    r"lady[\s._-]*chatterley|ai[\s._-]*no[\s._-]*corrida|tinto[\s._-]*brass|"
    r"zalman[\s._-]*king|just[\s._-]*jaeckin|radley[\s._-]*metzger|jess[\s._-]*franco|"
    r"red[\s._-]*shoe[\s._-]*diaries|wild[\s._-]*orchid|divlja[\s._-]*orhideja|"
    r"body[\s._-]*heat|tjelesna[\s._-]*strast|unfaithful|nevjerna|eyes[\s._-]*wide[\s._-]*shut|"
    r"crash|sekretarica|secretary|nymphomaniac|nimfomanka|blue[\s._-]*is[\s._-]*the[\s._-]*warmest|"
    r"mal[eè]na|y[\s._-]*tu[\s._-]*mam[aá][\s._-]*tambi[eé]n|the[\s._-]*dreamers|sanjari|"
    r"l['’]amant|ljubavnik|bitter[\s._-]*moon|gorki[\s._-]*mjesec|poison[\s._-]*ivy|"
    r"sliver|jade|color[\s._-]*of[\s._-]*night|boja[\s._-]*noći|wild[\s._-]*things|divlja[\s._-]*igra)\b)"
)

SOFT_GENRE_MARKERS_RE = re.compile(
    r"(?i)\b(?:triler|thriller|komedija|comedy|dokumentar|documentary|drama|romanti|romance|misterij|mystery)\b"
)


def classify_adult_item(row):
    title = str(row.get("title") or "")
    arch_id = str(row.get("archive_id") or "")
    desc = str(row.get("description_hr") or "")
    genres = [str(g) for g in (row.get("genres") or [])]
    tmdb_id = int(row.get("tmdb_id") or 0)

    blob = f"{title} {arch_id} {desc} {' '.join(genres)}"

    # 1. Eksplicitni Soft naslovi / redatelji (Showgirls, Basic Instinct, Tinto Brass...)
    if SOFT_EROTIC_MAINSTREAM_RE.search(blob):
        return "18+ Soft"

    # 2. Eksplicitni Hard XXX markeri
    if HARDCORE_XXX_RE.search(f"{title} {arch_id}"):
        return "18+ Hard"

    # 3. Provjera TMDB detalja ako postoji tmdb_id (igrani erotski trileri, komedije, dokumentarci -> Soft)
    if tmdb_id > 0:
        det = get_tmdb_movie_details(tmdb_id)
        if det:
            g_ids = set(det.get("genre_ids") or [])
            # Dokumentarni (99), Triler (53), Komedija (35), Misterija (9648), Romantični (10749)
            if g_ids & {99, 53, 35, 9648, 10749, 18}:
                return "18+ Soft"

    # 4. Ako već u žanrovima ima Triler, Komedija, Dokumentarni ili Drama -> Soft
    if SOFT_GENRE_MARKERS_RE.search(" ".join(genres)):
        return "18+ Soft"

    # 5. Sve ostalo bez TMDB-a iz adult arhiva ide u Hard
    return "18+ Hard"


def run_categorize_adult():
    print("=== [18+ PODKATEGORIJE] Razvrstavanje 18+ naslova na '18+ Hard' i '18+ Soft' ===", flush=True)
    _, _, _, all_rows = fetch_existing_catalog_state("movie")

    hard_cnt = 0
    soft_cnt = 0

    for row in all_rows:
        if not row.get("is_valid", True):
            continue
        genres = list(row.get("genres") or [])
        blob = f"{row.get('title', '')} {row.get('archive_id', '')} {' '.join(genres)}".lower()

        is_adult = (
            any("18+" in g.lower() or "erotsk" in g.lower() or "erotic" in g.lower() for g in genres)
            or bool(HARDCORE_XXX_RE.search(blob))
            or bool(SOFT_EROTIC_MAINSTREAM_RE.search(blob))
        )
        if not is_adult:
            continue

        subcat = classify_adult_item(row)
        # Uklanjamo stare općenite 18+ oznake i stavljamo točnu podkategoriju ('18+ Hard' ili '18+ Soft')
        cleaned_genres = [
            g for g in genres
            if not g.lower().startswith("18+") and "erotsk" not in g.lower()
        ]
        new_genres = [subcat] + cleaned_genres

        if new_genres != genres:
            supabase_patch_row("catalog_items", row["id"], {"genres": new_genres})

        if subcat == "18+ Hard":
            hard_cnt += 1
        else:
            soft_cnt += 1

    print(f"=== [18+ PODKATEGORIJE] Gotovo! 18+ Hard: {hard_cnt} | 18+ Soft: {soft_cnt}. ===", flush=True)


if __name__ == "__main__":
    run_categorize_adult()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
