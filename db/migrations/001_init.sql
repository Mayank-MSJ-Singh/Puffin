-- Puffin Step 2 core relational schema

CREATE TABLE IF NOT EXISTS publications (
    publication_id TEXT PRIMARY KEY,
    as_of_date DATE NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('staging', 'active', 'retired')),
    is_active BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Ensure at most one publication is active at a time.
CREATE UNIQUE INDEX IF NOT EXISTS idx_one_active_publication
    ON publications (is_active)
    WHERE is_active = TRUE;

CREATE TABLE IF NOT EXISTS vendors (
    publication_id TEXT NOT NULL REFERENCES publications(publication_id) ON DELETE CASCADE,
    vendor_id TEXT NOT NULL,
    name TEXT NOT NULL,
    aliases TEXT[] NOT NULL DEFAULT '{}',
    organization TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (publication_id, vendor_id)
);

CREATE TABLE IF NOT EXISTS inspections (
    publication_id TEXT NOT NULL REFERENCES publications(publication_id) ON DELETE CASCADE,
    inspection_id TEXT NOT NULL,
    vendor_id TEXT NOT NULL,
    inspection_date DATE NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('passed', 'failed', 'pending')),
    source_ref TEXT NOT NULL,
    PRIMARY KEY (publication_id, inspection_id),
    FOREIGN KEY (publication_id, vendor_id) REFERENCES vendors(publication_id, vendor_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS supply_edges (
    publication_id TEXT NOT NULL REFERENCES publications(publication_id) ON DELETE CASCADE,
    edge_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    edge_type TEXT NOT NULL CHECK (edge_type IN ('supplies', 'used_in')),
    valid_from DATE NOT NULL,
    valid_to DATE,
    organization TEXT NOT NULL DEFAULT 'default',
    source_ref TEXT NOT NULL,
    revision TEXT NOT NULL,
    PRIMARY KEY (publication_id, edge_id)
);

CREATE INDEX IF NOT EXISTS idx_supply_edges_lookup
    ON supply_edges (publication_id, source_id, valid_from, valid_to);

CREATE TABLE IF NOT EXISTS orders (
    publication_id TEXT NOT NULL REFERENCES publications(publication_id) ON DELETE CASCADE,
    order_id TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('accepted', 'partially_fulfilled', 'fulfilled', 'cancelled')),
    currency TEXT NOT NULL,
    PRIMARY KEY (publication_id, order_id)
);

CREATE TABLE IF NOT EXISTS order_lines (
    publication_id TEXT NOT NULL REFERENCES publications(publication_id) ON DELETE CASCADE,
    order_id TEXT NOT NULL,
    line_id TEXT NOT NULL,
    product_id TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    extended_value NUMERIC(18, 2) NOT NULL,
    PRIMARY KEY (publication_id, order_id, line_id),
    FOREIGN KEY (publication_id, order_id) REFERENCES orders(publication_id, order_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS agreements (
    publication_id TEXT NOT NULL REFERENCES publications(publication_id) ON DELETE CASCADE,
    agreement_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    vendor_id TEXT NOT NULL,
    signed BOOLEAN NOT NULL,
    valid_from DATE NOT NULL,
    valid_to DATE,
    supersedes TEXT,
    document_hash TEXT NOT NULL,
    PRIMARY KEY (publication_id, agreement_id, revision),
    FOREIGN KEY (publication_id, vendor_id) REFERENCES vendors(publication_id, vendor_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS clause_evidence (
    publication_id TEXT NOT NULL REFERENCES publications(publication_id) ON DELETE CASCADE,
    evidence_id TEXT NOT NULL,
    agreement_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    clause TEXT NOT NULL,
    page INTEGER NOT NULL CHECK (page >= 1),
    quote TEXT NOT NULL,
    finding TEXT NOT NULL,
    credit_due TEXT NOT NULL CHECK (credit_due IN ('yes', 'no', 'undetermined')),
    PRIMARY KEY (publication_id, evidence_id),
    FOREIGN KEY (publication_id, agreement_id, revision)
        REFERENCES agreements(publication_id, agreement_id, revision) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS investigations (
    investigation_id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE,
    publication_id TEXT NOT NULL REFERENCES publications(publication_id),
    owner_id TEXT NOT NULL,
    request_json JSONB NOT NULL,
    lifecycle_status TEXT NOT NULL CHECK (
        lifecycle_status IN ('queued', 'running', 'completed', 'failed', 'cancelled')
    ),
    result_json JSONB,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS investigation_events (
    event_id BIGSERIAL PRIMARY KEY,
    investigation_id TEXT NOT NULL REFERENCES investigations(investigation_id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE OR REPLACE VIEW v_open_order_totals AS
SELECT
    o.publication_id,
    o.order_id,
    o.status,
    o.currency,
    COALESCE(SUM(ol.extended_value), 0.00)::NUMERIC(18, 2) AS order_value
FROM orders o
JOIN order_lines ol
  ON ol.publication_id = o.publication_id
 AND ol.order_id = o.order_id
WHERE o.status IN ('accepted', 'partially_fulfilled')
GROUP BY o.publication_id, o.order_id, o.status, o.currency;
