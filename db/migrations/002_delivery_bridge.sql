SET LOCAL search_path = crm, public;
-- account_key distinguishes marketplace accounts that share an identifier namespace.
CREATE TABLE shipment_links (
    source text NOT NULL, account_key text NOT NULL, external_id text NOT NULL,
    shipment_id uuid NOT NULL REFERENCES shipments,
    PRIMARY KEY(source, account_key, external_id)
);
CREATE TABLE order_links (
    source text NOT NULL, account_key text NOT NULL, external_id text NOT NULL,
    order_id uuid NOT NULL REFERENCES orders,
    PRIMARY KEY(source, account_key, external_id)
);
-- Consume an event and persist its effects in the same transaction.
CREATE TABLE processed_events (
    source text NOT NULL, account_key text NOT NULL, event_key text NOT NULL,
    processed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(source, account_key, event_key)
);
CREATE TABLE outbox (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), order_id uuid NOT NULL REFERENCES orders,
    event_type text NOT NULL, payload jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz, attempts integer NOT NULL DEFAULT 0 CHECK(attempts >= 0)
);
CREATE INDEX unpublished_events ON outbox(created_at) WHERE published_at IS NULL;
