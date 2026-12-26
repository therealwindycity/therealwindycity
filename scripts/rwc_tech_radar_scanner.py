#!/usr/bin/env python3
"""
rwc_tech_radar_scanner.py v1.1.0 — Automated Bleeding-Edge Tech Radar & RWC Mashup Scanner
Runs on windows-primary (Windows Scheduled Task RWC-TechRadar-AutoScan every 12h as SYSTEM)
or OCI E2.1.Micro (systemd timer).
Polls HN Algolia, Hugging Face Daily Papers, GitHub Search, and arXiv, scores strictly against
RWC's stack fingerprint (title-only on HN to eliminate query-echo false positives), and ingests
into Cloudflare Worker rwc-tech-radar -> D1 tech_radar_intel.
"""

import datetime
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

KEYWORDS = [
    (re.compile(r"duckdb|parquet|iceberg|byte[- ]?range", re.I), "edge_analytics", 14,
     "Compile Cheyenne + 45-state captions/votes into Zstd Parquet on Cloudflare R2 for $0 DuckDB-WASM browser SQL."),
    (re.compile(r"transformers\.js|webgpu|onnx.*web|client[- ]?side.*rag|hnsw", re.I), "edge_ai", 13,
     "Layer browser WebGPU embeddings + sharded HNSW over Cheyenne transcripts for zero-API-cost offline civic RAG."),
    (re.compile(r"c2pa|tlog|tessera|sunlight|merkle|transparency log|provenance|rfc\s*3161", re.I), "cryptographic_provenance", 14,
     "Anchor nightly Cheyenne agenda PDFs and clipped meeting videos in C2SP tlog-tiles static Merkle logs + C2PA manifests."),
    (re.compile(r"catala|z3|smt solver|formal.*law|neuro[- ]?symbolic.*legal|deontic|statut", re.I), "computational_law", 13,
     "Formalize W.S. 15-1-115, 15-1-401, and 16-4-405 constraints into executable SMT checks against 1st-reading ordinances."),
    (re.compile(r"zkemail|zktls|zk[- ]?snark|zkvm|anon aadhaar|zero[- ]?knowledge", re.I), "zk_civic", 10,
     "Evaluate DKIM/zkEmail or zkTLS proofs for anonymous Laramie County constituent attestation without trusted setup."),
    (re.compile(r"\bocr\b|docling|olmocr|lightonocr|glm[- ]?ocr|paddleocr|mineru|vlm.*pdf", re.I), "gpu_ocr", 14,
     "Benchmark on Colab/Kaggle T4 or Ollama windows-primary to accelerate scanned municipal packet/budget table extraction."),
    (re.compile(r"\bmcp\b|model context protocol|agent2agent|\ba2a\b|agent card", re.I), "multi_agent_protocol", 13,
     "Wire into rwc-control-plane-mcp / .well-known/agent-card.json for cross-city statutory diffing and tool federation."),
    (re.compile(r"atproto|at protocol|bluesky.*lexicon|ipfs|cidv1|car archive", re.I), "decentralized_archive", 10,
     "Mirror Cheyenne ordinance readings and clips as content-addressed CIDs / ATProto Lexicons immune to platform throttling."),
    (re.compile(r"cloudflare.*(d1|r2|worker|durable)|sqlite.*(fts5|vec|wasm)", re.I), "orchestration", 12,
     "Upgrade rwc_master_control / rwc-query-engine-mcp edge indexing, caching, and zero-egress R2 data tiering."),
    (re.compile(r"whisper|diariz|asr|speech[- ]?to[- ]?text|transcript", re.I), "audio_pipeline", 11,
     "Drop into Colab/Kaggle T4 council transcription pipeline to cut diarization errors and attribution drift."),
]

NOISE_RE = re.compile(r"doom|remove[- ]?ai[- ]?watermark|kicad|gameboy|minecraft", re.I)


def load_bridge_config():
    token = os.environ.get("RWC_RADAR_TOKEN", "")
    host = os.environ.get("RWC_RADAR_HOST", "")
    for bridge_path in (r"C:\rwc_core\win_cloud_bridge_v2.py", r"C:\rwc_core\win_cloud_bridge_v3.py"):
        if (not token or not host) and os.path.exists(bridge_path):
            txt = open(bridge_path, "r", encoding="utf-8", errors="ignore").read()
            if not token:
                m = re.search(r"rwc_br_[0-9a-f]{24,64}", txt)
                if m:
                    token = m.group(0)
            if not host:
                m = re.search(r"rwc-win-bridge\.([a-z0-9\-]+\.workers\.dev)", txt)
                if m:
                    host = f"rwc-tech-radar.{m.group(1)}"
    return token, host


def classify_and_score(title, summary, base_score=70):
    hay = f"{title} {summary}"
    if NOISE_RE.search(hay):
        return None
    best = None
    score = base_score
    matched = set()
    for rx, cat, boost, plan in KEYWORDS:
        if rx.search(hay):
            matched.add(cat)
            if best is None or boost > best[1]:
                best = (cat, boost, plan)
            score += boost // 2
    if best is None:
        return None
    if len(matched) >= 2:
        score += 6
    score = max(68, min(97, score))
    return {"category": best[0], "priority_score": score, "incorporation_plan": best[2]}


def slug_id(prefix, raw):
    clean = re.sub(r"[^a-z0-9]+", "-", str(raw or "").lower()).strip("-")[:48]
    return f"auto:{prefix}:{clean}"


def http_get(url, headers=None, timeout=18):
    req = urllib.request.Request(url, headers={"User-Agent": "RWC-Tech-Radar/1.1", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def scan_hn():
    queries = [
        "DuckDB WASM Parquet",
        "Transformers.js WebGPU",
        "MCP A2A agent",
        "C2PA transparency log",
        "open source OCR VLM",
        "Cloudflare D1 R2 SQLite",
    ]
    since = int(time.time()) - 45 * 86400
    items = []
    for q in queries:
        qs = urllib.parse.urlencode({
            "tags": "story",
            "hitsPerPage": 6,
            "numericFilters": f"points>25,created_at_i>{since}",
            "query": q,
        })
        try:
            data = json.loads(http_get(f"https://hn.algolia.com/api/v1/search_by_date?{qs}"))
        except Exception:
            continue
        for h in data.get("hits", []):
            title = h.get("title") or ""
            oid = h.get("objectID") or ""
            pts = int(h.get("points") or 0)
            cmts = int(h.get("num_comments") or 0)
            link = h.get("url") or f"https://news.ycombinator.com/item?id={oid}"
            # Score strictly against title to avoid query-echo false positives
            cls = classify_and_score(title, "", 72 + min(10, pts // 50))
            if not cls:
                continue
            items.append({
                "intel_id": slug_id("hn", oid),
                "category": cls["category"],
                "tool_name": title[:140],
                "source_url": link,
                "license_notes": f"HN ({pts} pts, {cmts} comments)",
                "capability_summary": f"HN signal ({(h.get('created_at') or '')[:10]}): {title}"[:360],
                "incorporation_plan": cls["incorporation_plan"],
                "priority_score": cls["priority_score"],
            })
    return items


def scan_hf_papers():
    items = []
    try:
        data = json.loads(http_get("https://huggingface.co/api/daily_papers?limit=40"))
    except Exception:
        return items
    if not isinstance(data, list):
        return items
    for entry in data:
        p = entry.get("paper") or entry
        title = p.get("title") or entry.get("title") or ""
        summary = re.sub(r"\s+", " ", p.get("summary") or entry.get("summary") or "").strip()
        pid = p.get("id") or title
        cls = classify_and_score(title, summary, 74)
        if not cls:
            continue
        items.append({
            "intel_id": slug_id("hfpaper", pid),
            "category": cls["category"],
            "tool_name": title[:140],
            "source_url": f"https://huggingface.co/papers/{pid}" if p.get("id") else "https://huggingface.co/papers",
            "license_notes": "HF Daily Paper / Research",
            "capability_summary": (summary or title)[:360],
            "incorporation_plan": cls["incorporation_plan"],
            "priority_score": cls["priority_score"],
        })
    return items


def scan_github():
    queries = [
        "topic:duckdb-wasm stars:>80",
        "topic:model-context-protocol stars:>300",
        "c2pa OR tlog-tiles stars:>100",
        "ocr vlm pdf markdown stars:>500",
    ]
    items = []
    for q in queries:
        qs = urllib.parse.urlencode({"q": q, "sort": "updated", "order": "desc", "per_page": 5})
        try:
            data = json.loads(http_get(
                f"https://api.github.com/search/repositories?{qs}",
                headers={"Accept": "application/vnd.github+json"},
            ))
        except Exception:
            continue
        for repo in data.get("items", []):
            name = repo.get("full_name") or ""
            desc = repo.get("description") or ""
            stars = int(repo.get("stargazers_count") or 0)
            cls = classify_and_score(name, desc, 74 + min(8, stars // 1000))
            if not cls:
                continue
            lic = (repo.get("license") or {}).get("spdx_id") or "Check repo license"
            items.append({
                "intel_id": slug_id("gh", name),
                "category": cls["category"],
                "tool_name": f"{name} ({stars} stars)",
                "source_url": repo.get("html_url") or "",
                "license_notes": lic,
                "capability_summary": (desc or f"GitHub repo {name}")[:360],
                "incorporation_plan": cls["incorporation_plan"],
                "priority_score": cls["priority_score"],
            })
    return items


def scan_arxiv():
    q = 'all:(Catala OR "neuro-symbolic" OR WebGPU OR "Model Context Protocol" OR C2PA OR "transparency log") AND (cat:cs.AI OR cat:cs.IR OR cat:cs.CR OR cat:cs.PL)'
    qs = urllib.parse.urlencode({
        "search_query": q,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
        "max_results": 12,
    })
    items = []
    try:
        xml_text = http_get(f"https://export.arxiv.org/api/query?{qs}")
        root = ET.fromstring(xml_text)
    except Exception:
        return items
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for entry in root.findall("a:entry", ns):
        id_el = entry.find("a:id", ns)
        ti_el = entry.find("a:title", ns)
        su_el = entry.find("a:summary", ns)
        if id_el is None or ti_el is None:
            continue
        url = (id_el.text or "").strip()
        aid = url.rsplit("/", 1)[-1]
        title = re.sub(r"\s+", " ", ti_el.text or "").strip()
        summary = re.sub(r"\s+", " ", (su_el.text if su_el is not None else "") or "").strip()
        cls = classify_and_score(title, summary, 73)
        if not cls:
            continue
        items.append({
            "intel_id": slug_id("arxiv", aid),
            "category": cls["category"],
            "tool_name": f"{title[:120]} [arXiv:{aid}]",
            "source_url": url,
            "license_notes": "arXiv Preprint",
            "capability_summary": summary[:360],
            "incorporation_plan": cls["incorporation_plan"],
            "priority_score": cls["priority_score"],
        })
    return items


def main():
    t0 = time.time()
    token, host = load_bridge_config()
    if not token or not host:
        print(json.dumps({"ok": False, "error": "Missing bridge token or worker host"}))
        sys.exit(1)

    hn = scan_hn()
    hf = scan_hf_papers()
    gh = scan_github()
    ax = scan_arxiv()

    dedup = {}
    for item in hn + hf + gh + ax:
        iid = item["intel_id"]
        if iid not in dedup or item["priority_score"] > dedup[iid]["priority_score"]:
            dedup[iid] = item

    top = sorted(dedup.values(), key=lambda x: x["priority_score"], reverse=True)[:25]
    now_tag = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d-%H%M")
    payload = {
        "session_id": f"radar-auto-{now_tag}",
        "source_node": os.environ.get("RWC_NODE_ID", "windows-primary"),
        "metrics": {
            "hn": len(hn),
            "hf_papers": len(hf),
            "github": len(gh),
            "arxiv": len(ax),
            "deduped": len(dedup),
            "duration_ms": int((time.time() - t0) * 1000),
        },
        "items": top,
    }

    req = urllib.request.Request(
        f"https://{host}/ingest",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-RWC-Token": token,
            "User-Agent": "RWC-Tech-Radar/1.1",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        res_body = json.loads(resp.read().decode("utf-8", errors="replace"))

    out = {
        "ok": True,
        "worker_response": res_body,
        "metrics": payload["metrics"],
        "top_5": [{"id": x["intel_id"], "cat": x["category"], "score": x["priority_score"], "name": x["tool_name"]} for x in top[:5]],
    }
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
