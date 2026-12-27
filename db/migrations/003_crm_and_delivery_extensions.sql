SET LOCAL search_path = crm, public;
CREATE FUNCTION normalize_phone(raw text) RETURNS text LANGUAGE sql IMMUTABLE STRICT AS $$
 SELECT CASE WHEN length(n)=10 THEN '7'||n WHEN length(n)=11 AND left(n,1)='8'
 THEN '7'||right(n,10) ELSE nullif(n,'') END FROM (SELECT regexp_replace(raw,'[^0-9]','','g') n) s
$$;
ALTER TABLE clients ADD phone text, ADD inn text CHECK(inn ~ '^([0-9]{10}|[0-9]{12})$'),
 ADD phone_normalized text GENERATED ALWAYS AS (crm.normalize_phone(phone)) STORED,
 ADD archived boolean NOT NULL DEFAULT false,
 ADD CHECK(phone IS NULL OR (phone_normalized IS NOT NULL AND length(phone_normalized) BETWEEN 7 AND 15));
-- Backfill only an unambiguous historical primary phone.
UPDATE clients c SET phone=(SELECT min(phone) FROM contacts WHERE client_id=c.id AND phone IS NOT NULL
 AND length(crm.normalize_phone(phone)) BETWEEN 7 AND 15 HAVING count(DISTINCT crm.normalize_phone(phone))=1),
 inn=nullif(btrim(coalesce(company_details->>'inn',company_details->>'ИНН')),'')
 WHERE EXISTS(SELECT 1 FROM contacts WHERE client_id=c.id) OR company_details IS NOT NULL;
CREATE UNIQUE INDEX client_phone_unique ON clients(phone_normalized) WHERE phone_normalized IS NOT NULL;
CREATE UNIQUE INDEX client_inn_unique ON clients(inn) WHERE inn IS NOT NULL;
ALTER TABLE deals ADD archived boolean NOT NULL DEFAULT false;
ALTER TABLE order_items ADD unit_price numeric(14,2) CHECK(unit_price>=0),
 ADD amount numeric(18,2) GENERATED ALWAYS AS (round(quantity*unit_price,2)) STORED;
CREATE TABLE payments(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), order_id uuid NOT NULL REFERENCES orders,
 amount numeric(14,2) NOT NULL CHECK(amount>0), paid_on date NOT NULL, method text NOT NULL, comment text);
ALTER TABLE shipments ADD courier_locked boolean NOT NULL DEFAULT false,
 ADD lat numeric CHECK(lat BETWEEN -90 AND 90), ADD lng numeric CHECK(lng BETWEEN -180 AND 180),
 ADD CHECK ((lat IS NULL)=(lng IS NULL)), ADD zone text, ADD route text,
 ADD distance_km numeric(9,2) NOT NULL DEFAULT 0 CHECK(distance_km>=0),
 ADD base_rub numeric(12,2) NOT NULL DEFAULT 0 CHECK(base_rub>=0),
 ADD rate_per_km numeric(12,2) NOT NULL DEFAULT 0 CHECK(rate_per_km>=0),
 ADD payout_rub numeric(18,2) GENERATED ALWAYS AS (round(base_rub+rate_per_km*distance_km,2)) STORED,
 ADD CHECK(NOT courier_locked OR courier_id IS NOT NULL);
CREATE TABLE shipment_transfer_requests(id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 shipment_id uuid NOT NULL REFERENCES shipments, requester_id uuid NOT NULL REFERENCES staff,
 target_id uuid NOT NULL REFERENCES staff, reason text NOT NULL, CHECK(requester_id<>target_id),
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','approved','rejected')),
 decided_by uuid REFERENCES staff, created_at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX pending_transfer ON shipment_transfer_requests(shipment_id) WHERE state='pending';
CREATE TABLE notifications(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), staff_id uuid REFERENCES staff,
 role text CHECK(role IN ('director','operations','sales','coordinator','warehouse','courier')),
 message text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), CHECK(num_nonnulls(staff_id,role)=1));
CREATE TABLE comments(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), order_id uuid REFERENCES orders,
 task_id uuid REFERENCES tasks, author_id uuid NOT NULL REFERENCES staff, body text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), CHECK(num_nonnulls(task_id,order_id)=1));
CREATE TABLE attachments(id uuid PRIMARY KEY DEFAULT gen_random_uuid(), order_id uuid REFERENCES orders,
 task_id uuid REFERENCES tasks, author_id uuid NOT NULL REFERENCES staff, storage_key text NOT NULL,
 filename text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), CHECK(num_nonnulls(task_id,order_id)=1));
CREATE FUNCTION immutable_document() RETURNS trigger LANGUAGE plpgsql AS $$
 BEGIN RAISE EXCEPTION 'Version is immutable' USING ERRCODE='23514'; END $$;
CREATE TRIGGER immutable_version BEFORE UPDATE OR DELETE ON document_versions FOR EACH ROW EXECUTE FUNCTION immutable_document();
CREATE TABLE api_tokens(digest text PRIMARY KEY, staff_id uuid NOT NULL REFERENCES staff, expires_at timestamptz NOT NULL);
