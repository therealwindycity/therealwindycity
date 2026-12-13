#!/usr/bin/env python3
"""
RWC ARENA / COLAB AGENT RUNNER (v7.4.1)
=======================================
Self-contained, strictly non-interactive runner for Colab, Arena, Linux, and ChromeOS.
- Never reads stdin (`stdin=subprocess.DEVNULL` on every subprocess)
- Bootstraps `faster-whisper`, `rapidocr_onnxruntime`, `pypdfium2`, `pypdf`, `pillow` if missing
- Auto-scales `asr_procs=2` on 15 GB T4 GPUs unless overridden
- Persists completed jobs and live VRAM peaks to SQLite WAL (`worker_checkpoint.sqlite`)
"""

import argparse
import importlib.util
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ARENA_RUNNER_VERSION = "7.4.1"
RAW_BASE = "https://" + "raw.githubusercontent.com" + "/therealwindycity/therealwindycity/main"
SYNC_FILES = [
    ("colab_12gb_gpu_saturator.py", "ops/gpu_saturation/colab_12gb_gpu_saturator.py"),
    ("2026-12-14_cheyenne_redteam_dossier.md", "ops/deliverables/2026-12-14_cheyenne_redteam_dossier.md"),
    ("ep02_point_of_order_script_edl.json", "ops/deliverables/ep02_point_of_order_script_edl.json"),
    ("facebook_launch_pack_master_link_map.md", "ops/deliverables/facebook_launch_pack_master_link_map.md"),
]
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"


def detect_gpu_smi() -> tuple:
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,memory.used,utilization.gpu,utilization.memory",
                "--format=csv,noheader,nounits",
            ],
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).strip()
        if out:
            p = [x.strip() for x in out.splitlines()[0].split(",")]
            return p[0], max(1, int(float(p[1]) / 1024)), int(float(p[2])), int(float(p[3])), int(float(p[4]))
    except Exception:
        pass
    return "none", 0, 0, 0, 0


def ensure_gpu_deps():
    needed = []
    for mod, pkg in [
        ("faster_whisper", "faster-whisper"),
        ("rapidocr_onnxruntime", "rapidocr_onnxruntime"),
        ("pypdfium2", "pypdfium2"),
        ("pypdf", "pypdf"),
        ("PIL", "pillow"),
    ]:
        if importlib.util.find_spec(mod) is None:
            needed.append(pkg)
    if needed:
        print(f"[DEPS] Installing missing packages: {' '.join(needed)}", flush=True)
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-q", *needed],
            stdin=subprocess.DEVNULL,
            check=False,
        )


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
    ap = argparse.ArgumentParser(description="RWC Arena/Colab Runner v7.4.1")
    ap.add_argument("--out-dir", default=os.environ.get("RWC_OUT_DIR", "./rwc_cheyenne_hyper_v7"))
    ap.add_argument("--asr-procs", type=int, default=int(os.environ.get("RWC_ASR_PROCS", "0")))
    ap.add_argument("--ocr-procs", type=int, default=int(os.environ.get("RWC_OCR_PROCS", "2")))
    ap.add_argument("--nvenc-procs", type=int, default=int(os.environ.get("RWC_NVENC_PROCS", "2")))
    ap.add_argument("--rounds", type=int, default=int(os.environ.get("RWC_MP_ROUNDS", "2")))
    ap.add_argument("--cycles", type=int, default=int(os.environ.get("RWC_CYCLES", "1")))
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    conn = init_ckpt(out_dir / "worker_checkpoint.sqlite")

    for fname, rel_path in SYNC_FILES:
        download_file(f"{RAW_BASE}/{rel_path}", out_dir / fname)

    gpu_name, vram_gb, used_mb, g_util, m_util = detect_gpu_smi()
    node_id = os.environ.get("RWC_NODE_ID", f"arena-{socket.gethostname()[:14]}")
    wtype = "gpu" if vram_gb >= 8 else "cloud_cpu"
    asr_procs = args.asr_procs if args.asr_procs > 0 else (2 if vram_gb >= 14 else 1)

    print(
        f"[ARENA v{ARENA_RUNNER_VERSION}] node={node_id} gpu={gpu_name} ({vram_gb}GB) "
        f"used={used_mb}MB procs=(asr={asr_procs}, ocr={args.ocr_procs}, nvenc={args.nvenc_procs})",
        flush=True,
    )
    peak_mb = used_mb

    if wtype == "gpu":
        ensure_gpu_deps()
        sys.path.insert(0, str(out_dir))
        from colab_12gb_gpu_saturator import MultiProcessGpuBatchRunner
        runner = MultiProcessGpuBatchRunner(
            out_dir=out_dir / "mp_gpu_runs",
            asr_procs=asr_procs,
            ocr_procs=args.ocr_procs,
            nvenc_procs=args.nvenc_procs,
        )
        for c in range(1, max(1, args.cycles) + 1):
            rep = runner.run_batches(rounds=args.rounds, telemetry_interval_sec=5)
            peak_mb = max(peak_mb, int(rep.get("peak_observed_vram_mb", 0) or 0))
            conn.execute(
                "INSERT INTO telemetry_log (ts, cycle, gpu_name, vram_used_mb, vram_total_mb, peak_vram_mb) VALUES (?, ?, ?, ?, ?, ?)",
                (time.time(), c, gpu_name, rep.get("final_vram_mb", 0), rep.get("vram_total_mb", vram_gb * 1024), peak_mb),
            )
            conn.execute(
                "INSERT OR IGNORE INTO completed_jobs (item_id, lane, status, completed_at) VALUES (?, ?, ?, ?)",
                (f"arena:mp_gpu:cycle_{c}_{int(time.time())}", "multi_process_gpu", "completed", time.time()),
            )
            conn.commit()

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
