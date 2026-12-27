SET LOCAL search_path = crm, pg_catalog;

ALTER TABLE clients ADD contact_person text, ADD email text,
 ADD next_contact_at timestamptz, ADD comment text;
CREATE INDEX contacts_client ON contacts(client_id);
ALTER TABLE shipments ADD comment text;
ALTER TABLE warehouse_jobs ADD instructions text;

ALTER TABLE payments ADD cashbook_entry_id uuid UNIQUE REFERENCES cashbook_entries;
CREATE INDEX payments_order ON payments(order_id);
CREATE TABLE cashbook_receipts (
 cashbook_id uuid NOT NULL REFERENCES cashbooks,
 request_id uuid NOT NULL, entry_id uuid NOT NULL UNIQUE REFERENCES cashbook_entries,
 PRIMARY KEY (cashbook_id, request_id)
);

-- A snapshot is evidence of a stage, never evidence of earlier transitions.
CREATE TABLE deal_stage_history (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 deal_id uuid NOT NULL REFERENCES deals,
 previous_stage text REFERENCES sales_stages,
 stage text NOT NULL REFERENCES sales_stages,
 recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 snapshot boolean NOT NULL DEFAULT false
);
CREATE INDEX deal_stages_by_deal ON deal_stage_history(deal_id,stage);
INSERT INTO deal_stage_history(deal_id,stage,snapshot) SELECT id,stage,true FROM deals;
CREATE FUNCTION record_deal_stage() RETURNS trigger LANGUAGE plpgsql
 SET search_path=crm,pg_catalog AS $$
BEGIN
 IF TG_OP='INSERT' OR OLD.stage IS DISTINCT FROM NEW.stage THEN
   INSERT INTO deal_stage_history(deal_id,previous_stage,stage) VALUES(NEW.id,OLD.stage,NEW.stage);
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER record_stage AFTER INSERT OR UPDATE OF stage ON deals
 FOR EACH ROW EXECUTE FUNCTION record_deal_stage();
CREATE INDEX order_lines_by_order ON order_items(order_id,sku,id);
