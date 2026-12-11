import os
import sys
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sync_common import (
    is_archive_outage_active,
    verify_archive_org_available,
    PRO_WRESTLING_AND_PPV_RE,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    compute_aspect_tier,
    compute_hollywood_popularity_score,
    determine_primary_genres,
    extract_year_from_text,
    fetch_existing_catalog_state,
    get_archive_item_details,
    get_tmdb_movie_details,
    is_allowed_mainstream_production,
    pick_best_mp4_alternative,
    supabase_patch_row,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)
from mine_hidden_hd_movies import (
    ALLOWED_COLLECTION_FILTER,
    MAX_HD_FILE_SIZE_MB,
    MIN_HD_FILE_SIZE_MB,
    choose_streamable_video_file,
    direct_json_get,
    has_non_original_dub_audio,
)


def get_orphaned_movie_rows():
    """Vraća sve deaktivirane redove (is_valid=FALSE) za filmove koji nemaju nijedan is_valid=TRUE redak."""
    r = requests.get(
        f"{SUPABASE_URL}/rest/v1/catalog_items",
        params={
            "select": "id,archive_id,tmdb_id,title,stream_url,popularity_score,is_valid",
            "media_type": "eq.movie",
            "tmdb_id": "gt.0",
            "limit": 50000,
        },
        headers={
            "apikey": SUPABASE_SERVICE_KEY,
            **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
        },
        timeout=30,
    )
    rows = r.json() or []
    valid_ids = {int(x["tmdb_id"]) for x in rows if x.get("is_valid") is True}
    orphaned_by_mid = {}
    for x in rows:
        mid = int(x.get("tmdb_id") or 0)
        if mid > 0 and mid not in valid_ids and x.get("is_valid") is False:
            orphaned_by_mid.setdefault(mid, []).append(x)
    return orphaned_by_mid


def repair_disabled_movies():
    existing_archive_ids, _, _, _ = fetch_existing_catalog_state("movie")
    orphaned_by_mid = get_orphaned_movie_rows()
    missing_tmdb_ids = sorted(orphaned_by_mid.keys())
    print(f"=== [REPAIR MINER] Pronađeno {len(missing_tmdb_ids)} deaktiviranih filmova bez aktivne kopije ===", flush=True)
    if not verify_archive_org_available(max_rounds=3, pause_between_rounds=12.0):
        return

    restored = 0
    for idx, mid in enumerate(missing_tmdb_ids, 1):
        details = get_tmdb_movie_details(mid)
        if not details or not details.get("poster_path"):
            continue

        orig_title = details["orig_title"]
        hr_title = details["hr_title"]
        if PRO_WRESTLING_AND_PPV_RE.search(f"{orig_title} {hr_title} {details.get('overview_hr') or ''}"):
            continue
        if not is_allowed_mainstream_production(details):
            continue

        rel_year = extract_year_from_text(details.get("release_date") or "")
        imdb_id = details.get("imdb_id") or ""
        orig_lang = details.get("original_language") or ""

        # Korak 1: Brza reaktivacija ako postojeći zapis u bazi već ima ispravan stream_url i nije dub
        reactivated_existing = False
        for old_row in orphaned_by_mid.get(mid, []):
            old_url = str(old_row.get("stream_url") or "").strip()
            old_aid = str(old_row.get("archive_id") or "").strip()
            if not old_url.startswith("http") or not old_aid:
                continue
            if has_non_original_dub_audio({}, old_aid, old_url, old_row.get("title") or "", orig_lang):
                continue
            if verify_stream_url_playable(old_url):
                genres = determine_primary_genres(
                    details["genre_ids"], details["companies"], orig_title, hr_title, details["overview_hr"], None
                )[:3]
                pop_score = compute_hollywood_popularity_score(details, rel_year, 50)
                supabase_patch_row(
                    "catalog_items",
                    old_row["id"],
                    {
                        "title": hr_title,
                        "genres": genres,
                        "release_year": rel_year,
                        "rating": round(float(details.get("vote_average") or 0.0), 1),
                        "popularity_score": pop_score,
                        "description_hr": details["overview_hr"],
                        "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
                        "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details.get("backdrop_path") else "",
                        "is_valid": True,
                    },
                )
                restored += 1
                reactivated_existing = True
                print(
                    f"  ↻ [{idx}/{len(missing_tmdb_ids)}] Reaktiviran postojeći zapis: {hr_title} ({rel_year}) [{old_aid}]",
                    flush=True,
                )
                break

        if reactivated_existing:
            continue

        # Korak 2: Potraga za čistom zamjenom na Archive.org-u ako je stari stream bio neispravan ili dub
        queries = []
        if imdb_id:
            queries.append(f'mediatype:movies AND "{imdb_id}" AND format:("MPEG4" OR "Matroska")')
        if orig_title and rel_year > 0:
            safe_t = orig_title.replace('"', "")
            queries.append(
                f'mediatype:movies AND {ALLOWED_COLLECTION_FILTER} '
                f'AND title:("{safe_t}") AND year:[{rel_year - 1} TO {rel_year + 1}] '
                f'AND format:("MPEG4" OR "Matroska")'
            )

        found_replacement = False
        for q in queries:
            if found_replacement:
                break
            data = direct_json_get(
                "https://archive.org/advancedsearch.php",
                params={
                    "q": q,
                    "fl[]": ["identifier", "title", "year", "downloads"],
                    "sort[]": "downloads desc",
                    "rows": 25,
                    "page": 1,
                    "output": "json",
                },
                timeout=(4, 8),
            )
            docs = ((data or {}).get("response") or {}).get("docs") or []
            for doc in docs:
                ident = (doc.get("identifier") or "").strip()
                if not ident or ident in existing_archive_ids:
                    continue

                videos, arch_md = get_archive_item_details(ident, min_size_mb=MIN_HD_FILE_SIZE_MB, allow_mkv=True)
                if not videos:
                    continue

                best = choose_streamable_video_file(videos)
                if not best or float(best.get("size_mb") or 0) > MAX_HD_FILE_SIZE_MB:
                    continue

                if has_non_original_dub_audio(arch_md, ident, best["filename"], str(doc.get("title") or ""), orig_lang):
                    continue

                arch_rt = int(best.get("duration_mins") or 0)
                tmdb_rt = int(details.get("runtime") or 0)
                if tmdb_rt >= 65 and arch_rt > 0:
                    if not (int(tmdb_rt * 0.72) <= arch_rt <= int(tmdb_rt * 1.30)):
                        continue

                ok, _ = validate_movie_match(
                    ident,
                    arch_md,
                    arch_rt,
                    details,
                    [orig_title, hr_title],
                    rel_year,
                    require_credits=False,
                    chosen_filename=best["filename"],
                    chosen_size_mb=best["size_mb"],
                )
                if not ok:
                    continue

                if not verify_stream_url_playable(best["stream_url"]):
                    continue

                tier = max(best.get("aspect_tier", 1), compute_aspect_tier(f"{ident} {best['filename']}"))
                genres = determine_primary_genres(
                    details["genre_ids"], details["companies"], orig_title, hr_title, details["overview_hr"], None
                )[:3]
                pop_score = compute_hollywood_popularity_score(details, rel_year, arch_rt) + (400.0 if tier == 2 else 0.0)

                rows = [{
                    "archive_id": ident,
                    "tmdb_id": mid,
                    "title": hr_title,
                    "media_type": "movie",
                    "genres": genres,
                    "release_year": rel_year,
                    "rating": round(details["vote_average"], 1),
                    "popularity_score": pop_score,
                    "description_hr": details["overview_hr"],
                    "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
                    "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
                    "stream_url": best["stream_url"],
                    "is_featured": details["vote_average"] >= 7.8 and 16 not in details["genre_ids"],
                    "is_valid": True,
                    "tmdb_runtime": tmdb_rt,
                    "archive_runtime": arch_rt,
                }]

                if not best["filename"].lower().endswith((".mp4", ".m4v")):
                    mp4_alt = pick_best_mp4_alternative(videos, exclude_url=best["stream_url"])
                    if mp4_alt and mp4_alt.get("stream_url"):
                        rows.append({
                            "archive_id": f"{ident},mp4",
                            "tmdb_id": mid,
                            "title": hr_title,
                            "media_type": "movie",
                            "genres": genres,
                            "release_year": rel_year,
                            "rating": round(details["vote_average"], 1),
                            "popularity_score": pop_score - 150.0,
                            "description_hr": details["overview_hr"],
                            "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
                            "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
                            "stream_url": mp4_alt["stream_url"],
                            "is_featured": False,
                            "is_valid": True,
                            "tmdb_runtime": tmdb_rt,
                            "archive_runtime": mp4_alt.get("duration_mins") or arch_rt,
                        })

                supabase_upsert("catalog_items", rows, "archive_id")
                existing_archive_ids.add(ident)
                restored += 1
                found_replacement = True
                print(
                    f"  + [{idx}/{len(missing_tmdb_ids)}] Vraćeno u originalu: {hr_title} ({rel_year}) "
                    f"[{int(best['size_mb'])}MB | {os.path.basename(best['filename'])}]",
                    flush=True,
                )
                break

    # Korak 3: Vrati sve deaktivirane Ex-Yu filmove, Ex-Yu crtiće (Čudesna šuma, Baltazar...) i Disney kratke crtiće
    r_all = requests.get(
        f"{SUPABASE_URL}/rest/v1/catalog_items",
        params={
            "select": "id,archive_id,tmdb_id,title,genres,release_year,stream_url,popularity_score,is_valid,archive_runtime",
            "media_type": "eq.movie",
            "is_valid": "eq.false",
            "limit": 50000,
        },
        headers={
            "apikey": SUPABASE_SERVICE_KEY,
            **({} if SUPABASE_SERVICE_KEY.startswith("sb_") else {"Authorization": f"Bearer {SUPABASE_SERVICE_KEY}"}),
        },
        timeout=30,
    )
    disabled_rows = r_all.json() or []
    exyu_or_short_restored = 0
    disney_kw = ("disney", "mickey", "donald", "goofy", "pluto", "silly symphon", "steamboat willie", "oswald", "chip", "scrooge")
    exyu_kw = (
        "zagreb film", "jadran film", "avala film", "centar film", "sutjeska film",
        "bosna film", "vardar film", "viba film", "croatia film", "jugoslavija", "yugoslavia",
        "baltazar", "balthazar", "šegrt hlapić", "segrt hlapic", "čudesna šuma", "cudesna suma",
        "čarobnjakov šešir", "carobnjakov sesir", "surogat", "ko to tamo peva", "maratonci",
        "balkanski špijun", "tko pjeva zlo ne misli", "vlak u snijegu", "družba pere kvržice",
        "bitka na neretvi", "valter brani sarajevo", "kozara", "kapetan leši", "gosti iz galaksije",
        "izbavitelj", "dom za vešanje", "underground", "crna mačka", "otac na službenom putu",
        "sjećaš li se dolly bell", "variola vera", "lepa sela", "mi nismo anđeli", "bure baruta",
        "sabirni centar", "nacionalna klasa", "varljivo leto", "davitelj", "specijalno vaspitanje",
        "kuduz", "ničija zemlja", "quo vadis", "banović strahinja", "kiklop", "sokol ga nije volio",
        "skupljači perja", "žikina dinastija", "tesna koža", "montevideo", "južni vetar", "metastaze"
    )
    for dr in disabled_rows:
        s_url = str(dr.get("stream_url") or "").strip()
        aid = str(dr.get("archive_id") or "").strip()
        title = str(dr.get("title") or "").strip()
        if not s_url.startswith("http") or not aid or aid.startswith(("checkpoint:", "series_seed:", "tv_queue:")):
            continue
        blob = f"{title} {aid}".lower()
        genres_list = list(dr.get("genres") or [])
        genres_low = " ".join(genres_list).lower()

        is_disney_short = ("disney kratki" in genres_low) or (
            any(k in blob for k in disney_kw) and 0 < int(dr.get("archive_runtime") or 0) <= 35
        )
        is_exyu = ("ex-yu" in genres_low) or any(k in blob for k in exyu_kw)

        if not (is_disney_short or is_exyu):
            continue
        if not verify_stream_url_playable(s_url):
            continue

        if is_disney_short:
            new_genres = ["Animirani klasici", "Klasični crtići", "Disney kratki crtići"]
        elif any(k in blob for k in ("baltazar", "balthazar", "čudesna šuma", "cudesna suma", "čarobnjakov šešir", "carobnjakov sesir", "šegrt hlapić", "segrt hlapic", "surogat", "zagreb film")):
            new_genres = ["Animirani klasici", "Ex-Yu crtići", "Klasični crtići"]
        else:
            new_genres = genres_list if genres_list else ["Ex-Yu filmovi", "Drama"]
            if "Ex-Yu filmovi" not in new_genres:
                new_genres = ["Ex-Yu filmovi"] + new_genres[:2]

        supabase_patch_row(
            "catalog_items",
            dr["id"],
            {
                "is_valid": True,
                "genres": new_genres,
                "popularity_score": max(3000.0, float(dr.get("popularity_score") or 0.0)),
            },
        )
        exyu_or_short_restored += 1
        print(f"  ↻ [EX-YU / DISNEY SHORT VRAĆEN] {title} [{aid}] -> {new_genres}", flush=True)

    print(f"=== [REPAIR MINER] Gotovo! Vraćeno {restored}/{len(missing_tmdb_ids)} filmova + {exyu_or_short_restored} Ex-Yu / Disney kratkih crtića. ===", flush=True)


if __name__ == "__main__":
    repair_disabled_movies()
