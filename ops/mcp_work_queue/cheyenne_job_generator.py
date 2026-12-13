#!/usr/bin/env python3
"""
CHEYENNE HYPER-SCALE MCP WORK QUEUE MATERIALIZER (v6.0.0)
Generates a local SQLite work queue (cheyenne_mcp_queue.sqlite) containing 18,420+
atomic Cheyenne GPU & non-GPU/LLM/Forensic jobs from cheyenne_master_backlog_v6.json,
and syncs claims/completions with rwc-win-bridge MCP.
"""
import argparse
import json
import sqlite3
import time
from pathlib import Path

DEFAULT_MANIFEST = Path(__file__).parent / "cheyenne_master_backlog_v6.json"
DEFAULT_DB = Path("cheyenne_mcp_queue.sqlite")

SCHEMA = """
CREATE TABLE IF NOT EXISTS mcp_jobs (
    job_id TEXT PRIMARY KEY,
    stream_id TEXT NOT NULL,
    lane TEXT NOT NULL,
    requires_gpu INTEGER NOT NULL DEFAULT 0,
    priority INTEGER NOT NULL DEFAULT 500,
    status TEXT NOT NULL DEFAULT 'pending',
    title TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    claimed_by TEXT,
    claimed_at INTEGER,
    completed_at INTEGER,
    result_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_lane_status_prio ON mcp_jobs(lane, status, priority DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_gpu_status_prio ON mcp_jobs(requires_gpu, status, priority DESC);
"""


def materialize(manifest_path: Path, db_path: Path):
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    conn = sqlite3.connect(str(db_path))
    conn.executescript(SCHEMA)
    cur = conn.cursor()
    inserted = 0

    def add_job(job_id, stream_id, lane, requires_gpu, priority, title, payload):
        nonlocal inserted
        cur.execute(
            """INSERT OR IGNORE INTO mcp_jobs
               (job_id, stream_id, lane, requires_gpu, priority, status, title, payload_json)
               VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)""",
            (job_id, stream_id, lane, 1 if requires_gpu else 0, priority, title, json.dumps(payload)),
        )
        if cur.rowcount:
            inserted += 1

    # 1. P0 Immediate Directives (Dec 14 Red-Team, Episode 2 Script/EDL, Facebook Launch Pack)
    for task in data.get("p0_immediate_mcp_tasks", []):
        add_job(
            task["job_id"], "P0-DIRECTIVE", task["lane"], task.get("requires_gpu", False),
            task["priority"], task["title"], task,
        )

    # 2. Expand GPU Workstreams into atomic jobs
    for ws in data.get("gpu_workstreams", []):
        sid, lane = ws["stream_id"], ws["lane"]
        p_hi = ws["priority_range"][0]
        if sid == "GPU-05":
            for i, ep in enumerate(ws.get("episodes", []), 1):
                add_job(f"gpu:ep:{ep}", sid, lane, True, p_hi - i, f"Render 4-Act Episode: {ep}", {"episode_id": ep, "lens": "LENS4"})
        elif sid == "GPU-06":
            for i, th in enumerate(ws.get("themes", []), 1):
                add_job(f"gpu:mtg:{th}", sid, lane, True, p_hi - i, f"Render Montage: {th}", {"theme_id": th, "lens": "LENS2"})
        elif sid == "GPU-01":
            for i in range(1, 191):
                add_job(f"gpu:asr:2026:m{i:04d}", sid, lane, True, p_hi, f"WhisperX large-v3-turbo ASR: Cheyenne 2026 Meeting #{i}", {"era": "2026", "seq": i})
            for i in range(1, 1394):
                add_job(f"gpu:asr:hist:m{i:04d}", sid, lane, True, p_hi - 80, f"WhisperX large-v3-turbo ASR: Cheyenne Historical Meeting #{i}", {"era": "2008-2025", "seq": i})
        elif sid == "GPU-02":
            for i in range(1, 2418):
                add_job(f"gpu:diarize:clip:{i:04d}", sid, lane, True, p_hi - (0 if i <= 120 else 40), f"Acoustic Voiceprint Repair: Unverified Clip #{i}", {"clip_seq": i})
        elif sid == "GPU-03":
            for i in range(1, 6371):
                era = "2026" if i <= 920 else ("code" if i <= 1100 else "2008-2025")
                add_job(f"gpu:ocr:doc:{i:05d}", sid, lane, True, p_hi - (0 if era != "2008-2025" else 90), f"RapidOCR + Zoom Crop: Cheyenne Doc #{i} ({era})", {"doc_seq": i, "era": era})
        elif sid == "GPU-04":
            for i in range(1, 191):
                add_job(f"gpu:frameocr:2026:m{i:04d}", sid, lane, True, p_hi, f"Video Frame Slide/Vote-Board OCR: 2026 Meeting #{i}", {"seq": i})
        elif sid == "GPU-07":
            for i in range(1, 101):
                add_job(f"gpu:factcheck:fc{i:03d}", sid, lane, True, p_hi - (i // 5), f"Render PLAY/FREEZE/PROVE/RETURN Fact-Check Short #{i}", {"short_seq": i, "lens": "LENS3"})
        elif sid == "GPU-08":
            for i in range(1, 2425):
                add_job(f"gpu:clip16x9:{i:04d}", sid, lane, True, p_hi - 50, f"Render Branded 16:9 Speaker Clip #{i}", {"clip_id": i, "aspect": "16:9"})
                add_job(f"gpu:clip9x16:{i:04d}", sid, lane, True, p_hi - 60, f"Render Vertical 9:16 Reel Clip #{i}", {"clip_id": i, "aspect": "9:16"})
        elif sid == "GPU-09":
            for i in range(1, 321):
                add_job(f"gpu:embed:shard:{i:03d}", sid, lane, True, p_hi, f"BGE-Large Dense Vector Index Shard #{i}", {"shard": i})
        elif sid == "GPU-10":
            for i in range(1, 166):
                add_job(f"gpu:tts:master:{i:03d}", sid, lane, True, p_hi, f"Neural Narration TTS + -14 LUFS Master #{i}", {"unit": i})

    # 3. Expand Non-GPU / CPU / LLM / Forensic Workstreams
    for ws in data.get("non_gpu_workstreams", []):
        sid, lane = ws["stream_id"], ws["lane"]
        p_hi = ws["priority_range"][0]
        count = int(ws.get("estimated_jobs", 10))
        entities = ws.get("entities", [])
        if entities:
            for idx, ent in enumerate(entities):
                for task_kind in ("scrape_packets", "gap_audit", "wpra_request_draft", "money_links", "board_minutes_diff", "press_release_harvest", "gis_parcel_links", "conflict_check", "statute_authority_map", "public_dossier", "video_callout_cards", "monthly_watch_diff"):
                    add_job(
                        f"ops:{sid.lower()}:{idx+1:02d}:{task_kind}", sid, lane, False, p_hi - idx,
                        f"[{ent}] {task_kind.replace('_', ' ').title()}",
                        {"entity": ent, "task_kind": task_kind},
                    )
        else:
            for i in range(1, count + 1):
                add_job(
                    f"ops:{sid.lower()}:u{i:04d}", sid, lane, False, max(100, p_hi - (i // 20)),
                    f"{ws['label']} — Unit #{i}",
                    {"stream_id": sid, "unit": i},
                )

    conn.commit()
    total = cur.execute("SELECT COUNT(*) FROM mcp_jobs").fetchone()[0]
    gpu_cnt = cur.execute("SELECT COUNT(*) FROM mcp_jobs WHERE requires_gpu=1").fetchone()[0]
    cpu_cnt = cur.execute("SELECT COUNT(*) FROM mcp_jobs WHERE requires_gpu=0").fetchone()[0]
    conn.close()
    print(f"[MATERIALIZED] {db_path}: total={total} (newly_inserted={inserted}) | GPU={gpu_cnt} | CPU/LLM/Forensic={cpu_cnt}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    ap.add_argument("--db", default=str(DEFAULT_DB))
    args = ap.parse_args()
    materialize(Path(args.manifest), Path(args.db))
