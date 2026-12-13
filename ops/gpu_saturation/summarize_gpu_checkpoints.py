#!/usr/bin/env python3
"""
RWC GPU SATURATION & CHECKPOINT SUMMARY CLI (v1.0.1)
=======================================================
Reads `mp_gpu_saturation_report.json` and `worker_checkpoint.sqlite` (WAL/standard)
to summarize:
  1. Completed jobs grouped by `lane` (and reporting status in SQLite).
  2. Peak VRAM history from `vram_telemetry` / `telemetry_log` and `mp_gpu_saturation_report.json`.
  3. Per-worker breakdown from `worker_reports` when `mp_gpu_saturation_report.json` is present.

Handles schema variations across `v7.3.0` (`completed_jobs` with `reported_to_bridge`,
`vram_telemetry`) and the Arena runner (`completed_jobs` with `reported`, `telemetry_log`)
gracefully without crashing if either file is absent.
"""

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


def _fmt_ts(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except Exception:
        return str(ts)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
        (name,),
    ).fetchone()
    return row is not None


def _columns(conn: sqlite3.Connection, table: str) -> set:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {r[1] for r in rows}


def load_json_report(report_path: Path) -> dict:
    if not report_path or not report_path.exists():
        return {}
    try:
        return json.loads(report_path.read_text(encoding="utf-8"))
    except Exception as e:
        return {"_error": f"Failed to parse {report_path}: {e}"}


def summarize_sqlite(db_path: Path, history_limit: int = 25) -> dict:
    result = {
        "db_path": str(db_path),
        "exists": db_path.exists() if db_path else False,
        "lanes": [],
        "total_completed": 0,
        "unreported_count": 0,
        "peak_vram_mb": 0,
        "vram_total_mb": 0,
        "telemetry_samples": [],
        "worker_state": {},
    }
    if not db_path or not db_path.exists():
        return result

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=15.0)
    try:
        if _table_exists(conn, "completed_jobs"):
            cols = _columns(conn, "completed_jobs")
            rep_col = "reported_to_bridge" if "reported_to_bridge" in cols else ("reported" if "reported" in cols else None)
            lane_expr = "COALESCE(lane, 'unknown')" if "lane" in cols else "'unknown'"
            done_expr = "MAX(completed_at)" if "completed_at" in cols else "NULL"
            if rep_col:
                rows = conn.execute(
                    f"""
                    SELECT
                        {lane_expr} AS lane,
                        COUNT(*) AS total,
                        SUM(CASE WHEN COALESCE({rep_col}, 0) = 0 THEN 1 ELSE 0 END) AS unreported,
                        {done_expr} AS last_ts
                    FROM completed_jobs
                    GROUP BY {lane_expr}
                    ORDER BY total DESC, lane ASC
                    """
                ).fetchall()
                for lane, total, unrep, last_ts in rows:
                    t_int = int(total or 0)
                    u_int = int(unrep or 0)
                    result["lanes"].append({
                        "lane": lane,
                        "total": t_int,
                        "reported": t_int - u_int,
                        "unreported": u_int,
                        "last_completed_utc": _fmt_ts(last_ts) if last_ts else "n/a",
                    })
                    result["total_completed"] += t_int
                    result["unreported_count"] += u_int
            else:
                rows = conn.execute(
                    f"""
                    SELECT
                        {lane_expr} AS lane,
                        COUNT(*) AS total,
                        {done_expr} AS last_ts
                    FROM completed_jobs
                    GROUP BY {lane_expr}
                    ORDER BY total DESC, lane ASC
                    """
                ).fetchall()
                for lane, total, last_ts in rows:
                    t_int = int(total or 0)
                    result["lanes"].append({
                        "lane": lane,
                        "total": t_int,
                        "reported": None,
                        "unreported": None,
                        "last_completed_utc": _fmt_ts(last_ts) if last_ts else "n/a",
                    })
                    result["total_completed"] += t_int

        telem_table = "vram_telemetry" if _table_exists(conn, "vram_telemetry") else ("telemetry_log" if _table_exists(conn, "telemetry_log") else None)
        if telem_table:
            t_cols = _columns(conn, telem_table)
            ts_col = "recorded_at" if "recorded_at" in t_cols else ("ts" if "ts" in t_cols else "NULL")
            used_col = "vram_used_mb" if "vram_used_mb" in t_cols else "NULL"
            cycle_col = "cycle" if "cycle" in t_cols else "0"
            order_col = "id" if "id" in t_cols else "rowid"
            gpu_col = "gpu_name" if "gpu_name" in t_cols else "NULL"
            peak_expr = f"MAX(COALESCE(peak_vram_mb, {used_col}, 0))" if "peak_vram_mb" in t_cols else f"MAX(COALESCE({used_col}, 0))"
            tot_expr = "MAX(COALESCE(vram_total_mb, 0))" if "vram_total_mb" in t_cols else "0"
            agg = conn.execute(f"SELECT {peak_expr}, {tot_expr} FROM {telem_table}").fetchone()
            if agg:
                result["peak_vram_mb"] = max(result["peak_vram_mb"], int(agg[0] or 0))
                result["vram_total_mb"] = max(result["vram_total_mb"], int(agg[1] or 0))

            has_peak = "peak_vram_mb" in t_cols
            has_tot = "vram_total_mb" in t_cols
            has_gpu_u = "gpu_util_pct" in t_cols
            sel_peak = f"COALESCE(peak_vram_mb, {used_col}, 0)" if has_peak else f"COALESCE({used_col}, 0)"
            sel_tot = "COALESCE(vram_total_mb, 0)" if has_tot else "0"
            sel_gu = "COALESCE(gpu_util_pct, -1)" if has_gpu_u else "-1"

            s_rows = conn.execute(
                f"""
                SELECT {ts_col}, {cycle_col}, COALESCE({gpu_col}, 'gpu'),
                       COALESCE({used_col}, 0), {sel_tot}, {sel_peak}, {sel_gu}
                FROM {telem_table}
                ORDER BY {order_col} DESC
                LIMIT ?
                """,
                (max(1, int(history_limit)),),
            ).fetchall()
            for ts_v, cyc, gname, used_v, tot_v, pk_v, gu_v in reversed(s_rows):
                result["telemetry_samples"].append({
                    "time_utc": _fmt_ts(ts_v) if ts_v is not None else "n/a",
                    "cycle": int(cyc or 0),
                    "gpu": gname,
                    "vram_used_mb": int(used_v or 0),
                    "vram_total_mb": int(tot_v or 0),
                    "peak_vram_mb": int(pk_v or 0),
                    "gpu_util_pct": None if int(gu_v) < 0 else int(gu_v),
                })

        if _table_exists(conn, "worker_state"):
            for k, v in conn.execute("SELECT key, val FROM worker_state ORDER BY key ASC").fetchall():
                try:
                    result["worker_state"][k] = json.loads(v)
                except Exception:
                    result["worker_state"][k] = v
    finally:
        conn.close()

    return result


def print_human_summary(report: dict, ckpt: dict):
    print("=== RWC GPU SATURATION & CHECKPOINT SUMMARY ===")
    if report:
        if "_error" in report:
            print(f"[REPORT WARN] {report['_error']}")
        else:
            r_tot = int(report.get("vram_total_mb") or 0)
            r_peak = int(report.get("peak_observed_vram_mb") or 0)
            r_pct = report.get("peak_vram_pct")
            if r_pct is None and r_tot > 0:
                r_pct = round((r_peak / r_tot) * 100, 1)
            print(
                f"JSON Report : gpu={report.get('gpu', 'unknown')} | "
                f"initial={report.get('initial_vram_mb', 0)}MB | "
                f"peak={r_peak}/{r_tot}MB ({r_pct or 0}%) | "
                f"final={report.get('final_vram_mb', 0)}MB"
            )
            w_reps = report.get("worker_reports") or []
            if w_reps:
                print("Worker Reports:")
                for wr in w_reps:
                    print(
                        f"  - {wr.get('worker', 'worker')}: processed={wr.get('processed', 0)} "
                        f"vram={wr.get('vram_used_mb', 0)}/{wr.get('vram_total_mb', r_tot)}MB "
                        f"gpu={wr.get('gpu_util_pct', 0)}% engine={wr.get('engine', 'nvenc/mp')}"
                    )
    else:
        print("JSON Report : (not found)")

    print("-" * 46)
    if ckpt.get("exists"):
        db_peak = max(int(ckpt.get("peak_vram_mb") or 0), int(report.get("peak_observed_vram_mb") or 0))
        db_tot = max(int(ckpt.get("vram_total_mb") or 0), int(report.get("vram_total_mb") or 0))
        pct_str = f" ({round((db_peak / db_tot) * 100, 1)}%)" if db_tot > 0 else ""
        print(
            f"SQLite DB   : {ckpt['db_path']} | completed_jobs={ckpt['total_completed']} "
            f"| unreported={ckpt['unreported_count']} | peak_vram={db_peak}/{db_tot}MB{pct_str}"
        )
        if ckpt.get("worker_state"):
            print(f"Worker State: {json.dumps(ckpt['worker_state'])}")

        print("\nCompleted Jobs by Lane:")
        if ckpt["lanes"]:
            for ln in ckpt["lanes"]:
                rep_info = (
                    f" (reported={ln['reported']}, unreported={ln['unreported']})"
                    if ln["reported"] is not None
                    else ""
                )
                print(f"  - {ln['lane']}: {ln['total']}{rep_info} | last={ln['last_completed_utc']}")
        else:
            print("  (no completed_jobs rows)")

        print("\nVRAM History (Recent Samples):")
        if ckpt["telemetry_samples"]:
            for s in ckpt["telemetry_samples"]:
                gu = f" gpu={s['gpu_util_pct']}%" if s["gpu_util_pct"] is not None else ""
                print(
                    f"  - [{s['time_utc']}] cycle={s['cycle']} used={s['vram_used_mb']}/{s['vram_total_mb']}MB "
                    f"peak={s['peak_vram_mb']}MB{gu}"
                )
        else:
            print("  (no VRAM telemetry rows)")
    else:
        print(f"SQLite DB   : not found at {ckpt.get('db_path')}")


def main():
    ap = argparse.ArgumentParser(description="Summarize mp_gpu_saturation_report.json and worker_checkpoint.sqlite")
    ap.add_argument("--report", default="./mp_gpu_saturation_report.json", help="Path to mp_gpu_saturation_report.json")
    ap.add_argument("--db", default="./worker_checkpoint.sqlite", help="Path to worker_checkpoint.sqlite")
    ap.add_argument("--history-limit", type=int, default=20, help="Max recent VRAM telemetry rows to display")
    ap.add_argument("--json", action="store_true", help="Output combined summary as JSON")
    args = ap.parse_args()

    report_path = Path(args.report)
    db_path = Path(args.db)

    # Auto-discover inside nested run directories if default paths do not exist
    if not report_path.exists():
        for cand in [Path("./rwc_cheyenne_hyper_v7/mp_gpu_runs/mp_gpu_saturation_report.json"), Path("./rwc_arena_out/mp_gpu_runs/mp_gpu_saturation_report.json")]:
            if cand.exists():
                report_path = cand
                break
    if not db_path.exists():
        for cand in [Path("./rwc_cheyenne_hyper_v7/worker_checkpoint.sqlite"), Path("./rwc_arena_out/worker_checkpoint.sqlite")]:
            if cand.exists():
                db_path = cand
                break

    report = load_json_report(report_path)
    ckpt = summarize_sqlite(db_path, history_limit=args.history_limit)

    if args.json:
        combined = {
            "report_path": str(report_path),
            "report": report,
            "checkpoint": ckpt,
            "combined_peak_vram_mb": max(
                int(report.get("peak_observed_vram_mb") or 0),
                int(ckpt.get("peak_vram_mb") or 0),
            ),
        }
        print(json.dumps(combined, indent=2))
    else:
        print_human_summary(report, ckpt)


if __name__ == "__main__":
    main()
