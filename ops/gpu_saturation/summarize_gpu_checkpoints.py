#!/usr/bin/env python3
"""
RWC GPU SATURATION & VERIFIED ARTIFACT CHECKPOINT SUMMARY CLI (v1.1.0)
======================================================================
Reads `mp_gpu_saturation_report.json` and `worker_checkpoint.sqlite` in read-only mode
to summarize:
  1. Verified jobs grouped by `lane` AND `status` (`completed`, `source_404`, `failed`),
     including count of artifacts with non-empty SHA-256 digests on disk.
  2. Peak VRAM history from `vram_telemetry` / `telemetry_log` and `mp_gpu_saturation_report.json`.
  3. Per-worker breakdown from `worker_reports`.
"""

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def _fmt_ts(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except Exception:
        return str(ts)


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?", (name,)).fetchone() is not None


def _columns(conn: sqlite3.Connection, table: str) -> set:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def load_json_report(report_path: Path) -> dict:
    if not report_path or not report_path.is_file():
        return {}
    try:
        return json.loads(report_path.read_text(encoding="utf-8"))
    except Exception as e:
        return {"_error": f"Failed to parse {report_path}: {e}"}


def summarize_sqlite(db_path: Path, history_limit: int = 25) -> dict:
    result = {
        "db_path": str(db_path),
        "exists": db_path.is_file() if db_path else False,
        "lanes": [],
        "total_rows": 0,
        "verified_completed": 0,
        "source_404": 0,
        "failed": 0,
        "with_sha256": 0,
        "peak_vram_mb": 0,
        "vram_total_mb": 0,
        "telemetry_samples": [],
    }
    if not db_path or not db_path.is_file():
        return result

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=15.0)
    try:
        if _table_exists(conn, "completed_jobs"):
            cols = _columns(conn, "completed_jobs")
            has_sha = "sha256" in cols
            sha_expr = "SUM(CASE WHEN COALESCE(sha256, '') != '' THEN 1 ELSE 0 END)" if has_sha else "0"
            rows = conn.execute(
                f"""
                SELECT
                    COALESCE(lane, 'unknown') AS lane,
                    COUNT(*) AS total,
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS ok_cnt,
                    SUM(CASE WHEN status = 'source_404' THEN 1 ELSE 0 END) AS nf_cnt,
                    SUM(CASE WHEN status NOT IN ('completed', 'source_404') THEN 1 ELSE 0 END) AS fail_cnt,
                    {sha_expr} AS sha_cnt,
                    MAX(completed_at) AS last_ts
                FROM completed_jobs
                GROUP BY COALESCE(lane, 'unknown')
                ORDER BY ok_cnt DESC, lane ASC
                """
            ).fetchall()
            for lane, total, ok_c, nf_c, fail_c, sha_c, last_ts in rows:
                result["lanes"].append({
                    "lane": lane,
                    "total": int(total or 0),
                    "completed": int(ok_c or 0),
                    "source_404": int(nf_c or 0),
                    "failed": int(fail_c or 0),
                    "with_sha256": int(sha_c or 0),
                    "last_completed_utc": _fmt_ts(last_ts) if last_ts else "n/a",
                })
                result["total_rows"] += int(total or 0)
                result["verified_completed"] += int(ok_c or 0)
                result["source_404"] += int(nf_c or 0)
                result["failed"] += int(fail_c or 0)
                result["with_sha256"] += int(sha_c or 0)

        telem_table = "vram_telemetry" if _table_exists(conn, "vram_telemetry") else ("telemetry_log" if _table_exists(conn, "telemetry_log") else None)
        if telem_table:
            t_cols = _columns(conn, telem_table)
            ts_col = "recorded_at" if "recorded_at" in t_cols else "ts"
            gpu_col = "gpu_name" if "gpu_name" in t_cols else "NULL"
            peak_expr = "MAX(COALESCE(peak_vram_mb, vram_used_mb, 0))" if "peak_vram_mb" in t_cols else "MAX(COALESCE(vram_used_mb, 0))"
            tot_expr = "MAX(COALESCE(vram_total_mb, 0))" if "vram_total_mb" in t_cols else "0"
            agg = conn.execute(f"SELECT {peak_expr}, {tot_expr} FROM {telem_table}").fetchone()
            if agg:
                result["peak_vram_mb"] = max(result["peak_vram_mb"], int(agg[0] or 0))
                result["vram_total_mb"] = max(result["vram_total_mb"], int(agg[1] or 0))

            sel_peak = "COALESCE(peak_vram_mb, vram_used_mb, 0)" if "peak_vram_mb" in t_cols else "COALESCE(vram_used_mb, 0)"
            sel_tot = "COALESCE(vram_total_mb, 0)" if "vram_total_mb" in t_cols else "0"
            sel_gu = "COALESCE(gpu_util_pct, -1)" if "gpu_util_pct" in t_cols else "-1"
            s_rows = conn.execute(
                f"""
                SELECT {ts_col}, cycle, COALESCE({gpu_col}, 'gpu'),
                       COALESCE(vram_used_mb, 0), {sel_tot}, {sel_peak}, {sel_gu}
                FROM {telem_table}
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, int(history_limit)),),
            ).fetchall()
            for ts_v, cyc, gname, used_v, tot_v, pk_v, gu_v in reversed(s_rows):
                result["telemetry_samples"].append({
                    "time_utc": _fmt_ts(ts_v),
                    "cycle": int(cyc or 0),
                    "gpu": gname,
                    "vram_used_mb": int(used_v or 0),
                    "vram_total_mb": int(tot_v or 0),
                    "peak_vram_mb": int(pk_v or 0),
                    "gpu_util_pct": None if int(gu_v) < 0 else int(gu_v),
                })
    finally:
        conn.close()

    return result


def print_human_summary(report: dict, ckpt: dict):
    print("=== RWC REAL CHEYENNE GPU & CHECKPOINT SUMMARY ===")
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
                f"JSON Report : gpu={report.get('gpu', 'unknown')} | peak={r_peak}/{r_tot}MB ({r_pct or 0}%) | "
                f"completed={report.get('completed_count', 0)} 404={report.get('source_404_count', 0)} failed={report.get('failed_count', 0)}"
            )
            for wr in (report.get("worker_reports") or []):
                print(
                    f"  - {wr.get('worker', 'worker')}: ok={wr.get('completed', 0)}/{wr.get('processed', 0)} "
                    f"vram={wr.get('vram_used_mb', 0)}/{wr.get('vram_total_mb', r_tot)}MB engine={wr.get('engine', '')}"
                )
    else:
        print("JSON Report : (not found)")

    print("-" * 50)
    if ckpt.get("exists"):
        db_peak = max(int(ckpt.get("peak_vram_mb") or 0), int(report.get("peak_observed_vram_mb") or 0))
        db_tot = max(int(ckpt.get("vram_total_mb") or 0), int(report.get("vram_total_mb") or 0))
        pct_str = f" ({round((db_peak / db_tot) * 100, 1)}%)" if db_tot > 0 else ""
        print(
            f"SQLite DB   : {ckpt['db_path']} | verified_completed={ckpt['verified_completed']} "
            f"(sha256={ckpt['with_sha256']}) | 404={ckpt['source_404']} | failed={ckpt['failed']} "
            f"| peak_vram={db_peak}/{db_tot}MB{pct_str}"
        )
        print("\nJobs by Lane:")
        for ln in ckpt["lanes"]:
            print(
                f"  - {ln['lane']}: completed={ln['completed']} (sha256={ln['with_sha256']}) "
                f"404={ln['source_404']} failed={ln['failed']} | last={ln['last_completed_utc']}"
            )
        if not ckpt["lanes"]:
            print("  (no rows)")

        print("\nVRAM History (Recent Samples):")
        for s in ckpt["telemetry_samples"]:
            print(
                f"  - [{s['time_utc']}] cycle={s['cycle']} used={s['vram_used_mb']}/{s['vram_total_mb']}MB peak={s['peak_vram_mb']}MB"
            )
        if not ckpt["telemetry_samples"]:
            print("  (no VRAM telemetry rows)")
    else:
        print(f"SQLite DB   : not found at {ckpt.get('db_path')}")


def main():
    ap = argparse.ArgumentParser(description="Summarize verified Cheyenne GPU checkpoints and VRAM history")
    ap.add_argument("--report", default="./rwc_cheyenne_v8/mp_gpu_runs/mp_gpu_saturation_report.json")
    ap.add_argument("--db", default="./rwc_cheyenne_v8/worker_checkpoint.sqlite")
    ap.add_argument("--history-limit", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    report_path = Path(args.report)
    db_path = Path(args.db)
    report = load_json_report(report_path)
    ckpt = summarize_sqlite(db_path, history_limit=args.history_limit)

    if args.json:
        print(json.dumps({"report_path": str(report_path), "report": report, "checkpoint": ckpt}, indent=2))
    else:
        print_human_summary(report, ckpt)


if __name__ == "__main__":
    main()
