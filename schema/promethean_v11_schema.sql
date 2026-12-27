-- ============================================================================
-- THE REAL WINDY CITY — LAYER 0 OPEN-CORE CIVIC ARCHIVE SCHEMA (v11.0-PUBLIC)
-- Copyright (c) 2026 Charles Walter Diaz Miller / The Real Windy City.
-- License: GNU AGPL-3.0 (Copyleft — commercial closed-source use prohibited
--          without a separate written commercial license).
-- Note: Proprietary analytics, autonomous evolution, and commercial modules
--       are maintained exclusively in private repositories.
-- ============================================================================

-- 1. ARTIFACTS: Public government records (PDF, video, web DOM, GIS)
CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id          VARCHAR PRIMARY KEY,
    jurisdiction_id      VARCHAR NOT NULL,
    artifact_type        VARCHAR NOT NULL,
    title                VARCHAR,
    source_url           VARCHAR NOT NULL,
    published_at_utc     TIMESTAMP,
    ingested_at_utc      TIMESTAMP NOT NULL,
    primary_sha256       VARCHAR(64) NOT NULL,
    byte_size            BIGINT,
    wcag22_aa_score      DOUBLE,
    pdf_ua2_tagged       BOOLEAN,
    has_searchable_text  BOOLEAN,
    has_captions_vtt     BOOLEAN,
    wcag_html_path       VARCHAR,
    vtt_path             VARCHAR,
    source_authority     VARCHAR NOT NULL DEFAULT 'PUBLIC_GOV_RECORD',
    pii_gate_status      VARCHAR NOT NULL DEFAULT 'PENDING',
    epistemic_badge      VARCHAR NOT NULL DEFAULT 'VERIFIED'
);

-- 2. ARTIFACT SPANS: Aligned transcripts + OCR pages/bounding boxes
CREATE TABLE IF NOT EXISTS artifact_spans (
    span_id              VARCHAR PRIMARY KEY,
    artifact_id          VARCHAR NOT NULL,
    span_type            VARCHAR NOT NULL,
    page_num             INTEGER,
    start_ms             BIGINT,
    end_ms               BIGINT,
    speaker_id           VARCHAR,
    speaker_verified     VARCHAR DEFAULT 'UNVERIFIED',
    text_clean           VARCHAR NOT NULL,
    bbox_json            VARCHAR,
    confidence           DOUBLE,
    needs_review         BOOLEAN DEFAULT FALSE
);

-- 3. LAW AND RULES: Public statutes, municipal codes, regulations & case law
CREATE TABLE IF NOT EXISTS law_and_rules (
    law_id               VARCHAR PRIMARY KEY,
    citation             VARCHAR NOT NULL,
    jurisdiction_id      VARCHAR NOT NULL,
    level                VARCHAR NOT NULL,
    title                VARCHAR NOT NULL,
    text_status          VARCHAR NOT NULL,
    verbatim_text        VARCHAR,
    effective_date       DATE,
    compliance_deadline  DATE,
    source_url           VARCHAR,
    source_sha256        VARCHAR(64),
    acquired_at_utc      TIMESTAMP
);

-- 4. PUBLIC AUDIT RECEIPTS: Reproducible statutory & accessibility verification records
CREATE TABLE IF NOT EXISTS audit_findings (
    finding_id           VARCHAR PRIMARY KEY,
    rule_pack_id         VARCHAR NOT NULL,
    finding_type         VARCHAR NOT NULL,
    jurisdiction_id      VARCHAR NOT NULL,
    severity             VARCHAR NOT NULL,
    solver_id            VARCHAR NOT NULL,
    confidence_score     DOUBLE NOT NULL,
    evidence_pointers_json VARCHAR NOT NULL,
    plain_language_rationale VARCHAR NOT NULL,
    human_review_status  VARCHAR NOT NULL DEFAULT 'UNREVIEWED',
    epistemic_badge      VARCHAR NOT NULL DEFAULT 'CANDIDATE',
    created_at_utc       TIMESTAMP NOT NULL
);

-- 5. PROVENANCE LOG: C2SP tlog-tiles Merkle proofs & C2PA manifest hashes
CREATE TABLE IF NOT EXISTS provenance_log (
    proof_id             VARCHAR PRIMARY KEY,
    target_type          VARCHAR NOT NULL,
    target_id            VARCHAR NOT NULL,
    primary_sha256       VARCHAR(64) NOT NULL,
    tlog_tree_size       BIGINT,
    tlog_leaf_index      BIGINT,
    tlog_root_hash       VARCHAR(64),
    c2pa_manifest_sha256 VARCHAR(64),
    anchored_at_utc      TIMESTAMP NOT NULL
);
