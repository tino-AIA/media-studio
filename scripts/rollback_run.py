import json
import os
import re
import sys
from datetime import datetime, timezone
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sync_common import (
    RUN_HISTORY_CHECKPOINT_ID,
    SB_HEADERS,
    SUPABASE_SERVICE_KEY,
    SUPABASE_URL,
    flush_audit_log,
    supabase_patch_row,
)

EXCLUDED_SYSTEM_SCRIPTS = {
    "rollback_run.py",
    "export_catalog_mirror.py",
    "export_archive_layers.py",
}


def fetch_recent_runs(limit=10):
    """Učitava zadnjih 10 runova iz dnevnika runova + catalog_audit_log + last_updated_by stupca."""
    runs_by_id = {}

    # 1. Izvor A: Trajni dnevnik runova (checkpoint:run_history_v1)
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            headers=SB_HEADERS,
            params={
                "select": "description_hr",
                "archive_id": f"eq.{RUN_HISTORY_CHECKPOINT_ID}",
                "limit": 1,
            },
            timeout=(5, 15),
        )
        if r.status_code == 200:
            rows = r.json() or []
            if rows and rows[0].get("description_hr"):
                data = json.loads(rows[0]["description_hr"])
                for entry in (data.get("runs") or []):
                    rid = str(entry.get("run_id") or "").strip()
                    sname = str(entry.get("script_name") or "").strip()
                    if not rid or sname in EXCLUDED_SYSTEM_SCRIPTS:
                        continue
                    runs_by_id[rid] = {
                        "run_id": rid,
                        "script_name": sname,
                        "timestamp_utc": entry.get("timestamp_utc") or "",
                        "upserted": int(entry.get("upserted") or 0),
                        "updated": int(entry.get("updated") or 0),
                        "deactivated": int(entry.get("deactivated") or 0),
                        "restored": int(entry.get("restored") or 0),
                        "snapshots": list(entry.get("snapshots") or []),
                        "source": "run_journal",
                    }
    except Exception:
        pass

    # 2. Izvor B: Tablica catalog_audit_log (ako postoji u Supabaseu)
    try:
        r_aud = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_audit_log",
            headers=SB_HEADERS,
            params={
                "select": "id,created_at,run_id,script_name,action,catalog_row_id,archive_id,tmdb_id,title,before_state",
                "order": "id.desc",
                "limit": 2500,
            },
            timeout=(5, 15),
        )
        if r_aud.status_code == 200:
            for a in (r_aud.json() or []):
                rid = str(a.get("run_id") or "").strip()
                sname = str(a.get("script_name") or "").strip()
                if not rid or sname in EXCLUDED_SYSTEM_SCRIPTS:
                    continue
                if rid not in runs_by_id:
                    runs_by_id[rid] = {
                        "run_id": rid,
                        "script_name": sname,
                        "timestamp_utc": str(a.get("created_at") or "")[:19].replace("T", " "),
                        "upserted": 0,
                        "updated": 0,
                        "deactivated": 0,
                        "restored": 0,
                        "snapshots": [],
                        "source": "audit_log",
                    }
                rec = runs_by_id[rid]
                if rec["source"] == "audit_log":
                    act = str(a.get("action") or "").upper()
                    if act == "UPSERT":
                        rec["upserted"] += 1
                    elif act == "DEACTIVATE":
                        rec["deactivated"] += 1
                    elif act == "RESTORE":
                        rec["restored"] += 1
                    else:
                        rec["updated"] += 1
                    rec["snapshots"].append({
                        "id": a.get("catalog_row_id"),
                        "archive_id": a.get("archive_id") or "",
                        "tmdb_id": a.get("tmdb_id") or 0,
                        "title": a.get("title") or "",
                        "action": act,
                        "before": a.get("before_state"),
                    })
    except Exception:
        pass

    # 3. Izvor C: Stupac last_updated_by izravno u catalog_items (uvijek radi za zadnje izmjene!)
    try:
        r_cat = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            headers=SB_HEADERS,
            params={
                "select": "id,archive_id,tmdb_id,title,is_valid,last_updated_by",
                "last_updated_by": "not.is.null",
                "order": "id.desc",
                "limit": 3000,
            },
            timeout=(5, 15),
        )
        if r_cat.status_code == 200:
            for row in (r_cat.json() or []):
                lub = str(row.get("last_updated_by") or "").strip()
                if "|" not in lub:
                    continue
                sname, rid = [p.strip() for p in lub.split("|", 1)]
                if not rid or sname in EXCLUDED_SYSTEM_SCRIPTS:
                    continue
                if rid not in runs_by_id:
                    runs_by_id[rid] = {
                        "run_id": rid,
                        "script_name": sname,
                        "timestamp_utc": "(iz catalog_items.last_updated_by)",
                        "upserted": 0,
                        "updated": 0,
                        "deactivated": 0,
                        "restored": 0,
                        "snapshots": [],
                        "source": "last_updated_by",
                    }
                rec = runs_by_id[rid]
                if rec["source"] == "last_updated_by":
                    if row.get("is_valid", True):
                        rec["upserted"] += 1
                    else:
                        rec["deactivated"] += 1
                    rec["snapshots"].append({
                        "id": row.get("id"),
                        "archive_id": row.get("archive_id") or "",
                        "tmdb_id": row.get("tmdb_id") or 0,
                        "title": row.get("title") or "",
                        "action": "UPSERT" if row.get("is_valid", True) else "DEACTIVATE",
                        "before": None,
                    })
    except Exception:
        pass

    ordered = sorted(
        runs_by_id.values(),
        key=lambda x: (x.get("timestamp_utc") or "", x.get("run_id") or ""),
        reverse=True,
    )
    return ordered[:limit]


def evaluate_suspicion_score(run_info):
    """Procjenjuje je li run napravio nered (npr. masovno gašenje ili masovno dodavanje)."""
    deact = run_info["deactivated"]
    ups = run_info["upserted"]
    rest = run_info["restored"]
    upd = run_info["updated"]
    reasons = []
    score = 0

    if deact >= 50:
        score += 90
        reasons.append(f"masovno ugasio {deact} zapisa")
    elif deact >= 15:
        score += 45
        reasons.append(f"ugasio {deact} zapisa")

    if rest >= 80:
        score += 80
        reasons.append(f"masovno vratio {rest} zapisa")

    if ups >= 150:
        score += 50
        reasons.append(f"dodao {ups} novih zapisa")

    if upd >= 300:
        score += 30
        reasons.append(f"izmijenio {upd} zapisa")

    return score, reasons


def print_last_10_runs_report(runs):
    print("=== [ROLLBACK INSPECTOR] Zadnjih 10 izvršenih runova skripti ===", flush=True)
    if not runs:
        print("  Nema zabilježenih runova u dnevniku.", flush=True)
        return None

    best_suspect = None
    best_score = 0

    for idx, r in enumerate(runs, start=1):
        score, reasons = evaluate_suspicion_score(r)
        if score > best_score:
            best_score = score
            best_suspect = r
        flag = f" ⚠️ SUMNJIV ({', '.join(reasons)})" if reasons else " ✓ uredan"
        print(
            f"  #{idx:2d} | {r['timestamp_utc']:23} | {r['script_name']:32} | run_id={r['run_id']} | "
            f"+{r['upserted']} novih, ↻{r['updated']} izm., ✕{r['deactivated']} ugaš., ♻{r['restored']} vrać. |{flag}",
            flush=True,
        )

    print("", flush=True)
    if best_suspect and best_score >= 45:
        print(
            f"👉 PRIJEDLOG ZA ROLLBACK: Run #{runs.index(best_suspect) + 1} -> "
            f"{best_suspect['script_name']} (run_id={best_suspect['run_id']})",
            flush=True,
        )
        print(
            f"   Pokreni s: python scripts/rollback_run.py --run-id {best_suspect['run_id']}",
            flush=True,
        )
    else:
        target_default = runs[0]
        print(
            f"ℹ️ Nijedan run nema kritične anomalije. Zadnji run je #1: "
            f"{target_default['script_name']} (run_id={target_default['run_id']}).",
            flush=True,
        )
        print(
            f"   Ako želiš poništiti zadnji run, pokreni: python scripts/rollback_run.py --last",
            flush=True,
        )
    return best_suspect or runs[0]


def execute_rollback_for_run(run_info):
    rid = run_info["run_id"]
    sname = run_info["script_name"]
    print(f"=== [POKREĆEM ROLLBACK] Poništavam run_id={rid} ({sname}) ===", flush=True)

    reverted = 0
    # 1. Vrati sve zapise iz snimljenih snapshotova (before_state)
    seen_row_ids = set()
    for snap in run_info.get("snapshots") or []:
        row_id = snap.get("id")
        if not row_id or row_id in seen_row_ids:
            continue
        seen_row_ids.add(row_id)
        before = snap.get("before")
        act = str(snap.get("action") or "").upper()

        if isinstance(before, dict) and before:
            restore_payload = {}
            for k in ("title", "genres", "is_valid", "rating", "popularity_score", "original_language", "production_countries"):
                if k in before:
                    restore_payload[k] = before[k]
            if restore_payload:
                supabase_patch_row("catalog_items", row_id, restore_payload)
                reverted += 1
        elif act == "UPSERT":
            supabase_patch_row("catalog_items", row_id, {"is_valid": False})
            reverted += 1
        elif act == "DEACTIVATE":
            supabase_patch_row("catalog_items", row_id, {"is_valid": True})
            reverted += 1
        elif act == "RESTORE":
            supabase_patch_row("catalog_items", row_id, {"is_valid": False})
            reverted += 1

    # 2. Dodatno provjeri sve preostale retke u catalog_items označene s last_updated_by = "<script> | <run_id>"
    lub_tag = f"{sname} | {rid}"
    try:
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/catalog_items",
            headers=SB_HEADERS,
            params={
                "select": "id,archive_id,title,is_valid",
                "last_updated_by": f"eq.{lub_tag}",
                "limit": 2000,
            },
            timeout=(5, 20),
        )
        if r.status_code == 200:
            for row in (r.json() or []):
                row_id = row.get("id")
                if not row_id or row_id in seen_row_ids:
                    continue
                seen_row_ids.add(row_id)
                # Ako je redak bio aktivan jer ga je taj run dodao/vratio -> ugasi; ako ga je ugasio -> vrati
                target_valid = not bool(row.get("is_valid", True))
                supabase_patch_row("catalog_items", row_id, {"is_valid": target_valid})
                reverted += 1
    except Exception:
        pass

    flush_audit_log(force=True)
    print(f"=== [ROLLBACK ZAVRŠEN] Vraćeno/poništeno ukupno {reverted} zapisa iz runa {rid} ({sname}). ===", flush=True)


def main():
    args = [a.strip() for a in sys.argv[1:] if a.strip()]
    runs = fetch_recent_runs(limit=10)
    suggested = print_last_10_runs_report(runs)
    if not runs:
        return

    if not args or "--list" in args:
        return

    target_run = None
    if "--last" in args:
        target_run = runs[0]
    elif "--auto" in args:
        target_run = suggested
    else:
        for i, a in enumerate(args):
            if a == "--run-id" and i + 1 < len(args):
                wanted_id = args[i + 1]
                target_run = next((x for x in runs if x["run_id"] == wanted_id), None)
            elif a.startswith("--run-id="):
                wanted_id = a.split("=", 1)[1]
                target_run = next((x for x in runs if x["run_id"] == wanted_id), None)
            elif a == "--index" and i + 1 < len(args) and args[i + 1].isdigit():
                idx_val = int(args[i + 1]) - 1
                if 0 <= idx_val < len(runs):
                    target_run = runs[idx_val]
            elif a.startswith("--index=") and a.split("=", 1)[1].isdigit():
                idx_val = int(a.split("=", 1)[1]) - 1
                if 0 <= idx_val < len(runs):
                    target_run = runs[idx_val]

    if not target_run:
        print("  ! Zadani run nije pronađen među zadnjih 10 runova.", flush=True)
        return

    execute_rollback_for_run(target_run)


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
