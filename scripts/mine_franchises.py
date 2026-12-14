import os
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import unquote

import requests
import requests.api

socket.setdefaulttimeout(15)

_ORIG_SESSION_REQUEST = requests.Session.request
_ORIG_API_REQUEST = requests.api.request


def _enforced_timeout_request(self, method, url, *args, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (6, 25)
        return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)
    t = kwargs.get("timeout")
    if t is None or (isinstance(t, (int, float)) and t < 6):
        kwargs["timeout"] = (5, 12)
    return _ORIG_SESSION_REQUEST(self, method, url, *args, **kwargs)


def _enforced_api_request(method, url, **kwargs):
    if "supabase.co" in str(url):
        kwargs["timeout"] = (6, 25)
        return _ORIG_API_REQUEST(method, url, **kwargs)
    t = kwargs.get("timeout")
    if t is None or (isinstance(t, (int, float)) and t < 6):
        kwargs["timeout"] = (5, 12)
    return _ORIG_API_REQUEST(method, url, **kwargs)


requests.Session.request = _enforced_timeout_request
requests.api.request = _enforced_api_request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sync_common import (
    is_archive_outage_active,
    verify_archive_org_available,
    TMDB_API_KEY,
    TMDB_BASE,
    TMDB_IMG_BACKDROP,
    TMDB_IMG_POSTER,
    clean_filename_to_title,
    compute_hollywood_popularity_score,
    compute_true_quality_score,
    determine_primary_genres,
    extract_year_from_text,
    fetch_existing_catalog_state,
    get_archive_item_details,
    get_tmdb_movie_details,
    has_sequel_number_mismatch,
    is_foreign_dub_without_english,
    is_future_release,
    normalize_for_exact_title_compare,
    pick_best_mp4_alternative,
    pick_best_video_file,
    probe_video_container_title,
    read_stream_head_and_tail,
    safe_get,
    supabase_patch_row,
    supabase_upsert,
    validate_movie_match,
    verify_stream_url_playable,
)
from sync_franchises import (
    CURATED_HOLLYWOOD_FRANCHISES,
    EXTRA_FRANCHISE_TMDB_IDS,
    is_live_action_feature,
    resolve_collection_id_by_name,
    run_franchises_sync,
)
from mine_hidden_hd_movies import (
    extract_candidates_for_file,
    group_multi_movie_files,
    lookup_tmdb_by_imdb_id,
    search_tmdb_by_filename_title,
)
from unpack_existing_packages import unpack_existing_packages

mem_lock = threading.RLock()

MAX_MINE_DURATION_SECONDS = 30 * 60
MIN_HD_FILE_SIZE_MB = 260
DEFAULT_MAX_FILE_SIZE_MB = 12000
EPIC_MAX_FILE_SIZE_MB = 38000
MIN_ITEM_SIZE_BYTES = 270_000_000

PART2_ONLY_RE = re.compile(r"(?i)(?:^|[\s._(\[-])(?:part|pt|disc|disk|cd|side)[\s._-]*([2-9])\b")
PART1_MARKER_RE = re.compile(r"(?i)(?:^|[\s._(\[-])(?:part|pt|disc|disk|cd|side)[\s._-]*1\b")
EPISODE_MARKER_RE = re.compile(
    r"(?i)(?:\b\d{1,2}x(?!264\b|265\b|480\b|540\b|576\b|720\b|1080\b)\d{2,3}\b|\bs\d{1,2}e\d{1,3}\b|\bseason\s*\d+\b|\bepisode\s*\d+\b)"
)
JUNK_NOISE_RE = re.compile(
    r"(?i)(?:\b(?:trailer|sample|teaser|cam|hdcam|camrip|ts|hdts|tc|telesync|telecine|featurette|parody|rifftrax|"
    r"commentary|walkthrough|longplay|gameplay|playthrough|speedrun|podcast|vlog|karaoke|review|reaction|recap|"
    r"appendices|book[\s._-]*edit|fan[\s._-]*edit|clipchamp|smeg[\s._-]*outs|smeg[\s._-]*ups|outtakes|gag[\s._-]*reel|"
    r"movie[\s._-]*length|svengoolie)\b|"
    r"making[\s._-]+of|making[\s._-]+off|behind[\s._-]+the[\s._-]+scenes)"
)

DOUBLE_FEATURE_MASHUP_RE = re.compile(
    r"(?i)(?:\b[a-z0-9][a-z0-9'\s:.-]{2,45}\s+(?:and|&|\+)\s+[a-z0-9][a-z0-9'\s:.-]{2,45}\s+full[\s._-]*(?:movie|film)\b)"
)
EXPLICIT_DUB_RE = re.compile(
    r"(?i)(?:^|[\s._(\[-])(?:lat|latino|castellano|doblado|espanol|español|audio[\s._-]*esp|"
    r"dublado|vff|vfq|truefrench|italian[\s._-]*dub|german[\s._-]*dub|russian[\s._-]*dub|"
    r"hindi[\s._-]*dub|lektor|dubbed)(?:$|[\s._)\]-])"
)
FOREIGN_TAG_RE = re.compile(
    r"(?i)(?:^|[\s._(\[-])(?:esp|spa|spanish|french|fra|fre|italian|ita|german|ger|deu|deutsch|"
    r"russian|rus|portuguese|por|pt[\s._-]*br|hindi|hin|tamil|telugu|turkish|tur|arabic|ara|"
    r"polish|pol|pl|dutch|nld|swedish|swe|korean|kor|japanese|jap|jpn|chinese|chi|mandarin|cantonese|valencian|catalan)(?:$|[\s._)\]-])"
)
ENGLISH_OR_DUAL_RE = re.compile(
    r"(?i)(?:^|[\s._(\[-])(?:eng|english|dual|dual[\s._-]*audio|multi|multi[\s._-]*audio|vostfr|ensub|ensubbed|subbed|subs|subtitles)(?:$|[\s._)\]-])"
)
SITE_PREFIX_RE = re.compile(r"(?i)^(?:sanet\.st|www\.[a-z0-9\-]+\.[a-z]{2,4})[\s._-]+")


def has_non_original_dub(arch_md, ident, filename, raw_title, orig_lang):
    if is_foreign_dub_without_english(arch_md, ident, filename, orig_lang):
        return True
    fn_clean = unquote(str(filename or ""))
    combined = f"{ident} {fn_clean} {raw_title}"
    lang_norm = (orig_lang or "").lower()

    if EXPLICIT_DUB_RE.search(combined) and not re.search(r"(?i)\b(?:dual|multi)\b", combined):
        return True
    if lang_norm == "en":
        if FOREIGN_TAG_RE.search(combined) and not ENGLISH_OR_DUAL_RE.search(combined):
            return True
    elif lang_norm:
        if lang_norm != "pl" and re.search(r"(?i)(?:^|[\s._(\[-])(?:pl|pol|polish)(?:$|[\s._)\]-])", combined):
            if not ENGLISH_OR_DUAL_RE.search(combined):
                return True
        if lang_norm != "es" and re.search(r"(?i)(?:^|[\s._(\[-])(?:esp|spa|spanish|lat)(?:$|[\s._)\]-])", combined):
            if not ENGLISH_OR_DUAL_RE.search(combined):
                return True
    return False


def choose_streamable_video(videos, max_size_mb):
    valid_sized = [v for v in videos if MIN_HD_FILE_SIZE_MB <= float(v.get("size_mb") or 0) <= max_size_mb]
    if not valid_sized:
        return None
    mp4_vids = [v for v in valid_sized if str(v.get("filename") or "").lower().endswith((".mp4", ".m4v"))]
    if mp4_vids:
        best_mp4 = pick_best_video_file(mp4_vids)
        if best_mp4:
            return best_mp4
    return pick_best_video_file(valid_sized)


def fetch_missing_franchise_targets(seen_tmdb_ids, deadline_ts):
    """Prikuplja sve nedostajuće igrane dijelove iz svih kuriranih franšiza."""
    missing_targets = []
    seen_target_mids = set()
    seen_resolved_cids = set()

    def load_collection_parts(entry):
        if time.monotonic() > deadline_ts:
            return "", 0, []
        cid, cname, _, en_hint = entry
        resolved_cid = int(cid or 0)
        if resolved_cid <= 0 and en_hint:
            resolved_cid = resolve_collection_id_by_name(en_hint)
        if resolved_cid <= 0:
            return cname, 0, []

        data = safe_get(
            f"{TMDB_BASE}/collection/{resolved_cid}",
            {"api_key": TMDB_API_KEY, "language": "en-US"},
        )
        parts = (data or {}).get("parts") or []
        mids = []
        for p in parts:
            if not is_future_release(p.get("release_date") or ""):
                mids.append(int(p.get("id") or 0))
        for em in EXTRA_FRANCHISE_TMDB_IDS.get(resolved_cid, []):
            if em not in mids:
                mids.append(em)
        return cname, resolved_cid, [m for m in mids if m > 0]

    with ThreadPoolExecutor(max_workers=6) as pool:
        for cname, resolved_cid, mids in pool.map(load_collection_parts, CURATED_HOLLYWOOD_FRANCHISES):
            if resolved_cid <= 0 or resolved_cid in seen_resolved_cids:
                continue
            seen_resolved_cids.add(resolved_cid)
            for mid in mids:
                if mid not in seen_tmdb_ids and mid not in seen_target_mids:
                    seen_target_mids.add(mid)
                    missing_targets.append((cname, mid))

    return missing_targets


def search_archive_candidates_for_movie(details, imdb_id, franchise_name=""):
    """Brza kombinirana pretraga na Archive.org-u (spojeni OR upiti + paralelni dohvat)."""
    rel_year = extract_year_from_text(details.get("release_date") or "")
    orig_t = (details.get("orig_title") or "").strip()
    en_t = (details.get("en_title") or "").strip()

    title_variants = []
    for t in (orig_t, en_t):
        cleaned = re.sub(r"[^\w\s:'\-&]", " ", t).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if len(cleaned) >= 2 and cleaned.lower() not in {x.lower() for x in title_variants}:
            title_variants.append(cleaned)
        no_colon = re.sub(r"[:\-–—]", " ", cleaned)
        no_colon = re.sub(r"\s+", " ", no_colon).strip()
        if len(no_colon) >= 2 and no_colon.lower() not in {x.lower() for x in title_variants}:
            title_variants.append(no_colon)
        if ":" in cleaned:
            sub_t = cleaned.split(":", 1)[1].strip()
            if len(sub_t) >= 6 and sub_t.lower() not in {x.lower() for x in title_variants}:
                title_variants.append(sub_t)

    or_clauses = []
    if imdb_id:
        or_clauses.append(f'"{imdb_id}"')
    for tv in title_variants[:3]:
        slug_part = re.sub(r"[^a-z0-9]+", "*", tv.lower()).strip("*")
        or_clauses.append(f'title:"{tv}"')
        if len(slug_part) >= 4:
            or_clauses.append(f'identifier:*{slug_part}*')
        if rel_year > 0:
            or_clauses.append(f'("{tv}" AND "{rel_year}")')

    queries = []
    if or_clauses:
        queries.append(
            f'mediatype:(movies OR data OR texts OR software OR opensource OR web) AND ({" OR ".join(or_clauses)}) '
            f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO *] '
            f'AND -subject:trailer AND -subject:news AND -subject:"video games" AND -subject:television'
        )

    base_franchise = ""
    if ":" in (en_t or orig_t):
        base_franchise = (en_t or orig_t).split(":", 1)[0].strip()
    elif franchise_name:
        m_en = re.search(r"\(([^)]+)\)", franchise_name)
        base_franchise = (m_en.group(1) if m_en else franchise_name).strip()
    if len(base_franchise) >= 4:
        queries.append(
            f'mediatype:(movies OR data OR texts OR software OR opensource OR web) AND "{base_franchise}" '
            f'AND (trilogy OR collection OR saga OR boxset OR complete OR extended OR 1080p) '
            f'AND item_size:[{MIN_ITEM_SIZE_BYTES} TO *] '
            f'AND -subject:trailer AND -subject:news AND -subject:"video games"'
        )

    def _run_q(q_str):
        data = safe_get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": q_str,
                "fl[]": ["identifier", "title", "year", "downloads", "subject"],
                "sort[]": "downloads desc",
                "rows": 20,
                "output": "json",
            },
        )
        return (data or {}).get("response", {}).get("docs", [])

    docs_by_ident = {}
    if len(queries) == 1:
        for doc in _run_q(queries[0]):
            ident = (doc.get("identifier") or "").strip()
            if ident and ident not in docs_by_ident:
                docs_by_ident[ident] = doc
    elif queries:
        with ThreadPoolExecutor(max_workers=2) as qpool:
            for doc_list in qpool.map(_run_q, queries[:2]):
                for doc in doc_list:
                    ident = (doc.get("identifier") or "").strip()
                    if ident and ident not in docs_by_ident:
                        docs_by_ident[ident] = doc

    return sorted(
        docs_by_ident.values(),
        key=lambda d: float(d.get("downloads") or 0),
        reverse=True,
    )[:14]


def mine_franchises():
    start_ts = time.monotonic()
    deadline_ts = start_ts + MAX_MINE_DURATION_SECONDS
    print("=== [FRANCHISE MINER v4.1] Ciljano rudarenje nedostajućih dijelova + trilogija/paketa ===", flush=True)
    if not verify_archive_org_available(max_rounds=3, pause_between_rounds=12.0):
        return

    existing_archive_ids, seen_tmdb_ids, seen_title_years, all_movie_rows = fetch_existing_catalog_state("movie")
    _, seen_cartoon_tmdb_ids, _, all_cartoon_rows = fetch_existing_catalog_state("cartoon")
    seen_tmdb_ids = set(seen_tmdb_ids) | (set(seen_cartoon_tmdb_ids) & {12180})
    all_movie_rows = list(all_movie_rows) + [c for c in all_cartoon_rows if int(c.get("tmdb_id") or 0) == 12180]
    disabled_by_tmdb = {}
    for r in all_movie_rows:
        if not r.get("is_valid", True):
            r_mid = int(r.get("tmdb_id") or 0)
            r_url = str(r.get("stream_url") or "")
            if r_mid > 0 and r_url.startswith("http") and r_mid not in seen_tmdb_ids:
                is_mp4 = 1 if r_url.lower().split("?")[0].endswith((".mp4", ".m4v")) else 0
                prev = disabled_by_tmdb.get(r_mid)
                if prev is None or is_mp4 > prev[0]:
                    disabled_by_tmdb[r_mid] = (is_mp4, r)
    disabled_by_tmdb = {k: v[1] for k, v in disabled_by_tmdb.items()}

    missing_targets = fetch_missing_franchise_targets(seen_tmdb_ids, deadline_ts - 300)

    print(
        f"  Aktivnih filmova u bazi: {len(seen_tmdb_ids)} (ugašenih u pričuvi: {len(disabled_by_tmdb)}) | "
        f"Pronađeno {len(missing_targets)} nedostajućih nastavaka za pretragu.",
        flush=True,
    )

    added_count = [0]
    reactivated_count = [0]
    checked_count = [0]

    def mine_single_sequel(idx_target):
        idx, (franchise_name, mid) = idx_target
        if time.monotonic() > deadline_ts:
            return

        # Prvo provjeri postoji li film već u bazi kao ugašen (is_valid=False) s ispravnim streamom
        disabled_row = disabled_by_tmdb.get(mid)
        if disabled_row and verify_stream_url_playable(disabled_row["stream_url"]):
            with mem_lock:
                if mid in seen_tmdb_ids:
                    return
                seen_tmdb_ids.add(mid)
                reactivated_count[0] += 1
            supabase_patch_row("catalog_items", disabled_row["id"], {"is_valid": True})
            print(
                f"  ↻ [REAKTIVIRAN | {franchise_name}] {disabled_row.get('title')} "
                f"({disabled_row.get('release_year') or ''}) [id:{disabled_row['id']}]",
                flush=True,
            )
            return

        details = get_tmdb_movie_details(mid)
        if not details or not details.get("poster_path"):
            return
        if not is_live_action_feature(details, mid):
            return
        if is_future_release(details.get("release_date") or ""):
            return

        rel_year = extract_year_from_text(details.get("release_date") or "")
        tmdb_rt = int(details.get("runtime") or 0)
        max_size_for_movie = EPIC_MAX_FILE_SIZE_MB if tmdb_rt >= 145 else DEFAULT_MAX_FILE_SIZE_MB

        ext_data = safe_get(f"{TMDB_BASE}/movie/{mid}/external_ids", {"api_key": TMDB_API_KEY})
        imdb_id = str((ext_data or {}).get("imdb_id") or "").strip().lower()

        candidate_docs = search_archive_candidates_for_movie(details, imdb_id, franchise_name=franchise_name)
        with mem_lock:
            checked_count[0] += 1
            if checked_count[0] % 25 == 0:
                print(
                    f"  ... Provjereno {checked_count[0]}/{len(missing_targets)} nastavaka (pronađeno novih: {added_count[0]})...",
                    flush=True,
                )

        if not candidate_docs:
            return

        expected_titles = list({
            details.get("orig_title") or "",
            details.get("hr_title") or "",
            details.get("en_title") or "",
        } - {""})

        best_candidate_bundle = None

        for doc in candidate_docs:
            if time.monotonic() > deadline_ts:
                break
            ident = doc.get("identifier") or ""
            if not ident or ident in existing_archive_ids:
                continue
            if ident.lower().startswith(("youtube-", "yt-")):
                continue

            raw_title = doc.get("title") or ident
            if isinstance(raw_title, list):
                raw_title = raw_title[0]
            clean_raw_title = SITE_PREFIX_RE.sub("", str(raw_title)).strip()

            blob = f"{ident} {clean_raw_title} {doc.get('subject') or ''}"
            if (
                EPISODE_MARKER_RE.search(blob)
                or JUNK_NOISE_RE.search(blob)
                or EXPLICIT_DUB_RE.search(blob)
                or DOUBLE_FEATURE_MASHUP_RE.search(blob)
            ):
                continue

            videos, arch_md = get_archive_item_details(ident, min_size_mb=MIN_HD_FILE_SIZE_MB, allow_mkv=True)
            if not videos:
                continue

            ep_hits = sum(1 for v in videos if EPISODE_MARKER_RE.search(v.get("filename") or ""))
            if ep_hits >= 2:
                continue

            stems = {os.path.splitext(os.path.basename(v.get("filename") or ""))[0].lower() for v in videos}
            # Ako je item višečlani paket/trilogija (npr. The Hobbit Trilogy), pronađi traženi film po imenu datoteke unutar paketa
            if len(stems) > 3:
                expected_norms = [normalize_for_exact_title_compare(t) for t in expected_titles if t]
                matched_pkg_vids = []
                for v in videos:
                    v_sz = float(v.get("size_mb") or 0)
                    if not (MIN_HD_FILE_SIZE_MB <= v_sz <= max_size_for_movie):
                        continue
                    fn_c = SITE_PREFIX_RE.sub("", os.path.basename(v.get("filename") or "")).strip()
                    p_t, p_y = clean_filename_to_title(fn_c, fallback_to_stem=True)
                    n_fn = normalize_for_exact_title_compare(p_t)
                    if n_fn and any(en and (en == n_fn or (len(en) >= 5 and en in n_fn)) for en in expected_norms):
                        if rel_year <= 0 or p_y <= 0 or abs(p_y - rel_year) <= 1:
                            matched_pkg_vids.append(v)
                if not matched_pkg_vids:
                    continue
                best = choose_streamable_video(matched_pkg_vids, max_size_for_movie)
                is_part1 = False
                if not best:
                    continue
                save_ident = f"{ident},tmdb-{mid}"
                if save_ident in existing_archive_ids:
                    continue
                arch_rt = int(best.get("duration_mins") or 0)
                if tmdb_rt >= 65 and arch_rt > 0 and not (int(tmdb_rt * 0.78) <= arch_rt <= int(tmdb_rt * 1.45)):
                    continue
                if not verify_stream_url_playable(best["stream_url"]):
                    continue
                q_score = best.get("quality_score") or compute_true_quality_score(
                    best["filename"], best.get("size_mb", 0), arch_rt, best.get("width", 0), best.get("height", 0), best.get("is_derivative", False)
                )
                is_mp4 = 1 if best["filename"].lower().endswith((".mp4", ".m4v")) else 0
                rank_key = (is_mp4, q_score, float(best.get("size_mb") or 0))
                if best_candidate_bundle is None or rank_key > best_candidate_bundle[0]:
                    best_candidate_bundle = (rank_key, save_ident, best, matched_pkg_vids, q_score, arch_rt)
                continue

            part1_videos = [v for v in videos if PART1_MARKER_RE.search(v.get("filename") or "")]
            is_part1 = bool(part1_videos)
            if is_part1:
                best = choose_streamable_video(part1_videos, max_size_for_movie)
            else:
                non_part2 = [v for v in videos if not PART2_ONLY_RE.search(v.get("filename") or "")]
                best = choose_streamable_video(non_part2, max_size_for_movie) if non_part2 else None

            if not best or float(best.get("size_mb") or 0) > max_size_for_movie:
                continue
            if JUNK_NOISE_RE.search(best["filename"]) or DOUBLE_FEATURE_MASHUP_RE.search(best["filename"]):
                continue

            arch_rt = int(best.get("duration_mins") or 0)
            if arch_rt <= 0 and tmdb_rt >= 65:
                ht_info = read_stream_head_and_tail(best["stream_url"])
                if ht_info.get("confirmed_dead"):
                    continue
                arch_rt = int(ht_info.get("container_runtime_min") or 0)
            if tmdb_rt >= 65 and arch_rt > 0:
                min_ratio = 0.44 if is_part1 else 0.78
                max_ratio = 1.38
                if not (int(tmdb_rt * min_ratio) <= arch_rt <= int(tmdb_rt * max_ratio)):
                    continue

            clean_fn = SITE_PREFIX_RE.sub("", os.path.basename(best["filename"])).strip()
            container_title, container_year = "", 0
            if has_sequel_number_mismatch(expected_titles, ident, clean_fn, clean_raw_title):
                container_title, container_year = probe_video_container_title(best["stream_url"])
                if not container_title or has_sequel_number_mismatch(expected_titles, container_title):
                    continue

            _, file_year = clean_filename_to_title(container_title or clean_fn, fallback_to_stem=True)
            if not file_year:
                file_year = container_year or extract_year_from_text(f"{ident} {clean_fn}")
            if rel_year > 0 and file_year > 0 and abs(file_year - rel_year) > 1:
                continue

            ok, _ = validate_movie_match(
                ident,
                arch_md,
                arch_rt,
                details,
                expected_titles,
                rel_year,
                require_credits=False,
                chosen_filename=container_title or clean_fn,
                chosen_size_mb=best["size_mb"],
            )
            if not ok and not container_title:
                container_title, container_year = probe_video_container_title(best["stream_url"])
                if container_title:
                    ok, _ = validate_movie_match(
                        ident,
                        arch_md,
                        arch_rt,
                        details,
                        expected_titles,
                        rel_year,
                        require_credits=False,
                        chosen_filename=container_title,
                        chosen_size_mb=best["size_mb"],
                    )
            if not ok:
                continue

            if has_non_original_dub(arch_md, ident, clean_fn, clean_raw_title, details.get("original_language", "")):
                continue

            if not verify_stream_url_playable(best["stream_url"]):
                continue

            q_score = best.get("quality_score") or compute_true_quality_score(
                best["filename"],
                best.get("size_mb", 0),
                arch_rt,
                best.get("width", 0),
                best.get("height", 0),
                best.get("is_derivative", False),
            )
            is_mp4 = 1 if best["filename"].lower().endswith((".mp4", ".m4v")) else 0
            rank_key = (is_mp4, q_score, float(best.get("size_mb") or 0))

            if best_candidate_bundle is None or rank_key > best_candidate_bundle[0]:
                best_candidate_bundle = (rank_key, ident, best, videos, q_score, arch_rt)
                if is_mp4 == 1 and q_score >= 75:
                    break

        if best_candidate_bundle is None:
            return

        _, ident, best, videos, q_score, arch_rt = best_candidate_bundle
        norm_t = normalize_for_exact_title_compare(details["hr_title"])
        ty_key = (norm_t, rel_year)

        with mem_lock:
            if ident in existing_archive_ids or mid in seen_tmdb_ids:
                return
            existing_archive_ids.add(ident)
            seen_tmdb_ids.add(mid)
            if norm_t:
                seen_title_years.add(ty_key)

        genres = determine_primary_genres(
            details["genre_ids"],
            details["companies"],
            details["orig_title"],
            details["hr_title"],
            details["overview_hr"],
            None,
        )[:3]

        pop_score = compute_hollywood_popularity_score(details, rel_year, q_score)
        is_mp4_only = best["filename"].lower().endswith((".mp4", ".m4v"))

        rows = [{
            "archive_id": ident,
            "tmdb_id": mid,
            "title": details["hr_title"],
            "media_type": "movie",
            "genres": genres,
            "release_year": rel_year,
            "rating": round(details["vote_average"], 1),
            "popularity_score": pop_score,
            "description_hr": details["overview_hr"],
            "poster_url": f"{TMDB_IMG_POSTER}{details['poster_path']}",
            "backdrop_url": f"{TMDB_IMG_BACKDROP}{details['backdrop_path']}" if details["backdrop_path"] else "",
            "stream_url": best["stream_url"],
            "is_featured": details["vote_average"] >= 7.8,
            "is_valid": True,
            "tmdb_runtime": tmdb_rt,
            "archive_runtime": arch_rt,
        }]

        if not is_mp4_only:
            mp4_alt = pick_best_mp4_alternative(videos, exclude_url=best["stream_url"])
            if mp4_alt and mp4_alt.get("stream_url") and f"{ident},mp4" not in existing_archive_ids:
                alt_q = mp4_alt.get("quality_score") or max(10, q_score - 5)
                alt_pop = compute_hollywood_popularity_score(details, rel_year, alt_q)
                with mem_lock:
                    existing_archive_ids.add(f"{ident},mp4")
                rows.append({
                    "archive_id": f"{ident},mp4",
                    "tmdb_id": mid,
                    "title": details["hr_title"],
                    "media_type": "movie",
                    "genres": genres,
                    "release_year": rel_year,
                    "rating": round(details["vote_average"], 1),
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
            added_count[0] += 1
        res_lbl = f"{best['height']}p" if best.get("height") else "SD/HD"
        print(
            f"  + [{franchise_name} | {int(best['size_mb'])}MB | {res_lbl} | Q:{q_score}] "
            f"{details['hr_title']} ({rel_year}) [{os.path.basename(best['filename'])}]",
            flush=True,
        )

    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(mine_single_sequel, item) for item in enumerate(missing_targets, start=1)]
        for fut in as_completed(futures):
            try:
                fut.result()
            except Exception:
                pass

    elapsed = (time.monotonic() - start_ts) / 60.0
    print(
        f"=== [FRANCHISE MINER v4.1] Završeno rudarenje za {elapsed:.1f} min! "
        f"Pronađeno {added_count[0]} novih + reaktivirano {reactivated_count[0]} postojećih dijelova franšiza. ===",
        flush=True,
    )

    is_pipeline_managed = os.environ.get("PIPELINE_MANAGED", "").strip() == "1"
    if is_pipeline_managed:
        print(
            "  ℹ [PIPELINE_MANAGED=1] Preskačem duplikat raspakiravanja i franšiza — "
            "slijedi centralni audit kataloga, sync_franchises i export_catalog_mirror.",
            flush=True,
        )
        return

    try:
        unpack_existing_packages()
    except Exception as e:
        print(f"  ⚠ Upozorenje kod raspakiravanja paketa nakon rudarenja franšiza: {e}", flush=True)

    try:
        print("  -> Pokrećem audit_mismatched_streams (--apply) prije povezivanja franšiza...", flush=True)
        from audit_mismatched_streams import run_audit_mismatched_streams
        orig_argv = list(sys.argv)
        sys.argv = [orig_argv[0], "--apply"]
        try:
            run_audit_mismatched_streams()
        finally:
            sys.argv = orig_argv
    except Exception as e:
        print(f"  ⚠ Upozorenje kod provjere streamova nakon rudarenja franšiza: {e}", flush=True)

    run_franchises_sync()


if __name__ == "__main__":
    mine_franchises()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
