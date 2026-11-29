import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sync_common import (
    SB_HEADERS,
    SUPABASE_URL,
    TMDB_MOVIE_GENRE_MAP,
    get_tmdb_movie_details,
    session,
    supabase_patch_row,
)

HARDCORE_XXX_RE = re.compile(
    r"(?i)(?:\b(?:xxx|hardcore|hard[\s._-]*core|porno?|pornography|vintage[\s._-]*porn|"
    r"adult[\s._-]*vhs|adultvhs|alpha[\s._-]*france|dorcel|private[\s._-]*gold|"
    r"vivid[\s._-]*entertainment|brazzers|wicked[\s._-]*pictures|digital[\s._-]*playground|"
    r"naughty[\s._-]*america|reality[\s._-]*kings|evil[\s._-]*angel|bluebird[\s._-]*films|"
    r"new[\s._-]*sensations|jules[\s._-]*jordan|elegant[\s._-]*angel|"
    r"zero[\s._-]*tolerance|sweet[\s._-]*sinner|pure[\s._-]*taboo|girlfriends[\s._-]*films|"
    r"deep[\s._-]*throat|behind[\s._-]*the[\s._-]*green[\s._-]*door|"
    r"devil[\s._-]*in[\s._-]*miss[\s._-]*jones|insatiable|emmanuelle[\s._-]*in[\s._-]*america|"
    r"orgy|fetish|bdsm|blowjob|cumshot|gangbang|swinger|erotic[\s._-]*tales|"
    r"la[\s._-]*putiza|ultimate[\s._-]*sexual[\s._-]*massage|arc[aá]njos[\s._-]*f[aá]licos|"
    r"bestials[\s._-]*in[\s._-]*celestial[\s._-]*rage)\b)"
)

SOFT_EROTIC_MAINSTREAM_RE = re.compile(
    r"(?i)(?:\b(?:showgirls|basic[\s._-]*instinct|sirove[\s._-]*strasti|"
    r"9[\s½1/2]*weeks|nine[\s½1/2]*weeks|devet[\s._-]*i[\s._-]*pol[\s._-]*tjedana|"
    r"last[\s._-]*tango[\s._-]*in[\s._-]*paris|posljednji[\s._-]*tango|"
    r"emmanuelle|emanuela|caligula|kaligula|fifty[\s._-]*shades|pedeset[\s._-]*nijansi|"
    r"365[\s._-]*days|365[\s._-]*dana|belle[\s._-]*de[\s._-]*jour|ljepotica[\s._-]*dana|"
    r"sal[oò]|henry[\s&i]+june|realm[\s._-]*of[\s._-]*the[\s._-]*senses|carstvo[\s._-]*čula|"
    r"romance[\s._-]*x|anatomy[\s._-]*of[\s._-]*hell|jeune[\s&]+jolie|young[\s&]+beautiful|"
    r"below[\s._-]*her[\s._-]*mouth|room[\s._-]*in[\s._-]*rome|soba[\s._-]*u[\s._-]*rimu|"
    r"shortbus|brown[\s._-]*bunny|histoire[\s._-]*d['’]?o|story[\s._-]*of[\s._-]*o|priča[\s._-]*o[\s._-]*o|"
    r"lady[\s._-]*chatterley|ai[\s._-]*no[\s._-]*corrida|tinto[\s._-]*brass|"
    r"zalman[\s._-]*king|just[\s._-]*jaeckin|radley[\s._-]*metzger|jess[\s._-]*franco|"
    r"red[\s._-]*shoe[\s._-]*diaries|wild[\s._-]*orchid|divlja[\s._-]*orhideja|"
    r"body[\s._-]*heat|tjelesna[\s._-]*strast|unfaithful|nevjerna|eyes[\s._-]*wide[\s._-]*shut|oči[\s._-]*širom[\s._-]*zatvorene|"
    r"nymphomaniac|nimfomanka|blue[\s._-]*is[\s._-]*the[\s._-]*warmest|"
    r"mal[eè]na|y[\s._-]*tu[\s._-]*mam[aá][\s._-]*tambi[eé]n|the[\s._-]*dreamers|sanjari|"
    r"l['’]amant|ljubavnik|bitter[\s._-]*moon|gorki[\s._-]*mjesec|poison[\s._-]*ivy|"
    r"sliver|color[\s._-]*of[\s._-]*night|boja[\s._-]*noći|wild[\s._-]*things|divlja[\s._-]*igra|"
    r"femmes[\s._-]*de[\s._-]*sade|thundercrack|resurrection[\s._-]*of[\s._-]*eve|first[\s._-]*nudie[\s._-]*musical|"
    r"flesh[\s._-]*gordon|hustler[\s._-]*white|sins[\s._-]*of[\s._-]*desire|"
    r"annabel[\s._-]*chong|ron[\s._-]*jeremy|risky[\s._-]*business)\b)"
)

SOFT_GENRE_MARKERS_RE = re.compile(
    r"(?i)\b(?:triler|thriller|komedija|comedy|dokumentar|documentary|drama|romanti|romance|misterij|mystery)\b"
)

BLOCKED_NOISE_RE = re.compile(
    r"(?i)(?:\b(?:hentai|ecchi|yaoi|yuri|twitch|rumble|rewatchables|betty[\s._-]*boop|crayon[\s._-]*shin|road[\s._-]*runner|wile[\s._-]*e[\s._-]*coyote|vintage[\s._-]*commercials)\b|^openpublica-|^youtube-|^yt-)"
)


def fetch_tmdb_movies_raw():
    rows = []
    offset = 0
    page_size = 1000
    while True:
        headers = dict(SB_HEADERS)
        headers["Range"] = f"{offset}-{offset + page_size - 1}"
        url = (
            f"{SUPABASE_URL}/rest/v1/catalog_items"
            f"?select=id,archive_id,tmdb_id,title,media_type,genres,description_hr,stream_url,is_valid"
            f"&media_type=eq.movie&tmdb_id=gt.0&order=id.asc"
        )
        r = session.get(url, headers=headers, timeout=(4, 15))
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


def classify_adult_item(row):
    title = str(row.get("title") or "")
    arch_id = str(row.get("archive_id") or "")
    desc = str(row.get("description_hr") or "")
    genres = [str(g) for g in (row.get("genres") or [])]
    tmdb_id = int(row.get("tmdb_id") or 0)

    blob = f"{title} {arch_id} {desc} {' '.join(genres)}"

    if SOFT_EROTIC_MAINSTREAM_RE.search(blob):
        return "18+ Soft", []

    if HARDCORE_XXX_RE.search(f"{title} {arch_id}"):
        return "18+ Hard", []

    if tmdb_id > 0:
        det = get_tmdb_movie_details(tmdb_id)
        if det:
            g_ids = set(det.get("genre_ids") or [])
            extra_genres = []
            if 99 in g_ids:
                extra_genres.append("Dokumentarni")
            for gid in det.get("genre_ids") or []:
                mapped = TMDB_MOVIE_GENRE_MAP.get(gid)
                if mapped and mapped not in extra_genres:
                    extra_genres.append(mapped)
                    break
            # Dokumentarni (99), Triler (53), Komedija (35), Misterija (9648), Romantični (10749) -> Soft
            if g_ids & {99, 53, 35, 9648, 10749}:
                return "18+ Soft", extra_genres
            if det.get("adult") is True:
                return "18+ Hard", []

    if SOFT_GENRE_MARKERS_RE.search(" ".join(genres)):
        return "18+ Soft", []

    return "18+ Hard", []


def run_categorize_adult():
    print("=== [18+ PODKATEGORIJE v4] Razvrstavanje TMDB 18+ naslova na '18+ Hard' i '18+ Soft' ===", flush=True)
    all_rows = fetch_tmdb_movies_raw()

    hard_cnt = 0
    soft_cnt = 0
    restored_cnt = 0

    for row in all_rows:
        stream_url = str(row.get("stream_url") or "")
        if not stream_url.startswith("http"):
            continue

        title = str(row.get("title") or "")
        arch_id = str(row.get("archive_id") or "")
        genres = list(row.get("genres") or [])

        if BLOCKED_NOISE_RE.search(f"{title} {arch_id} {' '.join(genres)}"):
            continue

        has_adult_tag = any(
            g.lower() in ("18+ / erotski", "18+ hard", "18+ soft")
            for g in genres
        )
        is_known_soft = bool(SOFT_EROTIC_MAINSTREAM_RE.search(f"{title} {arch_id}"))

        if not has_adult_tag and not is_known_soft:
            continue

        subcat, extra_genres = classify_adult_item(row)
        cleaned_genres = [
            g for g in genres
            if not g.lower().startswith("18+") and "erotsk" not in g.lower()
        ]
        for eg in extra_genres:
            if eg not in cleaned_genres:
                cleaned_genres.append(eg)

        new_genres = [subcat] + cleaned_genres
        was_invalid = not row.get("is_valid", True)

        if new_genres != genres or was_invalid:
            supabase_patch_row("catalog_items", row["id"], {
                "genres": new_genres,
                "is_valid": True,
            })
            if was_invalid:
                restored_cnt += 1

        if subcat == "18+ Hard":
            hard_cnt += 1
        else:
            soft_cnt += 1

    print(
        f"=== [18+ PODKATEGORIJE v4] Gotovo! 18+ Hard: {hard_cnt} | 18+ Soft: {soft_cnt} "
        f"(vraćeno iz is_valid=false: {restored_cnt}). ===",
        flush=True,
    )


if __name__ == "__main__":
    run_categorize_adult()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
