CREATE TABLE documents (
    document_id text PRIMARY KEY,
    run_id uuid NOT NULL UNIQUE,
    source_text text NOT NULL,
    status text NOT NULL DEFAULT 'QUEUED'
        CHECK (status IN ('QUEUED','EXTRACTING','CLASSIFYING','COMPLETED','FAILED')),
    total_tokens integer CHECK (total_tokens >= 0),
    extraction_attempts integer NOT NULL DEFAULT 0 CHECK (extraction_attempts >= 0),
    available_at timestamptz NOT NULL DEFAULT now(),
    claim_id uuid,
    lease_until timestamptz,
    last_claim_at timestamptz,
    failure_stage text CHECK (failure_stage IN ('extraction','classification')),
    error_code text,
    created_at timestamptz NOT NULL DEFAULT now(),
    run_created_at timestamptz NOT NULL DEFAULT now(),
    extraction_started_at timestamptz,
    extraction_ended_at timestamptz,
    classification_started_at timestamptz,
    classification_ended_at timestamptz,
    UNIQUE (document_id, run_id),
    CHECK ((claim_id IS NULL) = (lease_until IS NULL)),
    CHECK ((status = 'EXTRACTING') = (claim_id IS NOT NULL)),
    CHECK ((status = 'FAILED') = (failure_stage IS NOT NULL)),
    CHECK (status <> 'COMPLETED' OR total_tokens IS NOT NULL)
);

CREATE TABLE tokens (
    token_id uuid PRIMARY KEY,
    document_id text NOT NULL,
    run_id uuid NOT NULL,
    seq integer NOT NULL CHECK (seq >= 0),
    token_text text NOT NULL,
    entity_type text NOT NULL,
    page integer NOT NULL CHECK (page > 0),
    sentence integer NOT NULL CHECK (sentence > 0),
    char_start integer NOT NULL CHECK (char_start >= 0),
    char_end integer NOT NULL CHECK (char_end > char_start),
    context text NOT NULL,
    status text NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING','PROCESSING','CLASSIFIED','FAILED')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    available_at timestamptz NOT NULL DEFAULT now(),
    claim_id uuid,
    lease_until timestamptz,
    error_code text,
    classification text CHECK (classification IN
        ('PERSON','COMPANY','ADDRESS','DATE','LOCATION','UNKNOWN')),
    confidence double precision CHECK (confidence BETWEEN 0 AND 1),
    reasoning text,
    model text,
    classified_at timestamptz,
    FOREIGN KEY (document_id, run_id) REFERENCES documents(document_id, run_id),
    UNIQUE (run_id, seq),
    CHECK ((claim_id IS NULL) = (lease_until IS NULL)),
    CHECK ((status = 'PROCESSING') = (claim_id IS NOT NULL)),
    CHECK ((status = 'CLASSIFIED') = (classification IS NOT NULL)),
    CHECK ((status = 'CLASSIFIED') = (confidence IS NOT NULL)),
    CHECK ((status = 'CLASSIFIED') = (classified_at IS NOT NULL))
);

CREATE INDEX docs_ready ON documents (available_at, document_id)
    WHERE status = 'QUEUED';
CREATE INDEX docs_expired ON documents (lease_until) WHERE status = 'EXTRACTING';
CREATE INDEX docs_turn ON documents (last_claim_at NULLS FIRST, run_created_at, document_id)
    WHERE status = 'CLASSIFYING';
CREATE INDEX tokens_ready ON tokens (run_id, available_at, seq) WHERE status = 'PENDING';
CREATE INDEX tokens_expired ON tokens (run_id, lease_until) WHERE status = 'PROCESSING';
CREATE INDEX tokens_progress ON tokens (run_id, status);
CREATE INDEX tokens_category ON tokens (classification, document_id, seq);
CREATE INDEX tokens_page ON tokens (document_id, page, seq);
