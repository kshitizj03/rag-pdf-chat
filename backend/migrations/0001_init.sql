CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE visitors (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  token_hash bytea NOT NULL UNIQUE,
  last_seen_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE documents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  visitor_id bigint REFERENCES visitors ON DELETE CASCADE,  -- NULL: shared demo filing
  filename text NOT NULL,
  size_bytes int NOT NULL,
  page_count int,
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'processing', 'ready', 'failed')),
  pages_done int NOT NULL DEFAULT 0,
  attempts int NOT NULL DEFAULT 0,          -- since the last saved batch
  run_after timestamptz NOT NULL DEFAULT now(),
  lease_token uuid,
  lease_expires_at timestamptz,
  error text,
  created_at timestamptz NOT NULL DEFAULT now(),
  delete_after timestamptz                  -- NULL: never
);
CREATE INDEX documents_visitor ON documents (visitor_id);
CREATE INDEX documents_waiting ON documents (created_at) WHERE status IN ('queued', 'processing');

CREATE TABLE document_files (
  document_id uuid PRIMARY KEY REFERENCES documents ON DELETE CASCADE,
  content bytea NOT NULL
);

CREATE TABLE passages (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  document_id uuid NOT NULL REFERENCES documents ON DELETE CASCADE,
  page int NOT NULL,
  position int NOT NULL,
  header text NOT NULL,
  text text NOT NULL,
  embedding vector(384) NOT NULL,
  search tsvector GENERATED ALWAYS AS (to_tsvector('english', header || ' ' || text)) STORED,
  UNIQUE (document_id, page, position)
);
CREATE INDEX passages_search ON passages USING gin (search);

CREATE TABLE usage_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  visitor_id bigint,
  ip_hash bytea NOT NULL,
  kind text NOT NULL CHECK (kind IN ('upload', 'question', 'model_call')),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX usage_events_recent ON usage_events (kind, created_at);
