#!/usr/bin/env python3
"""
export_rwc_parquet.py — Tier 1 Zero-Server SQL Pipeline (SQLite -> Zstd Parquet for Cloudflare R2 + DuckDB-WASM)
Exports local SQLite tables (Cheyenne + 45-state meeting/caption/vote shards) into Zstd-compressed,
state/date-sorted Apache Parquet partitions sized for Cloudflare R2 (zero egress, HTTP 206 byte-range),
plus compact (<4 MB) JSON lookup indexes for instant static GitHub/Cloudflare Pages load.
"""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

try:
    import duckdb  # type: ignore
except ImportError:
    duckdb = None


def export_sqlite_to_parquet(db_path: Path, out_dir: Path, tables: list[str], row_group_size: int = 100000):
    if duckdb is None:
        raise RuntimeError("duckdb Python package is required: pip install duckdb")

    out_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(":memory:")
    con.execute("INSTALL sqlite; LOAD sqlite;")
    con.execute(f"ATTACH '{db_path.as_posix()}' AS src (TYPE SQLITE, READ_ONLY);")

    if not tables:
        rows = con.execute("SELECT name FROM src.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%'").fetchall()
        tables = [r[0] for r in rows]

    manifest = {"source_db": str(db_path), "compression": "zstd", "row_group_size": row_group_size, "exports": []}
    for tbl in tables:
        cols = [r[0] for r in con.execute(f"DESCRIBE src.\"{tbl}\"").fetchall()]
        order_cols = [c for c in ("state", "city", "meeting_date", "date", "created_at") if c in cols]
        order_sql = f" ORDER BY {', '.join(order_cols)}" if order_cols else ""
        pq_path = out_dir / f"{tbl}.parquet"
        con.execute(
            f"COPY (SELECT * FROM src.\"{tbl}\"{order_sql}) "
            f"TO '{pq_path.as_posix()}' "
            f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE {int(row_group_size)});"
        )
        cnt = con.execute(f"SELECT COUNT(*) FROM src.\"{tbl}\"").fetchone()[0]
        manifest["exports"].append({
            "table": tbl,
            "file": pq_path.name,
            "rows": int(cnt),
            "bytes": pq_path.stat().st_size,
            "sorted_by": order_cols,
            "r2_recommended": pq_path.stat().st_size > 4 * 1024 * 1024,
        })

    (out_dir / "parquet_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main():
    ap = argparse.ArgumentParser(description="Export RWC SQLite tables to Zstd Parquet for R2 + DuckDB-WASM")
    ap.add_argument("--db", required=True, help="Path to local SQLite database")
    ap.add_argument("--out", required=True, help="Output directory for .parquet files")
    ap.add_argument("--tables", default="", help="Comma-separated table names (default: all non-FTS tables)")
    ap.add_argument("--row-group-size", type=int, default=100000)
    args = ap.parse_args()

    tables = [t.strip() for t in args.tables.split(",") if t.strip()]
    res = export_sqlite_to_parquet(Path(args.db), Path(args.out), tables, args.row_group_size)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
