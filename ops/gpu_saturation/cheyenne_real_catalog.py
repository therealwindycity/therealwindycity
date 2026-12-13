#!/usr/bin/env python3
"""
RWC REAL CHEYENNE CATALOG BUILDER (v8.0.0)
==========================================
Builds a 100% real, verifiable Cheyenne job queue directly from:
  1. Internet Archive `collection:cochwy` (all 2026 + historical Cheyenne videos)
  2. Verified 2026 Cheyenne Granicus & cheyennecity.org PDF attachments/minutes/agendas
  3. Optional local JSON/JSONL file (`--extra-docs`) exported from the archive

Supports deterministic multi-agent sharding (`assign_shard`) so multiple Colab/GPU
nodes partition the entire real Cheyenne backlog with ZERO overlap and ZERO D1 writes.
"""

import argparse
import hashlib
import json
import urllib.parse
import urllib.request
from pathlib import Path

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"

# Verified real 2026 Cheyenne PDFs directly from the Cheyenne public archive
VERIFIED_2026_CHEYENNE_DOCS = [
    {"doc_id": "cheyenne:105744", "date": "2026-11-23", "meeting": "2026-11-23-council", "title": "Official minutes (Granicus) 2026-11-23", "url": "https://cheyenne.granicus.com/DocumentViewer.php?file=cheyenne_478359d9184401955eb26fd6a667705d.pdf"},
    {"doc_id": "cheyenne:105743", "date": "2026-11-09", "meeting": "2026-11-09-council", "title": "Official minutes (Granicus) 2026-11-09", "url": "https://cheyenne.granicus.com/DocumentViewer.php?file=cheyenne_19ba2b36745b6afba6c240d85d38fbad.pdf"},
    {"doc_id": "cheyenne:105742", "date": "2026-10-26", "meeting": "2026-10-26-council", "title": "Official minutes (Granicus) 2026-10-26", "url": "https://cheyenne.granicus.com/DocumentViewer.php?file=cheyenne_740ab3049f2e7e143ca88004317ff695.pdf"},
    {"doc_id": "cheyenne:105739", "date": "2026-09-28", "meeting": "2026-09-28-council", "title": "Official minutes (Granicus) 2026-09-28", "url": "https://cheyenne.granicus.com/DocumentViewer.php?file=cheyenne_578cdf54b255036382df85b6051b8c25.pdf"},
    {"doc_id": "cheyenne:703", "date": "2026-09-22", "meeting": "2026-09-22-finance", "title": "Resolution Optional 1% Sales Tax 2027-2030", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1444&meta_id=150582"},
    {"doc_id": "cheyenne:704", "date": "2026-09-22", "meeting": "2026-09-22-finance", "title": "Resolution Re-appropriating FY2026 Budget", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1444&meta_id=150580"},
    {"doc_id": "cheyenne:705", "date": "2026-09-22", "meeting": "2026-09-22-finance", "title": "WY Rural Public Transit FY2027 Subrecipient Agreement", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1444&meta_id=150578"},
    {"doc_id": "cheyenne:706", "date": "2026-09-22", "meeting": "2026-09-22-finance", "title": "Agreement Putt Hutt Lions Park", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1444&meta_id=150576"},
    {"doc_id": "cheyenne:707", "date": "2026-09-22", "meeting": "2026-09-22-finance", "title": "Lease Agreement Cheyenne Depot Museum", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1444&meta_id=150574"},
    {"doc_id": "cheyenne:708", "date": "2026-09-22", "meeting": "2026-09-22-finance", "title": "L.N. Curtis Firefighting Turnout Gear Purchase", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1444&meta_id=150572"},
    {"doc_id": "cheyenne:709", "date": "2026-09-22", "meeting": "2026-09-22-finance", "title": "Axon Enterprise CPD In-Car Cameras Purchase", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1444&meta_id=150570"},
    {"doc_id": "cheyenne:710", "date": "2026-09-22", "meeting": "2026-09-22-finance", "title": "Bid E-1-27 Compost Facility Waste Hauling", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1444&meta_id=150568"},
    {"doc_id": "cheyenne:711", "date": "2026-09-22", "meeting": "2026-09-22-finance", "title": "Bid E-2-27 Special Operations SUV Fire Rescue", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1444&meta_id=150566"},
    {"doc_id": "cheyenne:712", "date": "2026-09-22", "meeting": "2026-09-22-finance", "title": "Bid E-3-27 Forestry 4x4 Chipper Dump Bed", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1444&meta_id=150564"},
    {"doc_id": "cheyenne:687", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Ordinance 3rd Reading Annexation West of Roundtop Rd", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150549"},
    {"doc_id": "cheyenne:688", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Ordinance 3rd Reading Zoning AG and P Roundtop Rd", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150547"},
    {"doc_id": "cheyenne:689", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Ordinance 3rd Reading Rezone AG Roundtop Happy Jack", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150545"},
    {"doc_id": "cheyenne:690", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Ordinance 2nd Reading Annexation South of I-80 Otto Rd", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150543"},
    {"doc_id": "cheyenne:691", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Ordinance 2nd Reading Zoning AG and LI Otto Rd", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150541"},
    {"doc_id": "cheyenne:692", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Ordinance 2nd Reading Rezone South of I-80 Otto Rd", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150538"},
    {"doc_id": "cheyenne:693", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Ordinance 2nd Reading Rezone Campstool Rd", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150536"},
    {"doc_id": "cheyenne:694", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Ordinance 2nd Reading Annexation South Greeley Hwy", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150534"},
    {"doc_id": "cheyenne:695", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Ordinance 2nd Reading Zoning AG South Greeley Hwy", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150532"},
    {"doc_id": "cheyenne:696", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Ordinance 2nd Reading Rezone South Greeley Hwy", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150530"},
    {"doc_id": "cheyenne:697", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Resolution Comprehensive Climate Action Plan 144p", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150528"},
    {"doc_id": "cheyenne:698", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Resolution PlanCheyenne Future Land Use Map Amendment", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150526"},
    {"doc_id": "cheyenne:699", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Resolution Overruling Planning Commission PUDC-26-176", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150524"},
    {"doc_id": "cheyenne:700", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Resolution PlanCheyenne Future Land Use South Greeley", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150522"},
    {"doc_id": "cheyenne:701", "date": "2026-09-21", "meeting": "2026-09-21-psc", "title": "Resolution Special Use Gaming Center Simulcasting", "url": "https://cheyenne.granicus.com/MetaViewer.php?view_id=5&event_id=1443&meta_id=150520"},
    {"doc_id": "cheyenne:fc-09-09-26-agenda", "date": "2026-09-09", "meeting": "2026-09-09-finance", "title": "Finance Committee Agenda 2026-09-09", "url": "https://www.cheyennecity.org/files/sharedassets/public/v/1/your-government/city-council/fc-2026/fc-09-09-26-agenda.pdf"},
    {"doc_id": "cheyenne:fc-09-09-26-minutes", "date": "2026-09-09", "meeting": "2026-09-09-finance", "title": "Finance Committee Minutes 2026-09-09", "url": "https://www.cheyennecity.org/files/sharedassets/public/v/1/your-government/city-council/fc-2026/fc-09-09-26-minutes.pdf"},
    {"doc_id": "cheyenne:psc-09-08-26-agenda", "date": "2026-09-08", "meeting": "2026-09-08-psc", "title": "PSC Agenda 2026-09-08", "url": "https://www.cheyennecity.org/files/sharedassets/public/v/1/your-government/city-council/psc-2026/psc-09-08-26-agenda.pdf"},
    {"doc_id": "cheyenne:psc-09-08-26-minutes", "date": "2026-09-08", "meeting": "2026-09-08-psc", "title": "PSC Minutes 2026-09-08", "url": "https://www.cheyennecity.org/files/sharedassets/public/v/1/your-government/city-council/psc-2026/psc-09-08-26-minutes.pdf"},
    {"doc_id": "cheyenne:ws-08-28-26-agenda", "date": "2026-08-28", "meeting": "2026-08-28-work", "title": "Work Session Cox Ranch Annexation Updates 2026-08-28", "url": "https://www.cheyennecity.org/files/sharedassets/public/v/1/your-government/city-council/wscow-2026/ws-08-28-26-agenda-final.pdf"},
    {"doc_id": "cheyenne:cc-08-24-26-minutes", "date": "2026-08-24", "meeting": "2026-08-24-council", "title": "City Council Minutes 2026-08-24", "url": "https://cheyenne.granicus.com/DocumentViewer.php?file=cheyenne_eb3d64eee18886d80e21ed084bcc3715.pdf&view=1"},
    {"doc_id": "cheyenne:ws-08-21-26-agenda", "date": "2026-08-21", "meeting": "2026-08-21-work", "title": "Work Session Urban Farm UDC Updates 2026-08-21", "url": "https://www.cheyennecity.org/files/sharedassets/public/v/1/your-government/city-council/wscow-2026/ws-08-21-26-agenda.pdf"},
    {"doc_id": "cheyenne:fc-08-18-26-minutes", "date": "2026-08-18", "meeting": "2026-08-18-finance", "title": "Finance Committee Minutes 2026-08-18", "url": "https://www.cheyennecity.org/files/sharedassets/public/v/1/your-government/city-council/fc-2026/fc-08-18-26-minutes.pdf"},
    {"doc_id": "cheyenne:cc-08-10-26-minutes", "date": "2026-08-10", "meeting": "2026-08-10-council", "title": "City Council Minutes 2026-08-10", "url": "https://cheyenne.granicus.com/DocumentViewer.php?file=cheyenne_df60b5b34813f051a72fdf249eb3c53d.pdf&view=1"},
    {"doc_id": "cheyenne:cc-07-27-26-minutes", "date": "2026-07-27", "meeting": "2026-07-27-council", "title": "City Council Minutes 2026-07-27", "url": "https://cheyenne.granicus.com/DocumentViewer.php?file=cheyenne_7a0a266e7cd603db023cc8c2c4f01b99.pdf&view=1"},
]


def fetch_json(url: str, timeout: int = 30) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def harvest_cochwy_archive_videos(max_pages: int = 10) -> list:
    """Pull every real Cheyenne public meeting video identifier from Internet Archive `collection:cochwy`."""
    videos = []
    seen = set()
    for page in range(1, max_pages + 1):
        qs = urllib.parse.urlencode([
            ("q", "collection:cochwy"),
            ("fl[]", "identifier"),
            ("fl[]", "title"),
            ("fl[]", "date"),
            ("sort[]", "date desc"),
            ("rows", "250"),
            ("page", str(page)),
            ("output", "json"),
        ])
        url = f"https://archive.org/advancedsearch.php?{qs}"
        try:
            data = fetch_json(url, timeout=30)
            docs = (data.get("response") or {}).get("docs") or []
            if not docs:
                break
            for d in docs:
                ident = str(d.get("identifier") or "").strip()
                if not ident or ident in seen:
                    continue
                seen.add(ident)
                date_str = str(d.get("date") or "")[:10]
                is_2026 = date_str.startswith("2026") or ("2026" in ident) or ("-26-" in ident)
                videos.append({
                    "item_id": f"cochwy:asr:{ident}",
                    "lane": "gpu_whisperx_asr_2026" if is_2026 else "gpu_whisperx_asr_hist",
                    "slug": ident,
                    "archive_id": ident,
                    "media_url": f"https://archive.org/details/{ident}",
                    "title": str(d.get("title") or ident),
                    "date": date_str,
                    "priority": 100 if is_2026 else 50,
                })
        except Exception as e:
            print(f"[CATALOG WARN] Archive page {page}: {e}", flush=True)
            break
    return videos


def harvest_cheyenne_docs(extra_docs_path: str = "") -> list:
    """Build real Cheyenne document OCR queue from verified 2026 PDFs + optional extra local JSON."""
    docs = []
    seen_urls = set()

    def _add(doc_id, title, url, date="", meeting=""):
        u = str(url or "").strip()
        if not u or u in seen_urls or not u.startswith("http"):
            return
        seen_urls.add(u)
        docs.append({
            "item_id": f"doc:ocr:{doc_id}",
            "lane": "gpu_pdf_ocr_and_zoom_crops",
            "doc_id": str(doc_id),
            "title": str(title or doc_id)[:180],
            "doc_url": u,
            "date": str(date or "")[:10],
            "meeting": str(meeting or ""),
            "priority": 100 if str(date or "").startswith("2026") else 60,
        })

    for d in VERIFIED_2026_CHEYENNE_DOCS:
        _add(d["doc_id"], d["title"], d["url"], d["date"], d["meeting"])

    if extra_docs_path:
        p = Path(extra_docs_path)
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                arr = raw if isinstance(raw, list) else (raw.get("documents") or raw.get("items") or [])
                for row in arr:
                    if isinstance(row, dict) and row.get("url"):
                        _add(
                            row.get("id") or hashlib.sha1(str(row["url"]).encode()).hexdigest()[:12],
                            row.get("title") or "Cheyenne Document",
                            row["url"],
                            row.get("date") or "",
                            row.get("meeting") or "",
                        )
            except Exception as e:
                print(f"[CATALOG WARN] extra_docs load failed: {e}", flush=True)

    return docs


def build_nvenc_clip_jobs(videos: list) -> list:
    """Create real NVENC highlight-clip extraction jobs from 2026 Cheyenne meetings."""
    clips = []
    for v in videos:
        if v.get("lane") != "gpu_whisperx_asr_2026":
            continue
        ident = v["archive_id"]
        clips.append({
            "item_id": f"cochwy:clip:{ident}:intro",
            "lane": "gpu_cinema_blitz_speaker_clips",
            "slug": f"{ident}_intro_clip",
            "meeting": ident,
            "archive_id": ident,
            "media_url": v["media_url"],
            "start_sec": 30.0,
            "duration": 45.0,
            "title": v["title"],
            "date": v["date"],
            "priority": 90,
        })
    return clips


def assign_shard(item_id: str, shard_total: int) -> int:
    if shard_total <= 1:
        return 0
    return int(hashlib.sha1(item_id.encode("utf-8")).hexdigest()[:8], 16) % shard_total


def build_catalog(cache_path: Path, max_archive_pages: int = 8, extra_docs_path: str = "") -> dict:
    videos = harvest_cochwy_archive_videos(max_pages=max_archive_pages)
    docs = harvest_cheyenne_docs(extra_docs_path=extra_docs_path)
    clips = build_nvenc_clip_jobs(videos)

    catalog = {
        "catalog_version": "8.0.0",
        "counts": {
            "asr_2026": sum(1 for v in videos if v["lane"] == "gpu_whisperx_asr_2026"),
            "asr_hist": sum(1 for v in videos if v["lane"] == "gpu_whisperx_asr_hist"),
            "ocr_docs": len(docs),
            "nvenc_clips": len(clips),
            "total_real_jobs": len(videos) + len(docs) + len(clips),
        },
        "asr_items": videos,
        "ocr_items": docs,
        "nvenc_items": clips,
    }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(catalog, indent=2), encoding="utf-8")
    return catalog


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Build real Cheyenne archive catalog (v8.0.0)")
    ap.add_argument("--out", default="./rwc_cheyenne_v8/cheyenne_real_catalog.json")
    ap.add_argument("--max-pages", type=int, default=8)
    ap.add_argument("--extra-docs", default="")
    args = ap.parse_args()
    cat = build_catalog(Path(args.out), max_archive_pages=args.max_pages, extra_docs_path=args.extra_docs)
    print(json.dumps(cat["counts"], indent=2), flush=True)
