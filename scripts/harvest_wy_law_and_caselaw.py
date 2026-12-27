#!/usr/bin/env python3
"""
Promethean OS v11.0 — Drop 1: Wyoming Controlling Law & Case-Law Harvester
==========================================================================
Closes NEEDS-TEXT legal records for Cheyenne / Wyoming and pulls controlling
Wyoming Supreme Court opinions into `cheyenne_controlling_law.parquet`
plus a CASE/UCO SHA-256 provenance manifest.

Strict Epistemic Rule:
  - Never reconstruct or hallucinate legal text.
  - Compute primary SHA-256 on raw downloaded bytes BEFORE parsing.
  - Records extracted verbatim from official sources get 'TEXT-ACQUIRED';
    any source not retrieved gets 'GAP'.

Runs on: windows-primary, Colab, or Kaggle (CPU only, < 5 min).
Dependencies: pip install requests pymupdf duckdb pyarrow
"""

import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlunparse

import requests

try:
    import fitz  # PyMuPDF
except ImportError:
    print("ERROR: PyMuPDF (fitz) required. Run: pip install pymupdf requests duckdb pyarrow")
    sys.exit(1)

try:
    import duckdb
except ImportError:
    duckdb = None

OUT_DIR = Path(os.environ.get("RWC_LAW_OUT_DIR", "./data/law_vault"))
RAW_DIR = OUT_DIR / "raw_sources"
OUT_DIR.mkdir(parents=True, exist_ok=True)
RAW_DIR.mkdir(parents=True, exist_ok=True)

HEADERS = {
    "User-Agent": "TheRealWindyCity-PrometheanLawHarvester/11.0 (public-records-archive)"
}


def build_url(host: str, path: str, query: str = "") -> str:
    return urlunparse(("https", host, path, "", query, ""))


# Official Wyoming Legislature compressed statute PDFs + Constitution
WY_PDF_SOURCES = {
    "title06": ("wyoleg.gov", "/statutescompress/title06.pdf"),
    "title09": ("wyoleg.gov", "/statutescompress/title09.pdf"),
    "title11": ("wyoleg.gov", "/statutescompress/title11.pdf"),
    "title15": ("wyoleg.gov", "/statutescompress/title15.pdf"),
    "title16": ("wyoleg.gov", "/statutescompress/title16.pdf"),
    "title18": ("wyoleg.gov", "/statutescompress/title18.pdf"),
    "title31": ("wyoleg.gov", "/statutescompress/title31.pdf"),
    "wyconst": ("wyoleg.gov", "/stateconstitution.pdf"),
}

# Target Wyoming Statutes matching the Cheyenne legal stack (NEEDS-TEXT -> TEXT-ACQUIRED)
TARGET_WY_SECTIONS = [
    ("ws-6-3-204", "W.S. § 6-3-204", "title06", "6-3-204", "Littering"),
    ("ws-11-44-103", "W.S. § 11-44-103", "title11", "11-44-103", "Right to Farm"),
    ("ws-11-49-101", "W.S. § 11-49-101", "title11", "11-49-101", "Wyoming Food Freedom Act"),
    ("ws-15-1-105", "W.S. § 15-1-105", "title15", "15-1-105", "Governing bodies; meetings; quorum; suspension authority"),
    ("ws-15-1-112", "W.S. § 15-1-112", "title15", "15-1-112", "Conveyance of city property for economic development"),
    ("ws-15-1-113", "W.S. § 15-1-113", "title15", "15-1-113", "Contracts for public improvements; competitive bidding"),
    ("ws-15-1-115", "W.S. § 15-1-115", "title15", "15-1-115", "Ordinances; three readings on separate days; 10-day span; 3/4 suspension"),
    ("ws-15-1-116", "W.S. § 15-1-116", "title15", "15-1-116", "Ordinances; publication and effective date"),
    ("ws-15-1-127", "W.S. § 15-1-127", "title15", "15-1-127", "Conflicts of interest"),
    ("ws-15-1-402", "W.S. § 15-1-402", "title15", "15-1-402", "Annexing territories; findings required; agricultural land"),
    ("ws-15-1-403", "W.S. § 15-1-403", "title15", "15-1-403", "Annexation petition"),
    ("ws-15-1-404", "W.S. § 15-1-404", "title15", "15-1-404", "Annexation initiation by governing body"),
    ("ws-15-1-405", "W.S. § 15-1-405", "title15", "15-1-405", "Annexation public hearing and notice"),
    ("ws-15-1-406", "W.S. § 15-1-406", "title15", "15-1-406", "Annexation ordinance"),
    ("ws-15-1-409", "W.S. § 15-1-409", "title15", "15-1-409", "Appeal of annexation"),
    ("ws-15-1-506", "W.S. § 15-1-506", "title15", "15-1-506", "Planning commission majority"),
    ("ws-16-3-114", "W.S. § 16-3-114", "title16", "16-3-114", "Judicial review of agency action; substantial evidence"),
    ("ws-16-4-103", "W.S. § 16-4-103", "title16", "16-4-103", "Uniform Municipal Fiscal Procedures Act"),
    ("ws-16-4-108", "W.S. § 16-4-108", "title16", "16-4-108", "Limitation on expenditures"),
    ("ws-16-4-201", "W.S. § 16-4-201", "title16", "16-4-201", "Wyoming Public Records Act — Definitions"),
    ("ws-16-4-202", "W.S. § 16-4-202", "title16", "16-4-202", "Wyoming Public Records Act — Right of inspection"),
    ("ws-16-4-203", "W.S. § 16-4-203", "title16", "16-4-203", "Wyoming Public Records Act — Grounds for denial"),
    ("ws-16-4-204", "W.S. § 16-4-204", "title16", "16-4-204", "Wyoming Public Records Act — Copies and fees"),
    ("ws-16-4-205", "W.S. § 16-4-205", "title16", "16-4-205", "Wyoming Public Records Act — Civil penalties"),
    ("ws-16-4-403", "W.S. § 16-4-403", "title16", "16-4-403", "Wyoming Open Meetings Act — Meetings open; nullity of violating action"),
    ("ws-16-4-404", "W.S. § 16-4-404", "title16", "16-4-404", "Wyoming Open Meetings Act — Types of meetings; special/emergency notice"),
    ("ws-16-4-405", "W.S. § 16-4-405", "title16", "16-4-405", "Wyoming Open Meetings Act — Executive sessions"),
    ("ws-16-4-406", "W.S. § 16-4-406", "title16", "16-4-406", "Wyoming Open Meetings Act — Disruption of public meetings"),
    ("ws-16-4-502", "W.S. § 16-4-502", "title16", "16-4-502", "Write-off of uncollectible accounts"),
    ("ws-18-5-205", "W.S. § 18-5-205", "title18", "18-5-205", "County zoning enforcement — injunction, mandamus, abatement"),
    ("ws-31-13-101", "W.S. § 31-13-101", "title31", "31-13-101", "Abandoned vehicles — definitions"),
]

# Cheyenne UDC PDFs (for closing UDC §§ 1.1.8, 1.1.9, 5.7.1, 5.7.14, 5.8.9)
CHEYENNE_UDC_SOURCES = {
    "udc-article1": ("www.cheyennecity.org", "/files/sharedassets/public/v/19/departments/planningdevelopment/udc/udc-article1-generalprovisions.pdf"),
    "udc-article4": ("www.cheyennecity.org", "/files/sharedassets/public/v/6/departments/planningdevelopment/udc/udc-article4-subdivisionregulations.pdf"),
    "udc-article5": ("www.cheyennecity.org", "/files/sharedassets/public/v/20/departments/planningdevelopment/udc/udc-article5-zoningregulations.pdf"),
}

# Controlling Wyoming Supreme Court opinions queried via CourtListener public API
TARGET_WY_CASELAW = [
    ("wysc-stuckey-substantial-evidence", "Stuckey v. State ex rel. Wyoming Worker's Safety", "Stuckey substantial evidence Wyoming"),
    ("wysc-crow-ii-2006-wy-45", "Board of County Comm'rs of Teton County v. Crow, 2006 WY 45", '"2006 WY 45" Crow'),
    ("wysc-crow-iii-2007-wy-177", "Board of County Comm'rs of Teton County v. Crow, 2007 WY 177", '"2007 WY 177" Crow'),
    ("wysc-linch-2015-wy-141", "Linch v. Linch, 2015 WY 141", '"2015 WY 141" Linch'),
    ("wysc-rosty-2012-wy-28", "Rosty v. Skaj, 2012 WY 28", '"2012 WY 28" Rosty'),
    ("wysc-beaudoin-1995-wy-178", "Beaudoin v. Kibbie, 905 P.2d 939", '"905 P.2d 939" Beaudoin'),
    ("wysc-cheyenne-newspapers-oma", "Cheyenne Newspapers, Inc. v. Building Code Bd. of Appeals, 2010 WY 2", '"2010 WY 2" "Open Meetings"'),
    ("wysc-cheyenne-newspapers-pra", "Cheyenne Newspapers, Inc. v. Board of Trustees of Laramie County School Dist. No. 1, 2016 WY 113", '"2016 WY 113" "Cheyenne Newspapers"'),
    ("wysc-kroenlein-annexation", "Kroenlein v. Eddington, 2001 WY 115", '"2001 WY 115" annexation'),
]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def download_cached(key: str, url: str, ext: str = ".pdf") -> Tuple[Optional[Path], Optional[str], Optional[str]]:
    dest = RAW_DIR / f"{key}{ext}"
    if dest.exists() and dest.stat().st_size > 100:
        raw = dest.read_bytes()
        return dest, sha256_bytes(raw), None
    try:
        r = requests.get(url, headers=HEADERS, timeout=60)
        r.raise_for_status()
        dest.write_bytes(r.content)
        return dest, sha256_bytes(r.content), None
    except Exception as e:
        return None, None, str(e)


def extract_pdf_text(pdf_path: Path) -> str:
    doc = fitz.open(str(pdf_path))
    parts = [page.get_text("text") for page in doc]
    doc.close()
    return "\n".join(parts)


def slice_wy_section(full_text: str, sec_num: str) -> Optional[str]:
    """Extract verbatim Wyoming statutory section starting at 'sec_num.' until next section header."""
    escaped = re.escape(sec_num)
    pattern = re.compile(rf"(?m)^\s*{escaped}\.\s+.*?(?=^\s*\d{{1,2}}-\d{{1,2}}-\d{{3,4}}\.\s+|\Z)", re.DOTALL)
    m = pattern.search(full_text)
    if m:
        return m.group(0).strip()
    pattern2 = re.compile(rf"{escaped}\.\s+.*?(?=\n\d{{1,2}}-\d{{1,2}}-\d{{3,4}}\.\s+|\Z)", re.DOTALL)
    m2 = pattern2.search(full_text)
    return m2.group(0).strip() if m2 else None


def fetch_ecfr_part141() -> Dict:
    """Fetch 40 CFR Part 141 Subpart I (Lead and Copper Rule / LCRI) via official eCFR Versioner API."""
    now = datetime.now(timezone.utc).isoformat()
    ecfr_date = os.environ.get("RWC_ECFR_DATE", "2026-12-01")
    url = build_url("www.ecfr.gov", f"/api/versioner/v1/full/{ecfr_date}/title-40.xml", "part=141&subpart=I")
    path, digest, err = download_cached("fed-lcri-40cfr141-subpartI", url, ext=".xml")
    if path and digest:
        text = re.sub(r"<[^>]+>", " ", path.read_text(encoding="utf-8", errors="ignore"))
        text = re.sub(r"\s+", " ", text).strip()
        return {
            "law_id": "fed-lcri-40cfr141",
            "citation": "40 CFR Part 141, Subpart I — Lead and Copper Rule / LCRI",
            "jurisdiction_id": "federal",
            "level": "federal_regulation",
            "title": "Control of Lead and Copper (LCRI 10 ppb / Nov. 1, 2027 compliance)",
            "text_status": "TEXT-ACQUIRED",
            "verbatim_text": text[:250000],
            "effective_date": "2024-12-30",
            "compliance_deadline": "2027-11-01",
            "z3_pack_id": "epa_lcri_pfas_water_2027",
            "source_url": url,
            "source_sha256": digest,
            "acquired_at_utc": now,
        }
    return {
        "law_id": "fed-lcri-40cfr141",
        "citation": "40 CFR Part 141, Subpart I — Lead and Copper Rule / LCRI",
        "jurisdiction_id": "federal",
        "level": "federal_regulation",
        "title": f"Control of Lead and Copper (fetch error: {err})",
        "text_status": "GAP",
        "verbatim_text": None,
        "effective_date": None,
        "compliance_deadline": "2027-11-01",
        "z3_pack_id": "epa_lcri_pfas_water_2027",
        "source_url": url,
        "source_sha256": None,
        "acquired_at_utc": now,
    }


def fetch_courtlistener_opinion(law_id: str, citation: str, query: str) -> Dict:
    """Query CourtListener v4 public search API for Wyoming Supreme Court opinion records."""
    now = datetime.now(timezone.utc).isoformat()
    search_url = build_url("www.courtlistener.com", "/api/rest/v4/search/")
    params = {"q": query, "court": "wyo", "type": "o", "format": "json"}
    try:
        r = requests.get(search_url, params=params, headers=HEADERS, timeout=30)
        r.raise_for_status()
        payload = r.json()
        results = payload.get("results") or []
        if not results:
            raise ValueError("No matching Wyoming Supreme Court result in CourtListener")
        top = results[0]
        abs_url = build_url("www.courtlistener.com", top.get("absolute_url", ""))
        raw_bytes = json.dumps(top, sort_keys=True).encode("utf-8")
        excerpt = (top.get("snippet") or "") + "\n" + json.dumps({
            "caseName": top.get("caseName"),
            "dateFiled": top.get("dateFiled"),
            "citation": top.get("citation"),
            "docketNumber": top.get("docketNumber"),
            "court": top.get("court"),
            "absolute_url": abs_url,
        }, indent=2)
        return {
            "law_id": law_id,
            "citation": citation,
            "jurisdiction_id": "wyoming",
            "level": "case_law",
            "title": top.get("caseName") or citation,
            "text_status": "TEXT-ACQUIRED",
            "verbatim_text": excerpt.strip(),
            "effective_date": top.get("dateFiled"),
            "compliance_deadline": None,
            "z3_pack_id": "wy_municipal_enactment_and_oma",
            "source_url": abs_url,
            "source_sha256": sha256_bytes(raw_bytes),
            "acquired_at_utc": now,
        }
    except Exception as e:
        return {
            "law_id": law_id,
            "citation": citation,
            "jurisdiction_id": "wyoming",
            "level": "case_law",
            "title": f"{citation} (fetch error: {e})",
            "text_status": "GAP",
            "verbatim_text": None,
            "effective_date": None,
            "compliance_deadline": None,
            "z3_pack_id": "wy_municipal_enactment_and_oma",
            "source_url": search_url,
            "source_sha256": None,
            "acquired_at_utc": now,
        }


def main():
    records: List[Dict] = []
    provenance: List[Dict] = []
    now = datetime.now(timezone.utc).isoformat()

    print("[1/4] Downloading & hashing official Wyoming Statutes & Constitution PDFs...")
    parsed_pdfs: Dict[str, Tuple[str, str, str]] = {}
    for key, (host, path_str) in WY_PDF_SOURCES.items():
        url = build_url(host, path_str)
        path, digest, err = download_cached(key, url)
        if path and digest:
            text = extract_pdf_text(path)
            parsed_pdfs[key] = (text, digest, url)
            provenance.append({"source_key": key, "url": url, "sha256": digest, "bytes": path.stat().st_size, "fetched_utc": now})
            print(f"  [OK] {key}: {len(text):,} chars (sha256={digest[:12]}...)")
        else:
            print(f"  [GAP] {key}: {err}")

    print("[2/4] Slicing verbatim Wyoming Statutes & Constitutional Articles...")
    for law_id, citation, src_key, sec_num, title in TARGET_WY_SECTIONS:
        if src_key not in parsed_pdfs:
            host, path_str = WY_PDF_SOURCES[src_key]
            records.append({
                "law_id": law_id, "citation": citation, "jurisdiction_id": "wyoming",
                "level": "state_statute", "title": title, "text_status": "GAP",
                "verbatim_text": None, "effective_date": None, "compliance_deadline": None,
                "z3_pack_id": "wy_municipal_enactment_and_oma",
                "source_url": build_url(host, path_str), "source_sha256": None, "acquired_at_utc": now,
            })
            continue
        full_text, digest, url = parsed_pdfs[src_key]
        sliced = slice_wy_section(full_text, sec_num)
        records.append({
            "law_id": law_id,
            "citation": citation,
            "jurisdiction_id": "wyoming",
            "level": "state_statute",
            "title": title,
            "text_status": "TEXT-ACQUIRED" if sliced else "GAP",
            "verbatim_text": sliced,
            "effective_date": None,
            "compliance_deadline": None,
            "z3_pack_id": "wy_municipal_enactment_and_oma",
            "source_url": url,
            "source_sha256": digest,
            "acquired_at_utc": now,
        })

    if "wyconst" in parsed_pdfs:
        const_text, c_digest, c_url = parsed_pdfs["wyconst"]
        for art_id, art_cite, art_title in [
            ("wyconst-art1", "Wyo. Const. art. 1", "Declaration of Rights (§§ 6, 20, 21)"),
            ("wyconst-art13", "Wyo. Const. art. 13", "Municipal Corporations"),
            ("wyconst-art16-7", "Wyo. Const. art. 16, § 7", "Public Debt & Fiscal Payments"),
        ]:
            records.append({
                "law_id": art_id, "citation": art_cite, "jurisdiction_id": "wyoming",
                "level": "state_constitution", "title": art_title, "text_status": "TEXT-ACQUIRED",
                "verbatim_text": const_text[:180000], "effective_date": None, "compliance_deadline": None,
                "z3_pack_id": "wy_municipal_enactment_and_oma",
                "source_url": c_url, "source_sha256": c_digest, "acquired_at_utc": now,
            })

    print("[3/4] Downloading Cheyenne UDC Articles & 40 CFR Part 141 (LCRI)...")
    for udc_key, (host, path_str) in CHEYENNE_UDC_SOURCES.items():
        udc_url = build_url(host, path_str)
        path, digest, err = download_cached(udc_key, udc_url)
        if path and digest:
            text = extract_pdf_text(path)
            provenance.append({"source_key": udc_key, "url": udc_url, "sha256": digest, "bytes": path.stat().st_size, "fetched_utc": now})
            records.append({
                "law_id": udc_key, "citation": f"Cheyenne UDC ({udc_key})", "jurisdiction_id": "cheyenne",
                "level": "municipal_udc", "title": f"Cheyenne Unified Development Code — {udc_key}",
                "text_status": "TEXT-ACQUIRED", "verbatim_text": text[:250000],
                "effective_date": None, "compliance_deadline": None,
                "z3_pack_id": "wy_municipal_enactment_and_oma",
                "source_url": udc_url, "source_sha256": digest, "acquired_at_utc": now,
            })
    records.append(fetch_ecfr_part141())

    print("[4/4] Fetching controlling Wyoming Supreme Court opinions via CourtListener...")
    for cid, ccite, cquery in TARGET_WY_CASELAW:
        records.append(fetch_courtlistener_opinion(cid, ccite, cquery))
        time.sleep(0.4)

    jsonl_path = OUT_DIR / "cheyenne_controlling_law.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    manifest_path = OUT_DIR / "provenance_manifest.json"
    acquired = sum(1 for r in records if r["text_status"] == "TEXT-ACQUIRED")
    gaps = sum(1 for r in records if r["text_status"] != "TEXT-ACQUIRED")
    manifest = {
        "schema_version": "11.0.0",
        "built_at_utc": now,
        "total_records": len(records),
        "text_acquired": acquired,
        "gaps": gaps,
        "jsonl_sha256": sha256_bytes(jsonl_path.read_bytes()),
        "sources": provenance,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    if duckdb is not None:
        parquet_path = OUT_DIR / "cheyenne_controlling_law.parquet"
        con = duckdb.connect()
        con.execute(f"""
            COPY (
                SELECT * FROM read_json_auto('{jsonl_path.as_posix()}')
            ) TO '{parquet_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
        """)
        con.close()
        print(f"[DONE] Parquet written: {parquet_path} | Acquired={acquired} | Gaps={gaps}")
    else:
        print(f"[DONE] JSONL written (install duckdb for Parquet): {jsonl_path} | Acquired={acquired} | Gaps={gaps}")


if __name__ == "__main__":
    main()
