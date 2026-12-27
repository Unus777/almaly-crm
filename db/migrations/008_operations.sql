SET LOCAL search_path = crm, pg_catalog;
ALTER TABLE transfers ADD created_by uuid REFERENCES staff,
 ADD origin_owner uuid REFERENCES staff, ADD destination_owner uuid REFERENCES staff,
 ADD created_at timestamptz NOT NULL DEFAULT now();
ALTER TABLE transfer_items ADD name text;
ALTER TABLE clients ADD merged_into uuid REFERENCES clients;
CREATE INDEX contacts_phone ON contacts(normalize_phone(phone));
ALTER TABLE orders DROP CONSTRAINT orders_deal_id_client_id_fkey,
 ADD FOREIGN KEY(deal_id,client_id) REFERENCES deals(id,client_id) ON UPDATE CASCADE;
ALTER TABLE tasks ADD department text, ADD client_id uuid REFERENCES clients,
 ADD created_at timestamptz NOT NULL DEFAULT now(), ADD finished_at timestamptz,
 ADD requires_review boolean NOT NULL DEFAULT false, ADD delay_reason text,
 ADD series_id uuid REFERENCES tasks, ADD next_run timestamptz,
 ADD UNIQUE(series_id,due_at);
CREATE INDEX task_schedule ON tasks(next_run) WHERE next_run IS NOT NULL;
CREATE TABLE task_steps (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), task_id uuid NOT NULL REFERENCES tasks,
 position int NOT NULL, title text NOT NULL, done boolean NOT NULL DEFAULT false,
 UNIQUE(task_id,position)
);
CREATE TABLE work_log (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 job_id uuid REFERENCES warehouse_jobs, transfer_id uuid REFERENCES transfers, task_id uuid REFERENCES tasks,
 actor_id uuid NOT NULL REFERENCES staff, action text NOT NULL, comment text,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 CHECK(num_nonnulls(job_id,transfer_id,task_id)=1)
);
CREATE TABLE work_files (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(), job_id uuid REFERENCES warehouse_jobs,
 transfer_id uuid REFERENCES transfers, task_id uuid REFERENCES tasks,
 document_id uuid UNIQUE REFERENCES document_versions, author_id uuid NOT NULL REFERENCES staff,
 mime text NOT NULL CHECK(mime IN ('application/pdf','image/jpeg','image/png')),
 created_at timestamptz NOT NULL DEFAULT now(), content bytea NOT NULL,
 CHECK(octet_length(content) BETWEEN 1 AND 8388608),
 CHECK(num_nonnulls(job_id,transfer_id,task_id,document_id)=1)
);
CREATE TRIGGER immutable_file BEFORE UPDATE OR DELETE ON work_files
 FOR EACH ROW EXECUTE FUNCTION immutable_document();

ALTER TABLE shipments ADD completed_at timestamptz;
-- Reserve shipped quantities once, even for concurrent partial trips.
CREATE FUNCTION check_dispatch() RETURNS trigger LANGUAGE plpgsql SET search_path=crm,pg_catalog AS $$
DECLARE site uuid;
BEGIN
 IF NEW.state=OLD.state OR NEW.state NOT IN ('in_transit','partial','delivered','failed') THEN RETURN NEW; END IF;
 IF NEW.state <> 'in_transit' THEN NEW.completed_at=clock_timestamp(); END IF;
 -- External delivery-only orders have no CRM allocation or picking workflow.
 PERFORM 1 FROM orders WHERE id=NEW.order_id FOR UPDATE;
 IF NOT EXISTS(SELECT FROM shipment_items WHERE shipment_id=NEW.id)
 AND NOT EXISTS(SELECT FROM warehouse_jobs WHERE order_id=NEW.order_id)
 AND EXISTS(SELECT FROM shipment_links WHERE shipment_id=NEW.id) THEN RETURN NEW; END IF;
 site:=NEW.warehouse_id;
 IF site IS NULL THEN
   SELECT warehouse_id INTO site FROM warehouse_jobs WHERE order_id=NEW.order_id LIMIT 1;
   IF EXISTS(SELECT FROM warehouse_jobs WHERE order_id=NEW.order_id AND warehouse_id<>site)
   THEN site:=NULL; END IF;
 END IF;
 IF site IS NULL OR NOT EXISTS(SELECT FROM shipment_items WHERE shipment_id=NEW.id)
 OR EXISTS(SELECT FROM shipment_items x WHERE x.shipment_id=NEW.id AND
   x.planned + coalesce((SELECT sum(CASE WHEN t.state='in_transit' THEN y.planned ELSE y.delivered END)
    FROM shipment_items y JOIN shipments t ON t.id=y.shipment_id
    WHERE y.item_id=x.item_id AND t.id<>NEW.id AND t.warehouse_id=site
      AND t.state IN ('in_transit','partial','delivered','failed')),0)
   > coalesce((SELECT sum(w.picked) FROM warehouse_job_items w JOIN warehouse_jobs j ON j.id=w.job_id
     WHERE w.item_id=x.item_id AND j.warehouse_id=site AND j.state='shipped'),0))
 THEN RAISE EXCEPTION 'warehouse_dispatch_required' USING ERRCODE='23514',CONSTRAINT='warehouse_dispatch_required'; END IF;
 NEW.warehouse_id:=site;
 RETURN NEW;
END $$;
CREATE TRIGGER dispatch_gate BEFORE UPDATE OF state ON shipments FOR EACH ROW EXECUTE FUNCTION check_dispatch();
