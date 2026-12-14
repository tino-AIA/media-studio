import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import unquote

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mine_hidden_hd_movies import (
    ABSOLUTE_MIN_CLASSIC_YEAR,
    BLOCKED_LGBT_RE,
    DOCTOR_WHO_RE,
    EPISODE_MARKER_RE,
    JUNK_NOISE_RE,
    MAX_HD_FILE_SIZE_MB,
    MAX_VERSIONS_PER_MOVIE,
    MIN_HD_FILE_SIZE_MB,
    MIN_MOVIE_YEAR,
    NARRATIVE_GENRE_IDS,
    PART2_ONLY_RE,
    choose_streamable_video_file,
    classify_concert_route,
    extract_candidates_for_file,
    has_non_original_dub_audio,
    is_allowed_east_asian_movie,
    is_pre_1970_cinema_classic_or_blockbuster,
    lookup_tmdb_by_imdb_id,
    search_tmdb_by_filename_title,
)
from sync_common import (
    is_archive_outage_active,
    verify_archive_org_available,
    PRO_WRESTLING_AND_PPV_RE,
    SB_HEADERS,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    clean_filename_to_title,
    compute_hollywood_popularity_score,
    compute_true_quality_score,
    determine_primary_genres,
    extract_year_from_text,
    EXTENDED_CUT_TAG_RE,
    fetch_existing_catalog_state,
    get_archive_item_details,
    get_tmdb_movie_details,
    has_sequel_number_mismatch,
    is_allowed_mainstream_production,
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    probe_video_container_title,
    sanitize_tmdb_rating,
    supabase_deactivate_archive_id,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)
from sync_franchises import run_franchises_sync

mem_lock = threading.RLock()

CHECKPOINT_ARCHIVE_ID = "checkpoint:multi_film_bundle_unpacker_v1"

SEQUEL_SIG_RE = re.compile(
    r"(?i)(?:\b(?:part|pt|chapter|vol|volume|book|act)[\s._-]*([2-9]|ii|iii|iv|v|vi|two|three|four|five)\b|"
    r"(?<![a-zA-Z0-9])([2-9]|ii|iii|iv|v)(?=[\s._)\]-]|$))"
)

ROMAN_NORM = {"ii": "2", "two": "2", "iii": "3", "three": "3", "iv": "4", "four": "4", "v": "5", "five": "5", "vi": "6"}

EXTRA_BUNDLE_NOISE_RE = re.compile(
    r"(?i)(?:\b(?:conversations?|interview|q&a|q\s*and\s*a|stand[\s._-]*up|conscientious[\s._-]*objector|"
    r"bonus[\s._-]*feature|special[\s._-]*feature|deleted[\s._-]*scenes?|blooper\w*|outtake\w*)\b)"
)

NON_CONCERT_KIDS_OR_STAGE_RE = re.compile(
    r"(?i)(?:\b(?:barney|sesame[\s._-]*street|wiggles|teletubbies|muppet\w*|fraggle[\s._-]*rock|"
    r"blue'?s[\s._-]*clues|peppa[\s._-]*pig|paw[\s._-]*patrol|musical)\b)"
)

RANDOM_HASH_STEM_RE = re.compile(r"^[0-9a-f]{6,}[-_][0-9a-z]{8,}(?:[-_][0-9a-z]+)*(?:\.ia)?$", re.I)
BLOCKED_NOISE_BASE_IDENTS = {
    "mp4videocf1", "mp4videocf2", "mp4videocf3", "mp4videocf4", "mp4videocf5",
    "mp4videofromcloudfront1", "mp4videofromcloudfront2", "mp4videofromcloudfront3",
    "vhs_tape_archive",
}

SPECIAL_EXACT_STEM_TMDB = {
    "9": (12244, "9", 2009),
    "f1 2025": (911430, "F1", 2025),
    "f1 (2025)": (911430, "F1", 2025),
    "interstellar 2014": (157336, "Interstellar", 2014),
    "avatar 2025 fire and ash": (83533, "Avatar: Fire and Ash", 2025),
    "dune 0 1984": (841, "Dune", 1984),
    "dune 2 2024": (693134, "Dune: Part Two", 2024),
    "final destination 6 2025 bloodlines": (574475, "Final Destination Bloodlines", 2025),
    "finale destination 2 2003": (9358, "Final Destination 2", 2003),
    "puss in boots 1": (417859, "Puss in Boots", 2011),
    "puss in boots 2 2022 the last wish": (315162, "Puss in Boots: The Last Wish", 2022),
}


def load_bundle_checkpoint():
    if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
        return set()
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            headers=SB_HEADERS,
            params={
                "select": "description_hr",
                "archive_id": f"eq.{CHECKPOINT_ARCHIVE_ID}",
                "limit": 1,
            },
            timeout=(5, 15),
        )
        rows = r.json() if r.status_code == 200 else []
        if rows and rows[0].get("description_hr"):
            data = json.loads(rows[0]["description_hr"])
            if isinstance(data, dict):
                return set(data.get("scanned_idents") or [])
    except Exception:
        pass
    return set()


def save_bundle_checkpoint(scanned_idents):
    recent_list = list(scanned_idents)[-45000:]
    supabase_upsert(
        "catalog_items",
        [{
            "archive_id": CHECKPOINT_ARCHIVE_ID,
            "tmdb_id": 0,
            "title": "Multi-Film Bundle Unpacker Checkpoint v1",
            "media_type": "movie",
            "genres": [],
            "release_year": 0,
            "rating": 0.0,
            "popularity_score": -9999.0,
            "description_hr": json.dumps({"scanned_idents": recent_list}),
            "poster_url": "",
            "backdrop_url": "",
            "stream_url": "",
            "is_featured": False,
            "is_valid": False,
        }],
        "archive_id",
    )


def get_sequel_sig(text):
    cleaned = re.sub(r"\b(19\d{2}|20\d{2})\b", " ", str(text or ""))
    cleaned = re.sub(r"(?i)\b(1080p|2160p|720p|480p|360p|4k|h264|h265|x264|x265|hevc|av1|aac|ac3|dts|mp4|mkv|avi|cd1|disc1|part1|pt1)\b", " ", cleaned)
    toks = set()
    for m in SEQUEL_SIG_RE.finditer(cleaned):
        raw = (m.group(1) or m.group(2) or "").lower()
        val = ROMAN_NORM.get(raw, raw)
        if val and val != "1":
            toks.add(val)
    return ",".join(sorted(toks))


def clean_inline_year_candidates(stem):
    """Izvlači čisti naslov i godinu čak i kad je godina u sredini naziva (npr. 'Harry Potter 2001 and the Philosophers Stone')."""
    clean_s = re.sub(r"(?i)\.ia$", "", str(stem or "")).strip()
    clean_s = re.sub(r"[._]+", " ", clean_s)
    clean_s = re.sub(r"\s+", " ", clean_s).strip()
    yr_m = re.search(r"\b(19\d{2}|20\d{2})\b", clean_s)
    yr = int(yr_m.group(1)) if yr_m else 0
    if yr:
        no_yr = re.sub(r"\b" + str(yr) + r"\b", " ", clean_s)
        no_yr = re.sub(r"\(\s*\)|\[\s*\]", " ", no_yr)
        no_yr = re.sub(r"\s+", " ", no_yr).strip(" -_:")
        return no_yr, yr
    return clean_s, 0


def detect_distinct_films_in_archive_item(videos, base_ident=""):
    """Detektira više različitih filmova unutar istog Archive.org itema (različita godina, nastavak, trajanje >12m ili naslov)."""
    is_rnf = base_ident.lower() == "rnf-movies"
    valid_sized = [
        v for v in videos
        if MIN_HD_FILE_SIZE_MB <= float(v.get("size_mb") or 0) <= MAX_HD_FILE_SIZE_MB
        and not JUNK_NOISE_RE.search(v.get("filename") or "")
        and not EXTRA_BUNDLE_NOISE_RE.search(v.get("filename") or "")
        and (is_rnf or not PART2_ONLY_RE.search(v.get("filename") or ""))
    ]
    if len(valid_sized) < 2:
        return []

    clusters = {}
    for v in valid_sized:
        fn = unquote(str(v.get("filename") or ""))
        stem = os.path.splitext(os.path.basename(fn))[0]
        if RANDOM_HASH_STEM_RE.match(stem):
            continue
        cleaned, yr = clean_filename_to_title(stem, fallback_to_stem=False)
        if not cleaned:
            cleaned, yr = clean_inline_year_candidates(stem)
        seq_sig = get_sequel_sig(stem)
        dur = int(v.get("duration_mins") or 0)

        if not cleaned or len(cleaned) < 2:
            c_title, c_year = probe_video_container_title(v.get("stream_url") or "")
            if c_title and len(c_title) >= 4 and not re.match(r"^tt\d{7,8}$", c_title, re.I):
                cleaned = c_title
                if not yr and c_year:
                    yr = c_year
                if not seq_sig:
                    seq_sig = get_sequel_sig(c_title)

        norm_title = normalize_for_exact_title_compare(cleaned) or stem.lower()
        dur_bucket = round(dur / 15.0) if dur >= 45 else 0
        key = (norm_title, yr, seq_sig, dur_bucket)
        clusters.setdefault(key, []).append(v)

    if len(clusters) < 2:
        return []

    selected = []
    for _, grp in list(clusters.items())[:80]:
        best = choose_streamable_video_file(grp)
        if best:
            selected.append((best, grp))
    return selected


def unpack_multi_film_bundles(max_items=600, max_minutes=35):
    start_ts = time.monotonic()
    deadline_ts = start_ts + (max_minutes * 60)
    print("=== [MULTI-FILM BUNDLE UNPACKER v2.3] Detekcija i razdvajanje paketa s više filmova (Dina, F1, Interstellar, HP, Avatar 3...) ===", flush=True)
    if not verify_archive_org_available(max_rounds=3, pause_between_rounds=12.0):
        return

    existing_archive_ids, seen_tmdb_ids, seen_title_years, all_movie_rows = fetch_existing_catalog_state("movie")
    c_arch_ids, c_tmdb_ids, c_title_years, _ = fetch_existing_catalog_state("concert")
    existing_archive_ids.update(c_arch_ids)
    seen_concert_tmdb_ids = set(c_tmdb_ids)
    seen_concert_title_years = set(c_title_years)

    scanned_checkpoint = load_bundle_checkpoint()

    tmdb_versions = {}
    existing_stream_urls = set()
    base_idents = {}

    for r in all_movie_rows:
        if not r.get("is_valid", True):
            continue
        s_url = str(r.get("stream_url") or "")
        if s_url:
            existing_stream_urls.add(s_url)

        arch_id = str(r.get("archive_id") or "").strip()
        if not arch_id or arch_id.startswith(("http", "checkpoint:", "series_seed:", "tv_queue:", "bundle_checked:")):
            continue

        mid = int(r.get("tmdb_id") or 0)
        if mid > 0:
            fn_guess = unquote(s_url.split("/")[-1]) if "/" in s_url else arch_id
            q_est = compute_true_quality_score(fn_guess)
            pop_val = float(r.get("popularity_score") or 0.0)
            tmdb_versions.setdefault(mid, []).append({
                "archive_id": arch_id,
                "quality_score": q_est,
                "pop_score": pop_val,
            })

        base_id = arch_id.split(",")[0].strip()
        if not base_id or base_id.lower() in BLOCKED_NOISE_BASE_IDENTS:
            continue
        raw_t = str(r.get("title") or base_id)
        is_rnf = base_id.lower() == "rnf-movies"
        has_pkg_hint = bool(re.search(r"(?i)(?:rnf-movies|dune|dina|indiana|trilog|quadrilog|saga|collection|pack|boxset|complete|1984|2021|2024)", f"{base_id} {raw_t}"))
        prio_val = 2 if is_rnf else (1 if has_pkg_hint else 0)
        prev = base_idents.get(base_id)
        if prev is None:
            base_idents[base_id] = {
                "base_ident": base_id,
                "sample_title": raw_t,
                "priority": prio_val,
                "pop_score": float(r.get("popularity_score") or 0.0),
            }
        else:
            prev["priority"] = max(prev["priority"], prio_val)
            prev["pop_score"] = max(prev["pop_score"], float(r.get("popularity_score") or 0.0))

    for mid in tmdb_versions:
        tmdb_versions[mid].sort(key=lambda x: (x["quality_score"], x["pop_score"]), reverse=True)

    unscanned_entries = [
        x for x in base_idents.values()
        if x["base_ident"] not in scanned_checkpoint or x["priority"] >= 2
    ]
    if not unscanned_entries:
        print("  Svi aktivni zapisi u katalogu su već prošli provjeru — resetiranje checkpointa za novi ciklus!", flush=True)
        scanned_checkpoint.clear()
        unscanned_entries = list(base_idents.values())

    candidates = sorted(
        unscanned_entries,
        key=lambda x: (x["priority"], x["pop_score"]),
        reverse=True,
    )[:max_items]

    print(
        f"  Aktivnih jedinstvenih stavki: {len(base_idents)} | Već provjereno (checkpoint): {len(scanned_checkpoint)} | "
        f"Odabrano u ovom prolazu: {len(candidates)}...",
        flush=True,
    )

    bundles_detected = [0]
    new_movies_added = [0]
    upgraded_movies = [0]

    def process_bundle_file(base_ident, arch_md, sample_title, best, sibling_videos):
        is_rnf = base_ident.lower() == "rnf-movies"
        if time.monotonic() > deadline_ts:
            return False
        if not best or float(best.get("size_mb") or 0) > MAX_HD_FILE_SIZE_MB:
            return False
        if best["stream_url"] in existing_stream_urls:
            return False
        if JUNK_NOISE_RE.search(best["filename"]) or EXTRA_BUNDLE_NOISE_RE.search(best["filename"]):
            return False
        if BLOCKED_LGBT_RE.search(f"{base_ident} {best['filename']} {sample_title}"):
            return False

        raw_stem = os.path.splitext(os.path.basename(unquote(best["filename"])))[0]
        if RANDOM_HASH_STEM_RE.match(raw_stem):
            return False
        fn_stem = re.sub(r"(?i)\.ia$", "", raw_stem).strip()
        fn_stem_low = re.sub(r"\s+", " ", fn_stem).strip().lower()

        if fn_stem_low.startswith("shit "):
            return False

        direct_tmdb_id = None
        imdb_id, title_candidates, parsed_y = extract_candidates_for_file(
            base_ident, {}, best, arch_md, allow_item_fallback=False
        )

        # 1) Izravno mapiranje poznatih kratkih / posebnih naslova (9, F1 2025, Interstellar 2014, Avatar 3, HP...)
        if fn_stem_low in SPECIAL_EXACT_STEM_TMDB:
            direct_tmdb_id, sp_title, sp_year = SPECIAL_EXACT_STEM_TMDB[fn_stem_low]
            title_candidates = [sp_title]
            parsed_y = sp_year

        # 2) Uklanjanje godine iz sredine naziva (npr. 'Harry Potter 2001 and the Philosophers Stone' -> 'Harry Potter and the Philosophers Stone')
        inline_clean, inline_y = clean_inline_year_candidates(fn_stem)
        if inline_clean and len(inline_clean) >= 4 and inline_clean.lower() not in {t.lower() for t in title_candidates}:
            title_candidates.insert(0, inline_clean)
        if not parsed_y and inline_y:
            parsed_y = inline_y

        # 3) Dopusti naslove >= 2 znaka ako postoji točna godina (npr. 'F1 2025')
        min_len_allowed = 2 if (parsed_y > 0 or direct_tmdb_id) else 4
        title_candidates = [
            t for t in title_candidates
            if len(t.strip()) >= min_len_allowed and not EXTRA_BUNDLE_NOISE_RE.search(t)
        ]

        if re.search(r"(?i)\bdune\s*2\b", fn_stem):
            if "Dune: Part Two" not in title_candidates:
                title_candidates.insert(0, "Dune: Part Two")
            if not parsed_y:
                parsed_y = 2024

        used_container_probe = False
        if not direct_tmdb_id and not imdb_id and (not title_candidates or parsed_y == 0):
            c_title, c_year = probe_video_container_title(best.get("stream_url") or "")
            if c_title and not EXTRA_BUNDLE_NOISE_RE.search(c_title):
                if re.match(r"^tt\d{7,8}$", c_title, re.I):
                    imdb_id = c_title.lower()
                elif len(c_title.strip()) >= 4 and c_title.lower() not in {t.lower() for t in title_candidates}:
                    title_candidates.insert(0, c_title)
                if not parsed_y and c_year:
                    parsed_y = c_year
                used_container_probe = True

        if not direct_tmdb_id and not imdb_id and not title_candidates:
            if is_rnf:
                print(f"  [RNF-SKIP] Nema kandidata naslova za: {best['filename']}", flush=True)
            return False

        mid = direct_tmdb_id
        if not mid:
            chosen_hit = lookup_tmdb_by_imdb_id(imdb_id) if imdb_id else None
            if chosen_hit is None and title_candidates:
                chosen_hit = search_tmdb_by_filename_title(title_candidates, parsed_y)
            if chosen_hit is None:
                if is_rnf:
                    print(f"  [RNF-SKIP] TMDB nije našao pogodak za {title_candidates} (y={parsed_y})", flush=True)
                return False
            mid = int(chosen_hit["id"])

        save_archive_id = f"{base_ident},tmdb-{mid}"

        with mem_lock:
            if save_archive_id in existing_archive_ids or best["stream_url"] in existing_stream_urls:
                return False

        details = get_tmdb_movie_details(mid)
        if not isinstance(details, dict) or not details.get("poster_path"):
            return False

        full_blob = " ".join(
            str(x) for x in [
                base_ident,
                best.get("filename") or "",
                details.get("orig_title") or "",
                details.get("hr_title") or "",
                details.get("overview_hr") or "",
            ] if x
        )
        if (
            BLOCKED_LGBT_RE.search(full_blob)
            or PRO_WRESTLING_AND_PPV_RE.search(full_blob)
            or DOCTOR_WHO_RE.search(full_blob)
            or EXTRA_BUNDLE_NOISE_RE.search(full_blob)
        ):
            return False

        concert_mtype, concert_genres = classify_concert_route(details, arch_md, base_ident, best["filename"], sample_title)
        if concert_mtype == "concert" and NON_CONCERT_KIDS_OR_STAGE_RE.search(full_blob):
            concert_mtype, concert_genres = None, None
        target_media_type = concert_mtype or "movie"

        if target_media_type == "movie" and not is_allowed_mainstream_production(details):
            return False
        if not is_allowed_east_asian_movie(details, target_media_type):
            return False

        g_ids_set = set(details.get("genre_ids") or [])
        if target_media_type == "movie" and 99 in g_ids_set and not (g_ids_set & (NARRATIVE_GENRE_IDS - {10770})):
            return False

        rel_year = extract_year_from_text(details.get("release_date") or "") or parsed_y
        if target_media_type == "movie" and 0 < rel_year < MIN_MOVIE_YEAR:
            if rel_year < ABSOLUTE_MIN_CLASSIC_YEAR or not is_pre_1970_cinema_classic_or_blockbuster(details):
                return False

        arch_rt = int(best.get("duration_mins") or 0)
        tmdb_rt = int(details.get("runtime") or 0)
        is_ext_cut = bool(EXTENDED_CUT_TAG_RE.search(f"{base_ident} {best['filename']}"))
        if tmdb_rt >= 65 and arch_rt > 0:
            max_mult = 1.75 if is_ext_cut else 1.45
            max_rt_allowed = min(275, int(tmdb_rt * max_mult))
            if not (int(tmdb_rt * 0.72) <= arch_rt <= max_rt_allowed):
                if is_rnf:
                    print(f"  [RNF-SKIP] Runtime mismatch '{details['hr_title']}': arch={arch_rt}m vs tmdb={tmdb_rt}m", flush=True)
                return False
        elif 0 < arch_rt < 45:
            return False

        expected_titles = list({details["orig_title"], details["hr_title"], details.get("en_title", "")} | set(title_candidates) - {""})
        effective_fn = title_candidates[0] if (used_container_probe and title_candidates) else best["filename"]
        if not imdb_id and not is_rnf and not direct_tmdb_id:
            if has_sequel_number_mismatch(expected_titles, effective_fn, ""):
                return False
            clean_stem_id = os.path.splitext(os.path.basename(effective_fn))[0]
            ok, _ = validate_movie_match(
                clean_stem_id,
                {"title": clean_stem_id},
                arch_rt,
                details,
                expected_titles,
                rel_year,
                require_credits=False,
                chosen_filename=effective_fn,
                chosen_size_mb=best["size_mb"],
            )
            if not ok:
                return False

        if target_media_type == "movie":
            if has_non_original_dub_audio({}, base_ident, best["stream_url"], "", details.get("original_language", ""), tmdb_details=details):
                return False

        if not verify_stream_url_playable(best["stream_url"]):
            return False

        q_score = best.get("quality_score") or compute_true_quality_score(
            best["filename"],
            best.get("size_mb", 0),
            arch_rt,
            best.get("width", 0),
            best.get("height", 0),
            best.get("is_derivative", False),
        )
        pop_score = compute_hollywood_popularity_score(details, rel_year, q_score)
        norm_t = normalize_for_exact_title_compare(details["hr_title"])
        ty_key = (norm_t, rel_year)
        replaced_arch_id = None

        with mem_lock:
            if save_archive_id in existing_archive_ids or best["stream_url"] in existing_stream_urls:
                return False
            if target_media_type == "concert":
                if mid in seen_concert_tmdb_ids or (norm_t and ty_key in seen_concert_title_years):
                    return False
                existing_archive_ids.add(save_archive_id)
                existing_stream_urls.add(best["stream_url"])
                seen_concert_tmdb_ids.add(mid)
                if norm_t:
                    seen_concert_title_years.add(ty_key)
            else:
                existing_vers = tmdb_versions.setdefault(mid, [])
                if not existing_vers and norm_t and ty_key in seen_title_years:
                    return False
                if len(existing_vers) >= MAX_VERSIONS_PER_MOVIE:
                    weakest = existing_vers[-1]
                    if q_score <= weakest["quality_score"]:
                        if is_rnf:
                            print(f"  [RNF-SKIP] Već imamo {MAX_VERSIONS_PER_MOVIE} bolje verzije za '{details['hr_title']}' (Q:{q_score} <= {weakest['quality_score']})", flush=True)
                        return False
                    replaced_arch_id = weakest["archive_id"]
                    existing_vers.pop()

                existing_archive_ids.add(save_archive_id)
                existing_stream_urls.add(best["stream_url"])
                seen_tmdb_ids.add(mid)
                existing_vers.append({
                    "archive_id": save_archive_id,
                    "quality_score": q_score,
                    "pop_score": pop_score,
                })
                existing_vers.sort(key=lambda x: (x["quality_score"], x["pop_score"]), reverse=True)
                if norm_t:
                    seen_title_years.add(ty_key)

        if replaced_arch_id:
            supabase_deactivate_archive_id(replaced_arch_id)

        genres = concert_genres if target_media_type == "concert" else determine_primary_genres(
            details["genre_ids"],
            details["companies"],
            details["orig_title"],
            details["hr_title"],
            details["overview_hr"],
            None,
            orig_lang=details.get("original_language", ""),
            countries=details.get("countries"),
            rel_year=rel_year,
            vote_average=details.get("vote_average", 0.0),
            has_backdrop=bool(details.get("backdrop_path")),
        )[:3]

        rows = [{
            "archive_id": save_archive_id,
            "tmdb_id": mid,
            "title": details["hr_title"],
            "media_type": target_media_type,
            "genres": genres,
            "release_year": rel_year,
            "rating": sanitize_tmdb_rating(details),
            "popularity_score": pop_score,
            "description_hr": details["overview_hr"],
            "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
            "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
            "stream_url": best["stream_url"],
            "is_featured": target_media_type == "movie" and details["vote_average"] >= 7.8 and 16 not in details["genre_ids"],
            "is_valid": True,
            "tmdb_runtime": tmdb_rt,
            "archive_runtime": arch_rt,
        }]

        is_mp4_only = best["filename"].lower().endswith((".mp4", ".m4v"))
        if not is_mp4_only:
            mp4_alt = pick_best_mp4_alternative(sibling_videos, exclude_url=best["stream_url"])
            if mp4_alt and mp4_alt.get("stream_url") and f"{save_archive_id},mp4" not in existing_archive_ids:
                alt_q = mp4_alt.get("quality_score") or max(10, q_score - 5)
                alt_pop = compute_hollywood_popularity_score(details, rel_year, alt_q)
                with mem_lock:
                    existing_archive_ids.add(f"{save_archive_id},mp4")
                    existing_stream_urls.add(mp4_alt["stream_url"])
                rows.append({
                    "archive_id": f"{save_archive_id},mp4",
                    "tmdb_id": mid,
                    "title": details["hr_title"],
                    "media_type": target_media_type,
                    "genres": genres,
                    "release_year": rel_year,
                    "rating": sanitize_tmdb_rating(details),
                    "popularity_score": alt_pop,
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
        with mem_lock:
            if replaced_arch_id:
                upgraded_movies[0] += 1
            else:
                new_movies_added[0] += 1
        tag_lbl = "NADOGRADNJA VERZIJE" if replaced_arch_id else "IZDVOJENO IZ PAKETA"
        print(
            f"  + [{tag_lbl}] {details['hr_title']} ({rel_year}) "
            f"<- '{base_ident}' / [{os.path.basename(best['filename'])}] -> {genres}",
            flush=True,
        )
        return True

    def inspect_item(entry):
        if time.monotonic() > deadline_ts:
            return
        base_ident = entry["base_ident"]
        is_rnf = base_ident.lower() == "rnf-movies"
        sample_title = entry["sample_title"]
        videos, arch_md = get_archive_item_details(base_ident, min_size_mb=MIN_HD_FILE_SIZE_MB, allow_mkv=True)
        with mem_lock:
            scanned_checkpoint.add(base_ident)
        if not videos or len(videos) < 2:
            return
        ep_hits = sum(1 for v in videos if EPISODE_MARKER_RE.search(v.get("filename") or ""))
        if ep_hits >= 3 and not is_rnf:
            return
        grouped = detect_distinct_films_in_archive_item(videos, base_ident=base_ident)
        if len(grouped) < 2:
            return
        with mem_lock:
            bundles_detected[0] += 1
        for best_vid, sib_grp in grouped:
            if time.monotonic() > deadline_ts:
                break
            process_bundle_file(base_ident, arch_md, sample_title, best_vid, sib_grp)

    pool = ThreadPoolExecutor(max_workers=12)
    try:
        for start_i in range(0, len(candidates), 24):
            if time.monotonic() > deadline_ts - 30:
                break
            chunk = candidates[start_i:start_i + 24]
            futs = [pool.submit(inspect_item, c) for c in chunk]
            try:
                for fut in as_completed(futs, timeout=45):
                    try:
                        fut.result(timeout=1)
                    except Exception:
                        pass
            except Exception:
                for f in futs:
                    f.cancel()

            if (start_i // 24 + 1) % 5 == 0:
                save_bundle_checkpoint(scanned_checkpoint)
                print(
                    f"  ... Provjereno {min(start_i + 24, len(candidates))}/{len(candidates)} stavki "
                    f"(checkpoint ukupno: {len(scanned_checkpoint)}, paketa: {bundles_detected[0]}, novih filmova: {new_movies_added[0]})...",
                    flush=True,
                )
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    save_bundle_checkpoint(scanned_checkpoint)
    print(
        f"=== [MULTI-FILM BUNDLE UNPACKER v2.3] Gotovo! Paketa s više filmova: {bundles_detected[0]} | "
        f"Novih zasebnih filmova: {new_movies_added[0]} | Nadograđenih verzija: {upgraded_movies[0]} | "
        f"Ukupno provjereno kroz checkpoint: {len(scanned_checkpoint)}/{len(base_idents)}. ===",
        flush=True,
    )

    if new_movies_added[0] > 0:
        if os.environ.get("PIPELINE_MANAGED", "").strip() == "1":
            print("  ℹ [PIPELINE_MANAGED=1] Novi nastavci će ući u franšize u koraku sync-franchises nakon audita.", flush=True)
        else:
            print("  -> Pokrećem sinkronizaciju franšiza kako bi svi novootkriveni nastavci ušli u franšize...", flush=True)
            run_franchises_sync()


if __name__ == "__main__":
    unpack_multi_film_bundles()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
