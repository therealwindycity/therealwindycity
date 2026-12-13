# RWC Master Completion & Auto-Saturation Runbook (v3.0.0)

## 1. Live System Snapshot (2026-12-13 UTC)
- **Public Archive (The Real Windy City):** 74,655 documents across 496/591 registry cities in 44 states (10,139 WY docs: 6,370 Cheyenne, 2,036 Casper, 999 Green River).
- **Local 100GB Corpus (`corpus_50gb_files`):** 72,800+ files / 89.06+ GB indexed; **10,001 exact duplicate hash groups (38,948 redundant files = 59.109 GB reclaimable)**.
- **National Swarm (`rwc_swarm_queue`):** 647 total units; 376 `flushed_to_git`, 127 `completed_d1` (16,924 docs), 67 `git_done` (7,852 docs), 18 `git_claimed` (3,460 docs), **58 `pending` (8,213 docs — after reaping 11 expired `arena-*` leases)**, 1 `known_bad`.
- **Doc Results (`doc_results`):** 42,643 total (`34,789 extracted`, `1,897 text_empty` scanned PDFs queued for GPU OCR, `2,555 failed`, `2,525 not_pdf`, `877 mismatch`).
- **Root Bottleneck 1 (Solved in v3.0.0):** 81 of 87 `stopped_hosts` are `*.api.civicclerk.com` HTTP 403 blocks on cloud IPs. All 32 pending CivicClerk units (4,373 docs) are now strictly affinity-routed to **residential egress** nodes (`windows-primary` / Termux LTE).
- **Root Bottleneck 2 (Solved in v3.0.0):** 72,800 individual file upserts hit Cloudflare D1 Free Tier's 100,000 rows/day write cap. `rwc-win-bridge` v3.0.0 adds a **Quota-Shedding Edge Lease Ledger** so workers continue saturating and writing local JSONL/GitHub outputs with zero stalls, plus 10-minute thrifty heartbeats and local-first SQLite indexing.

## 2. Six-Phase End-to-End Completion Pipeline
1. **Phase 1 — Local 100GB Storage Reclaim & Assimilation (`residential`):** Complete scan into local SQLite, dry-run & quarantine 38,948 duplicate files (+59.1 GB free), assimilate canonical `SEC-01`..`SEC-06` buckets.
2. **Phase 2 — Wyoming Master Shard Parity (`residential` + `cloud_cpu`):** Populate `rwc_shard_wy` from 450 docs to 10,139+ WY docs (Cheyenne, Casper, Green River, Laramie, Jackson), rebuild FTS5, load `meetings`, `ordinances`, `speaker_clips`, `laws`.
3. **Phase 3 — National 591-City Swarm Drain (`residential` + `cloud_cpu`):**
   - Residential lane drains 32 CivicClerk units (4,373 docs) + 5 `git_claimed` CivicClerk units.
   - Cloud CPU lane drains 26 non-CivicClerk units (3,840 docs, auto-skipping `stopped_hosts`), flushes 127 `completed_d1` (16,924 docs) + 67 `git_done` (7,852 docs) to shards/Git, and onboards the remaining 95 zero-doc registry cities.
4. **Phase 4 — GPU MIMO Factory (`gpu` — Colab T4/A100, Kaggle 2xT4, Lightning L4):**
   - `map_ocr`: 1,897 national `text_empty` scanned PDFs via Docling v2 / PaddleOCR.
   - `map_asr`: 36+ 2026 Cheyenne & WY meetings via `faster-whisper-large-v3-turbo` / WhisperX diarization.
   - `map_nvenc`: H.264 NVENC civic proof reels (PLAY/FREEZE/PROVE/ZOOM).
   - Automatic `reduce_*` barrier unlock when last sibling `map_*` chunk finishes.
5. **Phase 5 — Cognitive & Statutory Audit Layer (`llm_agent` MCP Workers):**
   - Tier-3/4/5 statutory nullity (`W.S. 15-1-115`, `16-4-405`) & `veracity_contradiction_matrix` dossiers (starting with Dec 14 Council).
   - Batch phylogenetic classification (`Lineage A` Operator vs `Lineage B` Builder) of 13,336 `SEC-03` chat archives & 7,864 `SEC-07` files into `archive_catalog` and `project_constellations`.
   - Structured Facebook cross-post video link-map matrix.
6. **Phase 6 — Persistent Multi-Cloud Control Plane & Zero-Quota Scaling:**
   - Live Operations HUD at `/hud` and `rwc-ops-hud.pages.dev`.
   - Offload high-volume writes to Oracle Cloud Always Free (4 OCPU / 24 GB RAM / 200 GB block) or R2/GitHub data shards; rotate HF Space token (401) and add GitHub PAT `workflows:write` (403).

## 3. Instant Add-On Worker Saturation Protocol
- **MCP AI Agents (Claude / Gemini / GPT / Perplexity):** Connect to `/mcp`, call `join_and_saturate(worker_type="llm_agent", max_concurrency=6)`, process bundle, loop `report_and_refill`.
- **Compute / GPU / Termux / Windows / Linux Nodes:** Pull `/agent/worker.py` and run. Auto-detects GPU (`nvidia-smi`), CPU cores, and egress class; hits `/api/worker/saturate` and saturates `ThreadPoolExecutor` to 100% capacity with zero idle gaps.
