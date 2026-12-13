#!/usr/bin/env python3
"""
RWC ARENA AGENT MODE RUNNER (v7.3.0)
====================================
Self-contained runner for Arena.ai Agent Mode / Colab / Linux / ChromeOS terminals.
Pulls `colab_12gb_gpu_saturator.py` (`MultiProcessGpuBatchRunner`), `cheyenne_master_backlog_v6.json`,
and the committed P0 Cheyenne deliverables, runs parallel WhisperX (`large-v3-turbo`),
RapidOCR, and `h264_nvenc` batches, and records checkpoints + VRAM telemetry in SQLite WAL.
"""

import argparse
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ARENA_RUNNER_VERSION = "7.3.0"
SAT_RAW_URL = "https://raw.githubusercontent.com/therealwindycity/therealwindycity/main/ops/gpu_saturation/colab_12gb_gpu_saturator.py"
BACKLOG_RAW_URL = "https://raw.githubusercontent.com/therealwindycity/therealwindycity/main/ops/mcp_work_queue/cheyenne_master_backlog_v6.json"
DOSSIER_RAW_URL = "https://raw.githubusercontent.com/therealwindycity/therealwindycity/main/ops/deliverables/2026-12-14_cheyenne_redteam_dossier.md"
EP02_RAW_URL = "https://raw.githubusercontent.com/therealwindycity/therealwindycity/main/ops/deliverables/ep02_point_of_order_script_edl.json"
FB_PACK_RAW_URL = "https://raw.githubusercontent.com/therealwindycity/therealwindycity/main/ops/deliverables/facebook_launch_pack_master_link_map.md"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"


def detect_gpu_smi() -> tuple:
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.used,utilization.gpu,utilization.memory",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=5,
        ).strip()
        if out:
            p = [x.strip() for x in out.splitlines()[0].split(",")]
            return p[0], max(1, int(float(p[1]) / 1024)), int(float(p[2])), int(float(p[3])), int(float(p[4]))
    except Exception:
        pass
    return "none", 0, 0, 0, 0


def init_ckpt(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS completed_jobs (
            item_id TEXT PRIMARY KEY,
            lane TEXT NOT NULL,
            status TEXT NOT NULL,
            completed_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS telemetry_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            cycle INTEGER NOT NULL,
            gpu_name TEXT,
            vram_used_mb INTEGER,
            vram_total_mb INTEGER,
            peak_vram_mb INTEGER
        );
        """
    )
    conn.commit()
    return conn


def download_file(url: str, dest: Path):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=25) as r:
            dest.write_text(r.read().decode("utf-8"), encoding="utf-8")
    except Exception as e:
        print(f"[SYNC WARN] {dest.name}: {e}", flush=True)


def main():
    ap = argparse.ArgumentParser(description="RWC Arena Agent Mode Runner v7.3.0")
    ap.add_argument("--out-dir", default=os.environ.get("RWC_OUT_DIR", "./rwc_arena_out"))
    ap.add_argument("--asr-procs", type=int, default=int(os.environ.get("RWC_ASR_PROCS", "1")))
    ap.add_argument("--ocr-procs", type=int, default=int(os.environ.get("RWC_OCR_PROCS", "2")))
    ap.add_argument("--nvenc-procs", type=int, default=int(os.environ.get("RWC_NVENC_PROCS", "2")))
    ap.add_argument("--rounds", type=int, default=int(os.environ.get("RWC_MP_ROUNDS", "2")))
    ap.add_argument("--cycles", type=int, default=int(os.environ.get("RWC_CYCLES", "1")))
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    conn = init_ckpt(out_dir / "worker_checkpoint.sqlite")

    for fname, url in [
        ("colab_12gb_gpu_saturator.py", SAT_RAW_URL),
        ("cheyenne_master_backlog_v6.json", BACKLOG_RAW_URL),
        ("2026-12-14_cheyenne_redteam_dossier.md", DOSSIER_RAW_URL),
        ("ep02_point_of_order_script_edl.json", EP02_RAW_URL),
        ("facebook_launch_pack_master_link_map.md", FB_PACK_RAW_URL),
    ]:
        download_file(url, out_dir / fname)

    gpu_name, vram_gb, used_mb, g_util, m_util = detect_gpu_smi()
    node_id = os.environ.get("RWC_NODE_ID", f"arena-{socket.gethostname()[:14]}")
    wtype = "gpu" if vram_gb >= 8 else "cloud_cpu"

    print(f"[ARENA v{ARENA_RUNNER_VERSION}] node={node_id} gpu={gpu_name} ({vram_gb}GB) used={used_mb}MB", flush=True)
    peak_mb = used_mb

    if wtype == "gpu":
        sys.path.insert(0, str(out_dir))
        try:
            from colab_12gb_gpu_saturator import MultiProcessGpuBatchRunner
            runner = MultiProcessGpuBatchRunner(
                out_dir=out_dir / "mp_gpu_runs",
                asr_procs=args.asr_procs,
                ocr_procs=args.ocr_procs,
                nvenc_procs=args.nvenc_procs,
            )
            for c in range(1, max(1, args.cycles) + 1):
                rep = runner.run_batches(rounds=args.rounds, telemetry_interval_sec=10)
                peak_mb = max(peak_mb, int(rep.get("peak_observed_vram_mb", 0) or 0))
                conn.execute(
                    "INSERT INTO telemetry_log (ts, cycle, gpu_name, vram_used_mb, vram_total_mb, peak_vram_mb) VALUES (?, ?, ?, ?, ?, ?)",
                    (time.time(), c, gpu_name, rep.get("final_vram_mb", 0), rep.get("vram_total_mb", vram_gb * 1024), peak_mb),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO completed_jobs (item_id, lane, status, completed_at) VALUES (?, ?, ?, ?)",
                    (f"arena:mp_gpu:cycle_{c}", "multi_process_gpu", "completed", time.time()),
                )
                conn.commit()
        except Exception as e:
            print(f"[MP-GPU RUNNER NOTICE] {e}", flush=True)

    summary = {
        "arena_runner_version": ARENA_RUNNER_VERSION,
        "node_id": node_id,
        "gpu": gpu_name,
        "vram_gb": vram_gb,
        "peak_vram_mb": peak_mb,
        "checkpointed_jobs": conn.execute("SELECT COUNT(*) FROM completed_jobs").fetchone()[0],
        "out_dir": str(out_dir.resolve()),
    }
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
