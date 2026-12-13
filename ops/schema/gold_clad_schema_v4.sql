-- ============================================================================
-- RWC IRONCLAD GOLD-CLAD RELATIONAL & PROVENANCE SCHEMA (v4.0.0)
-- Connects: Meetings <-> Documents <-> Ordinances <-> Votes <-> Speakers
--           <-> Legal Layers (CMC, UDC, W.S., Federal)
--           <-> Adversarial Red-Team & Veracity Contradiction Layers
--           <-> GPU NVENC Proof Clips & SHA-256 Chain-of-Custody Ledger
-- ============================================================================

PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

-- 1. MEETINGS (1,583 Cheyenne meetings 2008-2026; 190 in 2026; 816 with video)
CREATE TABLE IF NOT EXISTS meetings (
  meeting_id TEXT PRIMARY KEY,
  city_id TEXT NOT NULL DEFAULT 'cheyenne',
  era TEXT NOT NULL DEFAULT '2026', -- '2026' | 'historical'
  date TEXT NOT NULL,
  body TEXT NOT NULL,
  title TEXT NOT NULL,
  agenda_url TEXT DEFAULT '',
  minutes_url TEXT DEFAULT '',
  video_url TEXT DEFAULT '',
  runtime_min INTEGER DEFAULT 0,
  transcript_status TEXT DEFAULT 'pending', -- pending | gpu_whisperx_done
  transcript_sha256 TEXT DEFAULT ''
);

-- 2. DOCUMENTS (6,370 Cheyenne agendas, minutes, packets, transcripts, UDC/ZI PDFs)
CREATE TABLE IF NOT EXISTS documents (
  doc_id TEXT PRIMARY KEY,
  city_id TEXT NOT NULL DEFAULT 'cheyenne',
  era TEXT NOT NULL DEFAULT '2026',
  meeting_id TEXT DEFAULT '',
  date TEXT DEFAULT '',
  doc_type TEXT DEFAULT 'packet',
  title TEXT NOT NULL,
  source_url TEXT DEFAULT '',
  extracted_text TEXT DEFAULT '',
  ocr_engine TEXT DEFAULT '',
  ocr_status TEXT DEFAULT 'pending', -- pending | done | failed
  sha256 TEXT DEFAULT ''
);

-- 3. SPEAKERS (Canonical speaker registry resolving 2,417 unverified clips)
CREATE TABLE IF NOT EXISTS speakers (
  speaker_id TEXT PRIMARY KEY,
  city_id TEXT NOT NULL DEFAULT 'cheyenne',
  canonical_name TEXT NOT NULL,
  role_title TEXT DEFAULT '',
  speaking_as TEXT DEFAULT '',
  verification_status TEXT DEFAULT 'UNVERIFIED', -- VERIFIED_SELF_ID | VERIFIED_CHAIR_NAMED | VERIFIED_ROSTER | UNVERIFIED
  aliases_json TEXT DEFAULT '[]',
  clip_count INTEGER DEFAULT 0,
  meeting_count INTEGER DEFAULT 0
);

-- 4. SPEAKER CLIPS (GPU WhisperX diarized & timestamped turns)
CREATE TABLE IF NOT EXISTS speaker_clips (
  clip_id TEXT PRIMARY KEY,
  city_id TEXT NOT NULL DEFAULT 'cheyenne',
  era TEXT NOT NULL DEFAULT '2026',
  meeting_id TEXT NOT NULL,
  speaker_id TEXT DEFAULT '',
  speaker_name TEXT DEFAULT 'Unverified Speaker',
  attribution_evidence TEXT DEFAULT 'whisperx_diarized',
  start_sec REAL DEFAULT 0,
  end_sec REAL DEFAULT 0,
  pattern_key TEXT DEFAULT '',
  transcript TEXT DEFAULT '',
  watch_url TEXT DEFAULT '',
  sha256 TEXT DEFAULT '',
  FOREIGN KEY (meeting_id) REFERENCES meetings(meeting_id)
);

-- 5. ORDINANCES (275 Cheyenne ordinances & code amendments)
CREATE TABLE IF NOT EXISTS ordinances (
  ord_id TEXT PRIMARY KEY,
  city_id TEXT NOT NULL DEFAULT 'cheyenne',
  era TEXT NOT NULL DEFAULT '2026',
  number TEXT DEFAULT '',
  kind TEXT DEFAULT 'Code amendment',
  title TEXT NOT NULL,
  first_date TEXT DEFAULT '',
  last_date TEXT DEFAULT '',
  reading_count INTEGER DEFAULT 0,
  outcome TEXT DEFAULT ''
);

-- 6. ORDINANCE READINGS (Procedural clock verification for W.S. 15-1-115 / CMC § 2.04.160)
CREATE TABLE IF NOT EXISTS ordinance_readings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ord_id TEXT NOT NULL,
  city_id TEXT NOT NULL DEFAULT 'cheyenne',
  meeting_id TEXT NOT NULL,
  date TEXT NOT NULL,
  stage TEXT NOT NULL, -- 1st | 2nd | 3rd | committee | held_over
  outcome TEXT DEFAULT '',
  FOREIGN KEY (ord_id) REFERENCES ordinances(ord_id),
  FOREIGN KEY (meeting_id) REFERENCES meetings(meeting_id)
);

-- 7. ROLL-CALL VOTES
CREATE TABLE IF NOT EXISTS votes (
  vote_id TEXT PRIMARY KEY,
  city_id TEXT NOT NULL DEFAULT 'cheyenne',
  meeting_id TEXT NOT NULL,
  ord_id TEXT DEFAULT '',
  agenda_item TEXT DEFAULT '',
  member_name TEXT NOT NULL,
  vote_value TEXT NOT NULL,
  FOREIGN KEY (meeting_id) REFERENCES meetings(meeting_id)
);

-- 8. PARLIAMENTARY EVENTS (Points of order, time limits, motions, suspensions)
CREATE TABLE IF NOT EXISTS parliamentary_events (
  event_id TEXT PRIMARY KEY,
  city_id TEXT NOT NULL DEFAULT 'cheyenne',
  meeting_id TEXT DEFAULT '',
  date TEXT DEFAULT '',
  event_type TEXT NOT NULL,
  start_sec INTEGER DEFAULT 0,
  mentions INTEGER DEFAULT 1,
  watch_url TEXT DEFAULT ''
);

-- 9. LEGAL LAYER (CMC, UDC, Zoning Interpretations, Wyoming Statutes, Wyo. Const., Federal CFR)
CREATE TABLE IF NOT EXISTS laws (
  law_id TEXT PRIMARY KEY,
  jurisdiction_id TEXT NOT NULL,
  level TEXT DEFAULT 'state_statute',
  citation TEXT NOT NULL,
  title TEXT NOT NULL,
  text_status TEXT DEFAULT 'NEEDS-TEXT',
  source_url TEXT DEFAULT '',
  verbatim_text TEXT DEFAULT '',
  sha256 TEXT DEFAULT ''
);

-- 10. RELATIONAL JUNCTIONS (Gold-Clad Cross-Layer Graph)
CREATE TABLE IF NOT EXISTS meeting_documents (
  meeting_id TEXT NOT NULL,
  doc_id TEXT NOT NULL,
  agenda_item_num TEXT DEFAULT '',
  doc_role TEXT DEFAULT 'packet',
  PRIMARY KEY (meeting_id, doc_id),
  FOREIGN KEY (meeting_id) REFERENCES meetings(meeting_id),
  FOREIGN KEY (doc_id) REFERENCES documents(doc_id)
);

CREATE TABLE IF NOT EXISTS ordinance_documents (
  ord_id TEXT NOT NULL,
  doc_id TEXT NOT NULL,
  relation_type TEXT DEFAULT 'packet_ref',
  PRIMARY KEY (ord_id, doc_id),
  FOREIGN KEY (ord_id) REFERENCES ordinances(ord_id),
  FOREIGN KEY (doc_id) REFERENCES documents(doc_id)
);

CREATE TABLE IF NOT EXISTS ordinance_speakers (
  ord_id TEXT NOT NULL,
  clip_id TEXT NOT NULL,
  speaker_id TEXT DEFAULT '',
  position TEXT DEFAULT 'Discussion',
  PRIMARY KEY (ord_id, clip_id),
  FOREIGN KEY (ord_id) REFERENCES ordinances(ord_id),
  FOREIGN KEY (clip_id) REFERENCES speaker_clips(clip_id)
);

CREATE TABLE IF NOT EXISTS legal_links (
  link_id TEXT PRIMARY KEY,
  law_id TEXT NOT NULL,
  target_type TEXT NOT NULL, -- ordinance | meeting | document | speaker_clip | vote
  target_id TEXT NOT NULL,
  relation TEXT DEFAULT 'governs', -- governs | violated_by | amended_by | cited_in | preempts
  compliance_status TEXT DEFAULT 'UNVERIFIED',
  notes TEXT DEFAULT '',
  FOREIGN KEY (law_id) REFERENCES laws(law_id)
);

-- 11. ADVERSARIAL RED-TEAM & VERACITY CONTRADICTION LAYER
CREATE TABLE IF NOT EXISTS redteam_findings (
  finding_id TEXT PRIMARY KEY,
  city_id TEXT NOT NULL DEFAULT 'cheyenne',
  era TEXT NOT NULL DEFAULT '2026',
  meeting_id TEXT DEFAULT '',
  ord_id TEXT DEFAULT '',
  doc_id TEXT DEFAULT '',
  clip_id TEXT DEFAULT '',
  law_id TEXT DEFAULT '',
  finding_type TEXT NOT NULL, -- statutory_nullity | veracity_contradiction | procedural_defect | oma_violation | missing_record
  severity TEXT DEFAULT 'HIGH', -- CRITICAL | HIGH | MEDIUM
  headline TEXT NOT NULL,
  claim_a TEXT DEFAULT '',
  claim_b TEXT DEFAULT '',
  statute_citation TEXT DEFAULT '',
  evidence_sha256 TEXT DEFAULT '',
  watch_url TEXT DEFAULT '',
  status TEXT DEFAULT 'verified'
);

-- 12. GPU NVENC MEDIA CLIPS & CIVIC PROOF REELS
CREATE TABLE IF NOT EXISTS media_clips (
  media_id TEXT PRIMARY KEY,
  city_id TEXT NOT NULL DEFAULT 'cheyenne',
  era TEXT NOT NULL DEFAULT '2026',
  meeting_id TEXT NOT NULL,
  clip_id TEXT DEFAULT '',
  ord_id TEXT DEFAULT '',
  law_id TEXT DEFAULT '',
  finding_id TEXT DEFAULT '',
  start_sec REAL DEFAULT 0,
  end_sec REAL DEFAULT 0,
  recipe TEXT DEFAULT 'PLAY_FREEZE_PROVE_ZOOM',
  output_path TEXT DEFAULT '',
  output_sha256 TEXT DEFAULT '',
  status TEXT DEFAULT 'rendered',
  FOREIGN KEY (meeting_id) REFERENCES meetings(meeting_id)
);

-- 13. CRYPTOGRAPHIC PROVENANCE LEDGER (SHA-256 Chain of Custody)
CREATE TABLE IF NOT EXISTS provenance_ledger (
  artifact_id TEXT PRIMARY KEY,
  artifact_type TEXT NOT NULL,
  city_id TEXT NOT NULL DEFAULT 'cheyenne',
  era TEXT NOT NULL DEFAULT '2026',
  source_url TEXT DEFAULT '',
  sha256 TEXT NOT NULL,
  byte_size INTEGER DEFAULT 0,
  produced_by_node TEXT DEFAULT '',
  produced_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- 14. FULL-TEXT SEARCH (FTS5) + CROSS-LAYER GOLD GRAPH VIEWS
CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(doc_id, city_id, era, title, extracted_text);
CREATE VIRTUAL TABLE IF NOT EXISTS speaker_clips_fts USING fts5(clip_id, city_id, era, speaker_name, transcript);

CREATE VIEW IF NOT EXISTS v_cheyenne_gold_graph AS
SELECT
  m.era,
  m.date,
  m.body,
  m.meeting_id,
  m.title AS meeting_title,
  m.transcript_status,
  COUNT(DISTINCT md.doc_id) AS linked_docs,
  COUNT(DISTINCT sc.clip_id) AS linked_speaker_clips,
  COUNT(DISTINCT ordr.ord_id) AS linked_ordinances,
  COUNT(DISTINCT rf.finding_id) AS redteam_findings,
  COUNT(DISTINCT mc.media_id) AS nvenc_proof_reels
FROM meetings m
LEFT JOIN meeting_documents md ON m.meeting_id = md.meeting_id
LEFT JOIN speaker_clips sc ON m.meeting_id = sc.meeting_id
LEFT JOIN ordinance_readings ordr ON m.meeting_id = ordr.meeting_id
LEFT JOIN redteam_findings rf ON m.meeting_id = rf.meeting_id
LEFT JOIN media_clips mc ON m.meeting_id = mc.meeting_id
WHERE m.city_id = 'cheyenne'
GROUP BY m.meeting_id
ORDER BY CASE WHEN m.era = '2026' THEN 0 ELSE 1 END, m.date DESC;
