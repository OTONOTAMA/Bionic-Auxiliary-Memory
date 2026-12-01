-- R3 design schema revision 3. Not installed. Python 3.11+, SQLite 3.35+.
PRAGMA foreign_keys = ON;
PRAGMA user_version = 3;

CREATE TABLE store_meta (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  schema_version INTEGER NOT NULL CHECK (schema_version = 3),
  store_id TEXT NOT NULL,
  incarnation_id TEXT NOT NULL,
  host_kind TEXT NOT NULL CHECK (host_kind IN ('codex','bionic')),
  project_id TEXT NOT NULL,
  generation INTEGER NOT NULL CHECK (generation >= 0),
  legacy_review_pending INTEGER NOT NULL CHECK (legacy_review_pending IN (0,1)),
  created_at TEXT NOT NULL
);

CREATE TABLE entries (
  id TEXT PRIMARY KEY,
  current_revision INTEGER NOT NULL CHECK (current_revision >= 1),
  created_at TEXT NOT NULL,
  FOREIGN KEY (id,current_revision) REFERENCES versions(entry_id,revision)
    DEFERRABLE INITIALLY DEFERRED
);

CREATE TABLE versions (
  entry_id TEXT NOT NULL REFERENCES entries(id) DEFERRABLE INITIALLY DEFERRED,
  revision INTEGER NOT NULL CHECK (revision >= 1),
  title TEXT NOT NULL COLLATE BINARY,
  kind TEXT NOT NULL CHECK (kind IN ('profile','preference','fact','decision','policy','reference')),
  state TEXT NOT NULL CHECK (state IN ('active','archived')),
  provenance TEXT NOT NULL CHECK (provenance IN ('user_stated','machine_verified','unverified')),
  required INTEGER NOT NULL CHECK (required IN (0,1)),
  priority INTEGER NOT NULL CHECK (priority BETWEEN 0 AND 100),
  summary TEXT NOT NULL,
  body TEXT NOT NULL,
  observed_at TEXT,
  updated_at TEXT NOT NULL,
  aliases_json TEXT NOT NULL,
  tags_json TEXT NOT NULL,
  sources_json TEXT NOT NULL,
  content_sha256 TEXT NOT NULL CHECK (length(content_sha256) = 64),
  PRIMARY KEY (entry_id,revision),
  CHECK (length(CAST(title AS BLOB)) BETWEEN 1 AND 256),
  CHECK (length(CAST(summary AS BLOB)) <= 512),
  CHECK (length(CAST(body AS BLOB)) <= 1048576),
  CHECK (required = 0 OR (kind='policy' AND state='active'))
);

-- Derived terms. Authoritative aliases/tags remain in immutable versions.
CREATE TABLE terms (
  entry_id TEXT NOT NULL,
  revision INTEGER NOT NULL,
  term_type TEXT NOT NULL CHECK (term_type IN ('alias','tag')),
  value TEXT NOT NULL COLLATE BINARY,
  PRIMARY KEY (entry_id,revision,term_type,value),
  FOREIGN KEY (entry_id,revision) REFERENCES versions(entry_id,revision)
);
CREATE INDEX terms_value_idx ON terms(term_type,value,entry_id,revision);
CREATE INDEX versions_filter_idx ON versions(kind,state,updated_at,entry_id,revision);
CREATE INDEX versions_required_idx ON versions(required,priority,entry_id,revision);

CREATE TABLE receipts (
  request_id TEXT PRIMARY KEY,
  operation TEXT NOT NULL CHECK (operation='save'),
  input_sha256 TEXT NOT NULL CHECK (length(input_sha256) = 64),
  result_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE legacy_sources (
  source_id TEXT PRIMARY KEY,
  source_kind TEXT NOT NULL CHECK (source_kind IN ('codex_v02','bam_v07')),
  relative_path TEXT NOT NULL,
  raw_bytes BLOB NOT NULL,
  raw_sha256 TEXT NOT NULL CHECK (length(raw_sha256)=64),
  declaration_state TEXT NOT NULL CHECK (declaration_state IN ('missing','valid','invalid')),
  declared_value_json TEXT,
  declared_sha256 TEXT,
  source_mtime TEXT,
  integrity_state TEXT NOT NULL CHECK (integrity_state IN ('match','mismatch','untracked')),
  imported_at TEXT NOT NULL,
  CHECK (
    (declaration_state='missing' AND declared_value_json IS NULL
      AND declared_sha256 IS NULL AND integrity_state='untracked')
    OR (declaration_state='valid' AND declared_value_json IS NOT NULL
      AND declared_sha256 IS NOT NULL AND length(declared_sha256)=64
      AND integrity_state IN ('match','mismatch'))
    OR (declaration_state='invalid' AND declared_value_json IS NOT NULL
      AND declared_sha256 IS NULL AND integrity_state='mismatch')
  )
);

CREATE TRIGGER versions_no_update BEFORE UPDATE ON versions BEGIN
  SELECT RAISE(ABORT,'IMMUTABLE_VERSION');
END;
CREATE TRIGGER versions_no_delete BEFORE DELETE ON versions BEGIN
  SELECT RAISE(ABORT,'IMMUTABLE_VERSION');
END;
CREATE TRIGGER receipts_no_update BEFORE UPDATE ON receipts BEGIN
  SELECT RAISE(ABORT,'IMMUTABLE_RECEIPT');
END;
CREATE TRIGGER receipts_no_delete BEFORE DELETE ON receipts BEGIN
  SELECT RAISE(ABORT,'IMMUTABLE_RECEIPT');
END;
CREATE TRIGGER legacy_no_update BEFORE UPDATE ON legacy_sources BEGIN
  SELECT RAISE(ABORT,'IMMUTABLE_LEGACY');
END;
CREATE TRIGGER legacy_no_delete BEFORE DELETE ON legacy_sources BEGIN
  SELECT RAISE(ABORT,'IMMUTABLE_LEGACY');
END;

CREATE VIEW current_records AS
  SELECT v.*, e.created_at FROM entries e
  JOIN versions v ON v.entry_id=e.id AND v.revision=e.current_revision;
