-- Catalogue. Safe to run again. Needs PostgreSQL 15+ with pgvector and pg_trgm.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS topics (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  qid text NOT NULL UNIQUE,              -- Wikidata id: one meaning, whatever it is called
  title text NOT NULL,
  description text NOT NULL DEFAULT '',
  popularity int NOT NULL DEFAULT 0,     -- language editions; picks the likeliest meaning
  passes int NOT NULL DEFAULT 0,         -- how much of the article has been read
  last_run_at timestamptz
);

-- Every name that leads to a topic. One name may lead to several topics.
CREATE TABLE IF NOT EXISTS aliases (
  key text NOT NULL,
  topic_id bigint NOT NULL REFERENCES topics ON DELETE CASCADE,
  PRIMARY KEY (key, topic_id)
);
CREATE INDEX IF NOT EXISTS aliases_trgm ON aliases USING gin (key gin_trgm_ops);

-- Each name with one letter missing, so a typo is an index lookup and not a scan.
CREATE TABLE IF NOT EXISTS alias_typos (
  typo text NOT NULL,
  key text NOT NULL,
  PRIMARY KEY (typo, key)
);

CREATE TABLE IF NOT EXISTS facts (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  topic_id bigint NOT NULL REFERENCES topics,
  text text NOT NULL,
  claim_key text NOT NULL UNIQUE,        -- sorted key words: a hard stop on obvious repeats
  score real NOT NULL,
  min_age smallint NOT NULL,             -- 6 or 9
  safety smallint NOT NULL,              -- 0 strict, 1 standard
  status text NOT NULL DEFAULT 'live' CHECK (status IN ('live', 'pulled')),
  pull_reason text,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- Finds similar wording when the embedding quota is used up.
CREATE INDEX IF NOT EXISTS facts_trgm ON facts USING gin (text gin_trgm_ops);

-- Large and rarely read, so kept off the fetch path.
CREATE TABLE IF NOT EXISTS fact_audit (
  fact_id bigint PRIMARY KEY REFERENCES facts ON DELETE CASCADE,
  evidence jsonb NOT NULL,
  checks jsonb NOT NULL,
  models jsonb NOT NULL,
  prompt_version text NOT NULL,
  run_id text NOT NULL,
  cost_usd double precision NOT NULL
);

-- Only the repeat check reads vectors. Fetches never do.
CREATE TABLE IF NOT EXISTS fact_vectors (
  fact_id bigint PRIMARY KEY REFERENCES facts ON DELETE CASCADE,
  v halfvec(256) NOT NULL
);
CREATE INDEX IF NOT EXISTS fact_vectors_hnsw ON fact_vectors USING hnsw (v halfvec_cosine_ops);

-- The fetch path: one narrow, ordered list per topic, holding live facts only.
CREATE TABLE IF NOT EXISTS shelf (
  topic_id bigint NOT NULL,
  score real NOT NULL,
  fact_id bigint NOT NULL,
  min_age smallint NOT NULL,
  safety smallint NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS shelf_order ON shelf (topic_id, score DESC, fact_id) INCLUDE (min_age, safety);
CREATE INDEX IF NOT EXISTS shelf_fact ON shelf (fact_id);

-- Who has seen what. The primary key is what makes "never twice" a guarantee.
CREATE TABLE IF NOT EXISTS seen (
  reader bigint NOT NULL,                -- hash of the caller's reader id; no raw ids stored
  fact_id bigint NOT NULL,
  PRIMARY KEY (reader, fact_id)
) PARTITION BY HASH (reader);
DO $$ BEGIN
  FOR i IN 0..15 LOOP
    EXECUTE format('CREATE TABLE IF NOT EXISTS seen_%s PARTITION OF seen FOR VALUES WITH (MODULUS 16, REMAINDER %s)', i, i);
  END LOOP;
END $$;

-- What happened to a fact, and why. Only ever added to.
CREATE TABLE IF NOT EXISTS fact_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  fact_id bigint NOT NULL,
  event text NOT NULL,
  reason text NOT NULL DEFAULT '',
  actor text NOT NULL DEFAULT '',
  at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS fact_events_fact ON fact_events (fact_id);

-- Work queue and run history in one.
CREATE TABLE IF NOT EXISTS runs (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  key text NOT NULL,
  topic text NOT NULL,
  origin text NOT NULL,                  -- 'visitor' or 'fetch'
  status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed')),
  kept int,
  result jsonb,
  error text,
  created_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz,
  finished_at timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS runs_one_active ON runs (key) WHERE status IN ('queued', 'running');
CREATE INDEX IF NOT EXISTS runs_recent ON runs (key, finished_at DESC);
