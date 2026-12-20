CREATE SCHEMA IF NOT EXISTS parse_cluster;
REVOKE ALL ON SCHEMA parse_cluster FROM PUBLIC;
SET LOCAL search_path TO parse_cluster, pg_catalog;

CREATE TABLE IF NOT EXISTS nodes (
    name text PRIMARY KEY, slots integer NOT NULL CHECK (slots >= 0),
    normal_limit integer NOT NULL CHECK (normal_limit >= 0),
    urgent_limit integer NOT NULL CHECK (urgent_limit >= 0),
    draining boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS workers (
    session uuid PRIMARY KEY, node text NOT NULL REFERENCES nodes,
    roles text[] NOT NULL, profile text NOT NULL,
    seen timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS jobs (
    id uuid PRIMARY KEY, caller text NOT NULL, mode text NOT NULL,
    key_hash text, fingerprint text NOT NULL, options jsonb NOT NULL,
    profile text NOT NULL, priority integer NOT NULL CHECK (priority IN (0,9)),
    generation int NOT NULL DEFAULT 0, owner text REFERENCES nodes,
    state text NOT NULL DEFAULT 'PENDING', stage text NOT NULL DEFAULT 'queued',
    source jsonb, manifest jsonb, images integer NOT NULL DEFAULT 0,
    result jsonb, error text, created timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished timestamptz,
    UNIQUE(caller,mode,key_hash)
);
CREATE INDEX IF NOT EXISTS admissions ON jobs(owner,priority) WHERE owner IS NOT NULL;
CREATE INDEX IF NOT EXISTS pending_by_caller ON jobs(caller) WHERE state IN ('PENDING','STARTED');
CREATE INDEX IF NOT EXISTS expired_by_age ON jobs(finished) WHERE state IN ('SUCCESS','FAILURE');
CREATE INDEX IF NOT EXISTS live_roles ON workers(profile,seen);
CREATE TABLE IF NOT EXISTS work (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job uuid NOT NULL REFERENCES jobs, generation int NOT NULL,
    role text NOT NULL CHECK(role IN ('parse','vision','merge')), seq int NOT NULL DEFAULT 0,
    priority integer NOT NULL,
    due timestamptz NOT NULL DEFAULT clock_timestamp(),
    session uuid REFERENCES workers, expires timestamptz, epoch bigint NOT NULL DEFAULT 0,
    attempts int NOT NULL DEFAULT 0,
    UNIQUE(job,generation,role,seq),
    CHECK ((session IS NULL) = (expires IS NULL))
);
CREATE INDEX IF NOT EXISTS available ON work(priority,due,id) WHERE session IS NULL;
CREATE INDEX IF NOT EXISTS running ON work(expires) WHERE session IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS one_per_worker ON work(session) WHERE session IS NOT NULL;
CREATE TABLE IF NOT EXISTS pictures (
    job uuid NOT NULL REFERENCES jobs, seq int NOT NULL, asset jsonb NOT NULL,
    PRIMARY KEY(job,seq)
);
CREATE TABLE IF NOT EXISTS events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job uuid NOT NULL REFERENCES jobs, generation int NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    action text NOT NULL, item bigint, epoch bigint, node text
);
CREATE INDEX IF NOT EXISTS history ON events(job,id);
CREATE TABLE IF NOT EXISTS resumes (
    job uuid NOT NULL REFERENCES jobs, request_hash text NOT NULL, generation int NOT NULL,
    PRIMARY KEY(job,request_hash)
);
CREATE TABLE IF NOT EXISTS objects (
    path text PRIMARY KEY, job uuid REFERENCES jobs, created timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS orphan_age ON objects(created) WHERE job IS NULL;
CREATE INDEX IF NOT EXISTS job_objects ON objects(job) WHERE job IS NOT NULL;
CREATE TABLE IF NOT EXISTS readers (
    id uuid PRIMARY KEY, job uuid NOT NULL REFERENCES jobs, expires timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS active_reads ON readers(job,expires);
