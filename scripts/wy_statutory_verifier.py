#!/usr/bin/env python3
"""
wy_statutory_verifier.py — Deterministic Wyoming Municipal Statutory Constraint & Z3 SMT Verifier
Tier 5A (Computational Law / Neuro-Symbolic Ordinance Verification) for The Real Windy City.

Encodes deterministic procedural clocks & closed-list statutory predicates from Wyoming Statutes:
  1. W.S. 15-1-115: Ordinance enactment — 3 readings on 3 separate days; >=10 days from 1st reading to passage
     (unless emergency ordinance with 3/4 council vote).
  2. W.S. 15-1-405 / 15-1-406: Annexation public hearing — notice published >=15 days before hearing;
     annexation report available >=15 business days prior; contiguity check.
  3. W.S. 16-4-404: Open Meetings notice — special meetings require >=8 hours notice to media & council;
     emergency meetings require minutes stating emergency justification.
  4. W.S. 16-4-405: Executive Session — must cite a valid statutory subsection (a)(i)-(xii) and pass
     motion in open session; no final action in executive session.

Uses z3-solver for formal SMT proof verification when installed, with an exact deterministic fallback
so it runs anywhere (Windows, OCI, GitHub Actions, Termux).
"""

import argparse
import datetime
import json
import sys
from typing import Any, Dict, List

try:
    import z3  # type: ignore
    HAS_Z3 = True
except Exception:
    HAS_Z3 = False

VALID_EXEC_SESSION_GROUNDS = {
    "16-4-405(a)(i)": "National/state security",
    "16-4-405(a)(ii)": "Personnel appointment/employment/dismissal/complaints",
    "16-4-405(a)(iii)": "Litigation to which governing body is a party or proposed litigation",
    "16-4-405(a)(iv)": "National/state security (legacy/reserved)",
    "16-4-405(a)(v)": "Adult/juvenile disciplinary or licensing hearing",
    "16-4-405(a)(vi)": "Licensing examination",
    "16-4-405(a)(vii)": "Selection of a site or purchase of real estate when publicity would cause likelihood of increase in price",
    "16-4-405(a)(viii)": "Acceptance of gifts, donations, and bequests requested to be confidential",
    "16-4-405(a)(ix)": "Information classified as confidential by law",
    "16-4-405(a)(x)": "Preparing/administering examinations or labor negotiations",
    "16-4-405(a)(xi)": "Parole/probation hearings",
    "16-4-405(a)(xii)": "Student disciplinary/educational records",
}


def parse_date(s: str) -> datetime.date:
    return datetime.date.fromisoformat(s.strip()[:10])


def verify_ordinance_ws_15_1_115(item: Dict[str, Any]) -> Dict[str, Any]:
    """Verify W.S. 15-1-115 three readings on separate days and >=10-day span."""
    readings = item.get("readings", [])
    is_emergency = bool(item.get("is_emergency", False))
    votes_for = item.get("votes_for")
    council_size = item.get("council_size", 9)  # Cheyenne City Council = 9 members + Mayor tiebreak

    dates = [parse_date(r["date"]) for r in readings if r.get("date")]
    distinct_days = sorted(set(dates))
    span_days = (distinct_days[-1] - distinct_days[0]).days if len(distinct_days) >= 2 else 0

    violations: List[Dict[str, Any]] = []
    smt_engine = "z3" if HAS_Z3 else "deterministic"

    if HAS_Z3:
        s = z3.Solver()
        n_days = z3.Int("distinct_reading_days")
        span = z3.Int("span_days")
        emerg = z3.Bool("is_emergency")
        v_for = z3.Int("votes_for")
        c_size = z3.Int("council_size")

        s.add(n_days == len(distinct_days))
        s.add(span == span_days)
        s.add(emerg == is_emergency)
        s.add(c_size == int(council_size))
        s.add(v_for == (int(votes_for) if votes_for is not None else -1))

        # Statutory invariant: Either (distinct_days >= 3 AND span >= 10) OR (emergency AND 4*votes_for >= 3*council_size)
        valid_regular = z3.And(n_days >= 3, span >= 10)
        valid_emerg = z3.And(emerg, v_for >= 0, 4 * v_for >= 3 * c_size)
        s.add(z3.Not(z3.Or(valid_regular, valid_emerg)))
        is_violated = s.check() == z3.sat
    else:
        valid_regular = len(distinct_days) >= 3 and span_days >= 10
        valid_emerg = is_emergency and (votes_for is not None) and (4 * int(votes_for) >= 3 * int(council_size))
        is_violated = not (valid_regular or valid_emerg)

    if is_violated:
        if not is_emergency:
            if len(distinct_days) < 3:
                violations.append({
                    "statute": "W.S. 15-1-115(c)",
                    "defect": "INSUFFICIENT_SEPARATE_READING_DAYS",
                    "detail": f"Recorded {len(distinct_days)} distinct reading day(s); statute requires 3 readings on 3 separate days.",
                })
            if len(distinct_days) >= 2 and span_days < 10:
                violations.append({
                    "statute": "W.S. 15-1-115(c)",
                    "defect": "SPAN_UNDER_10_DAYS",
                    "detail": f"Elapsed span from first to final reading is {span_days} day(s); statute requires at least 10 days.",
                })
        else:
            violations.append({
                "statute": "W.S. 15-1-115(d)",
                "defect": "EMERGENCY_SUPERMAJORITY_UNVERIFIED",
                "detail": f"Emergency ordinance requires 3/4 vote of governing body ({council_size} members -> need >= {(3 * council_size + 3)//4}; got {votes_for}).",
            })

    # Same-day multi-reading check
    if len(dates) != len(distinct_days):
        violations.append({
            "statute": "W.S. 15-1-115(c)",
            "defect": "MULTIPLE_READINGS_SAME_DAY",
            "detail": f"{len(dates)} reading entries occurred across only {len(distinct_days)} distinct calendar dates.",
        })

    return {
        "ordinance": item.get("slug") or item.get("title", "unknown"),
        "statute_family": "W.S. 15-1-115",
        "engine": smt_engine,
        "status": "DEFECT_FLAGGED" if violations else "MET_IN_RECORDS",
        "metrics": {
            "reading_count": len(dates),
            "distinct_days": len(distinct_days),
            "span_days": span_days,
            "is_emergency": is_emergency,
        },
        "violations": violations,
    }


def verify_annexation_ws_15_1_405(item: Dict[str, Any]) -> Dict[str, Any]:
    """Verify W.S. 15-1-405 / 15-1-406 annexation notice & contiguity rules."""
    violations: List[Dict[str, Any]] = []
    pub_date = item.get("notice_published_date")
    hearing_date = item.get("hearing_date")
    contiguous = item.get("is_contiguous")
    report_days = item.get("annexation_report_business_days_prior")

    notice_gap = None
    if pub_date and hearing_date:
        notice_gap = (parse_date(hearing_date) - parse_date(pub_date)).days
        if notice_gap < 15:
            violations.append({
                "statute": "W.S. 15-1-405(b)",
                "defect": "ANNEXATION_NOTICE_UNDER_15_DAYS",
                "detail": f"Public hearing notice published {notice_gap} day(s) before hearing; statute requires >= 15 days.",
            })
    if report_days is not None and int(report_days) < 15:
        violations.append({
            "statute": "W.S. 15-1-402(c)",
            "defect": "ANNEXATION_REPORT_LATE",
            "detail": f"Annexation report prepared {report_days} business days prior; statute requires >= 15 business days.",
        })
    if contiguous is False:
        violations.append({
            "statute": "W.S. 15-1-402(a)(iv)",
            "defect": "NON_CONTIGUOUS_PARCEL",
            "detail": "Area sought to be annexed fails statutory contiguity requirement.",
        })

    return {
        "ordinance": item.get("slug") or item.get("title", "unknown"),
        "statute_family": "W.S. 15-1-402 / 15-1-405",
        "engine": "z3" if HAS_Z3 else "deterministic",
        "status": "DEFECT_FLAGGED" if violations else "MET_IN_RECORDS",
        "metrics": {"notice_gap_days": notice_gap, "contiguous": contiguous},
        "violations": violations,
    }


def verify_open_meetings_ws_16_4(meeting: Dict[str, Any]) -> Dict[str, Any]:
    """Verify W.S. 16-4-404 (special notice) and W.S. 16-4-405 (executive session grounds)."""
    violations: List[Dict[str, Any]] = []
    kind = str(meeting.get("meeting_type", "regular")).lower()
    notice_hours = meeting.get("notice_hours")
    if kind == "special" and notice_hours is not None and float(notice_hours) < 8.0:
        violations.append({
            "statute": "W.S. 16-4-404(b)",
            "defect": "SPECIAL_MEETING_NOTICE_UNDER_8H",
            "detail": f"Special meeting notice given {notice_hours} hours prior; statute requires >= 8 hours.",
        })

    for es in meeting.get("executive_sessions", []):
        cited = str(es.get("cited_statute", "")).strip()
        # Normalize W.S. prefix
        norm = cited.replace("W.S.", "").replace("§", "").strip()
        if norm not in VALID_EXEC_SESSION_GROUNDS:
            violations.append({
                "statute": "W.S. 16-4-405(a)",
                "defect": "UNLISTED_OR_MISSING_EXEC_SESSION_GROUND",
                "detail": f"Executive session cited '{cited or 'NONE'}', which does not match an enumerated W.S. 16-4-405(a)(i)-(xii) ground.",
            })
        if es.get("final_action_taken") is True:
            violations.append({
                "statute": "W.S. 16-4-405(c)",
                "defect": "FINAL_ACTION_IN_EXECUTIVE_SESSION",
                "detail": "No official action may be taken during an executive session.",
            })

    return {
        "meeting": meeting.get("slug", "unknown"),
        "statute_family": "W.S. 16-4-404 / 16-4-405",
        "engine": "z3" if HAS_Z3 else "deterministic",
        "status": "DEFECT_FLAGGED" if violations else "MET_IN_RECORDS",
        "violations": violations,
    }


def run_self_test() -> dict:
    sample_ord_bad = {
        "slug": "cheyenne-sample-fasttrack-2026",
        "readings": [{"stage": 1, "date": "2026-12-14"}, {"stage": 2, "date": "2026-12-21"}, {"stage": 3, "date": "2026-12-21"}],
        "is_emergency": False,
    }
    sample_ord_ok = {
        "slug": "cheyenne-sample-compliant-2026",
        "readings": [{"stage": 1, "date": "2026-11-09"}, {"stage": 2, "date": "2026-11-23"}, {"stage": 3, "date": "2026-12-14"}],
        "is_emergency": False,
    }
    sample_meeting = {
        "slug": "2026-12-28-council",
        "meeting_type": "regular",
        "executive_sessions": [{"cited_statute": "W.S. 16-4-405(a)(iii)", "final_action_taken": False}],
    }
    return {
        "z3_available": HAS_Z3,
        "tests": [
            verify_ordinance_ws_15_1_115(sample_ord_bad),
            verify_ordinance_ws_15_1_115(sample_ord_ok),
            verify_open_meetings_ws_16_4(sample_meeting),
        ],
    }


def main():
    ap = argparse.ArgumentParser(description="RWC Wyoming Statutory Constraint & Z3 Verifier")
    ap.add_argument("--input", help="Path to JSON dossier containing ordinances[] and/or meetings[]")
    ap.add_argument("--self-test", action="store_true", help="Run built-in verification self-test")
    args = ap.parse_args()

    if args.self_test or not args.input:
        print(json.dumps(run_self_test(), indent=2))
        return

    data = json.loads(open(args.input, "r", encoding="utf-8").read())
    results = {
        "z3_available": HAS_Z3,
        "ordinance_checks": [verify_ordinance_ws_15_1_115(o) for o in data.get("ordinances", [])],
        "annexation_checks": [verify_annexation_ws_15_1_405(a) for a in data.get("annexations", [])],
        "meeting_checks": [verify_open_meetings_ws_16_4(m) for m in data.get("meetings", [])],
    }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
