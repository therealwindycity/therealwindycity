# CLAUDE WORKFLOW & PLAYBOOK — CHEYENNE HYPER-SCALE PIPELINE (v7.3.0)

Use a paid Claude account (Claude web/desktop, Claude Code CLI, or MCP-enabled workspace) to drive the **18,420-job Cheyenne backlog**, **12 GB Colab multi-process GPU runner**, and **Dec 14, 2026 City Council deliverables** without burning context or re-deriving static manifests.

---

## 1. Repository Files & Bridge Reference (`therealwindycity/therealwindycity`, branch `main`)

* **12 GB Colab GPU Saturator (`v7.1.0`):** `ops/gpu_saturation/colab_12gb_gpu_saturator.py` (`MultiProcessGpuBatchRunner` + `GpuSaturationPool` across WhisperX `large-v3-turbo`, RapidOCR, and `h264_nvenc`)
* **18,420-Job Backlog (`v6.0.0`):** `ops/mcp_work_queue/cheyenne_master_backlog_v6.json`
* **SQLite Queue Materializer:** `ops/mcp_work_queue/cheyenne_job_generator.py`
* **Dec 14 Red-Team Dossier:** `ops/deliverables/2026-12-14_cheyenne_redteam_dossier.md`
* **Episode 2 Script & EDL:** `ops/deliverables/ep02_point_of_order_script_edl.json`
* **Facebook Launch Pack & Link Map:** `ops/deliverables/facebook_launch_pack_master_link_map.md`
* **Agent Mode / CLI Runner:** `ops/arena/rwc_arena_agent_runner.py`
* **Worker Service:** `rwc-win-bridge` (`v7.3.0`, `/mcp`, `/agent/worker.py`, `/api/worker/saturate`, `/api/worker/refill`)

---

## 2. Claude Code CLI Single-Paste Execution Block

Run this in a terminal or Claude Code shell to inspect the live queue, pull the GPU saturator and backlog files, and run a 12 GB GPU saturation round:

```bash
mkdir -p /tmp/rwc_claude_ops && cd /tmp/rwc_claude_ops && \
python3 - <<'PY'
import urllib.request
from pathlib import Path

BASE = "https://raw.githubusercontent.com/therealwindycity/therealwindycity/main"
FILES = [
    "ops/gpu_saturation/colab_12gb_gpu_saturator.py",
    "ops/mcp_work_queue/cheyenne_master_backlog_v6.json",
    "ops/deliverables/2026-12-14_cheyenne_redteam_dossier.md",
    "ops/deliverables/ep02_point_of_order_script_edl.json",
    "ops/deliverables/facebook_launch_pack_master_link_map.md",
]
for rel in FILES:
    dest = Path(Path(rel).name)
    req = urllib.request.Request(f"{BASE}/{rel}", headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        dest.write_text(r.read().decode("utf-8"), encoding="utf-8")
    print(f"Fetched {dest} ({dest.stat().st_size} bytes)")
PY
python3 colab_12gb_gpu_saturator.py --out-dir ./mp_gpu_runs --asr-procs 1 --ocr-procs 2 --nvenc-procs 2 --rounds 2
```

---

## 3. High-Leverage Prompts for a Paid Claude Session

### A. Audit & Tighten the Dec 14, 2026 Cheyenne Council Dossier
```text
Inspect ops/deliverables/2026-12-14_cheyenne_redteam_dossier.md and ops/mcp_work_queue/cheyenne_master_backlog_v6.json in therealwindycity/therealwindycity.
Audit every statute citation (W.S. 15-1-112(b)(i)(D), W.S. 15-1-115, W.S. 16-4-403(a)), ordinance/UDC tag (2026-fall-c1a89af868, 2026-fall-395b2cc173, 2026-fall-1987039a0b, 2026-fall-bca742913e, o-2af7d986), and dollar figure ($10 conveyance of $39,700 parcel, $10.89M consent items).
Keep all claims strictly anchored to the public record and output a tight, non-repetitive 3-minute dais read-aloud plus a clerk verification table.
```

### B. Expand & Validate Remaining Documentary Episodes (`ep01`, `ep03`–`ep20`)
```text
Using the schema and pacing of ops/deliverables/ep02_point_of_order_script_edl.json and the episode list in ops/mcp_work_queue/cheyenne_master_backlog_v6.json, generate a 4-Act narration script and EDL JSON for ep01_the_rubber_stamp_machine and ep03_data_center_year_power_water_secrecy.
Keep every claim strictly grounded in public records and statutes without adding unverified facts.
```

### C. Tune 12 GB Colab GPU Saturation Without OOM
```text
Inspect ops/gpu_saturation/colab_12gb_gpu_saturator.py.
Given a 12 GB VRAM GPU (T4 or L4) running WhisperX large-v3-turbo (FP16), RapidOCR ONNX, and ffmpeg h264_nvenc, propose exact process counts and batch sizes for low-VRAM vs. high-throughput runs, and write a clean CLI check that parses mp_gpu_saturation_report.json and worker_checkpoint.sqlite.
```
