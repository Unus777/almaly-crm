SET LOCAL search_path = crm, public;

-- One sale can have several postings with different delivery and MaxBot values.
ALTER TABLE shipments
    ADD number_1c text,
    ADD packs_text text,
    ADD m2 numeric(14,3) CHECK (m2>=0),
    ADD weight_kg numeric(14,3) CHECK (weight_kg>=0),
    ADD delivery_window text,
    ADD rub_per_m2 numeric(16,2),
    ADD net_profit_rub numeric(16,2),
    ADD source_fields text[] NOT NULL DEFAULT '{}';

ALTER TABLE processed_events
    ADD shipment_id uuid REFERENCES shipments,
    ADD payload_hash text,
    ADD revision bigint CHECK(revision>=0),
    ADD outcome text CHECK(outcome IN ('applied','stale'));

CREATE INDEX bridge_revision ON processed_events(shipment_id,source,account_key,revision DESC)
    WHERE outcome='applied' AND revision IS NOT NULL;
CREATE INDEX bridge_orders ON order_links(order_id);
CREATE INDEX bridge_shipments ON shipment_links(shipment_id);
CREATE INDEX bridge_shipment_details ON shipments(order_id);

CREATE TABLE bridge_tokens (
    digest text PRIMARY KEY,
    label text NOT NULL,
    permissions text[] NOT NULL CHECK (cardinality(permissions)>0 AND
        permissions <@ ARRAY['ingest','outbox','status']::text[]),
    source text CHECK (source IN ('ozon_almaly','ozon_remi','dealers_sheet','maxbot')),
    account_key text,
    expires_at timestamptz NOT NULL,
    CHECK ((source IS NULL AND account_key IS NULL) OR permissions=ARRAY['ingest']::text[])
);

CREATE TABLE bridge_errors (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    error_code text NOT NULL,
    source text, account_key text
);

-- The worker can observe multiple changes in the same transaction.
ALTER TABLE outbox ADD sequence_no bigint GENERATED ALWAYS AS IDENTITY UNIQUE;
CREATE INDEX bridge_pending_sequence ON outbox(sequence_no) WHERE published_at IS NULL;

-- The order lifecycle can also change outside the shipment endpoints.
CREATE FUNCTION publish_order_state() RETURNS trigger LANGUAGE plpgsql SET search_path = crm, pg_catalog AS $$
BEGIN
    INSERT INTO outbox(order_id,event_type,payload)
    VALUES (NEW.id,'order.status_changed',jsonb_build_object('state',NEW.state,'channel',NEW.channel,
        'orders',coalesce((SELECT jsonb_agg(jsonb_build_object('source',source,'account_key',account_key,
            'external_id',external_id)) FROM order_links WHERE order_id=NEW.id),'[]'::jsonb)));
    RETURN NEW;
END;
$$;
CREATE TRIGGER order_state_outbox AFTER UPDATE OF state ON orders
    FOR EACH ROW WHEN (OLD.state IS DISTINCT FROM NEW.state) EXECUTE FUNCTION publish_order_state();
