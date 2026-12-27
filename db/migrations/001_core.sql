CREATE SCHEMA crm;
SET LOCAL search_path = crm, public;

CREATE TABLE warehouses (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code text NOT NULL UNIQUE,
    name text NOT NULL
);
INSERT INTO warehouses (code, name) VALUES ('balashikha','Балашиха'), ('tver','Тверь');

CREATE TABLE staff (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    identity_subject text NOT NULL UNIQUE,
    display_name text NOT NULL,
    active boolean NOT NULL DEFAULT true
);
CREATE TABLE staff_roles (
    staff_id uuid REFERENCES staff NOT NULL,
    role text NOT NULL CHECK (role IN ('director','operations','sales','coordinator','warehouse','courier')),
    PRIMARY KEY (staff_id, role)
);
CREATE TABLE warehouse_staff (
    warehouse_id uuid REFERENCES warehouses,
    staff_id uuid REFERENCES staff,
    PRIMARY KEY (warehouse_id, staff_id)
);

CREATE TABLE clients (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    kind text NOT NULL,
    manager_id uuid NOT NULL REFERENCES staff,
    city text, region text, address text, company_details jsonb,
    first_contact date, status text NOT NULL DEFAULT 'active'
);
CREATE TABLE contacts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id uuid NOT NULL REFERENCES clients,
    name text NOT NULL, phone text, email text
);
CREATE TABLE sales_stages (
    code text PRIMARY KEY, label text NOT NULL, position integer NOT NULL UNIQUE
);
INSERT INTO sales_stages VALUES
    ('lead','Новый клиент',1), ('contact','Первый контакт',2), ('negotiation','Переговоры',3),
    ('interested','Заинтересован',4), ('confirmed','Заказ подтверждён',5),
    ('handoff','Передан координатору',6), ('won','Завершена',7), ('lost','Отказ',8);
CREATE TABLE deals (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    client_id uuid NOT NULL REFERENCES clients, manager_id uuid NOT NULL REFERENCES staff,
    stage text NOT NULL REFERENCES sales_stages DEFAULT 'lead',
    source text, requirement text, amount_rub numeric(14,2) CHECK (amount_rub >= 0),
    next_step text, next_contact_at timestamptz, refusal_reason text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, client_id)
);
CREATE TABLE handoffs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), deal_id uuid NOT NULL REFERENCES deals,
    sender_id uuid NOT NULL REFERENCES staff, coordinator_id uuid NOT NULL REFERENCES staff,
    sent_at timestamptz NOT NULL DEFAULT now(), accepted_at timestamptz,
    CHECK (accepted_at >= sent_at)
);
CREATE UNIQUE INDEX one_pending_handoff ON handoffs(deal_id) WHERE accepted_at IS NULL;

CREATE TABLE orders (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    number bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    client_id uuid REFERENCES clients, deal_id uuid,
    coordinator_id uuid REFERENCES staff, channel text NOT NULL,
    payment_state text NOT NULL DEFAULT 'unknown' CHECK (payment_state IN ('unknown','unpaid','partial','paid','refunded')),
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open','closed','cancelled')),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (deal_id IS NULL OR client_id IS NOT NULL),
    FOREIGN KEY (deal_id,client_id) REFERENCES deals(id,client_id)
);
CREATE TABLE order_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), order_id uuid NOT NULL REFERENCES orders,
    sku text NOT NULL, name text NOT NULL, quantity numeric(14,3) NOT NULL CHECK (quantity > 0),
    unit text NOT NULL, UNIQUE (id, order_id)
);
CREATE TABLE document_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), order_id uuid NOT NULL REFERENCES orders,
    document_key text NOT NULL, version integer NOT NULL CHECK (version > 0),
    kind text NOT NULL, number_1c text, storage_key text NOT NULL,
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    packs_text text, weight_kg numeric(12,3) CHECK (weight_kg >= 0),
    parsed_lines jsonb CHECK (jsonb_typeof(parsed_lines) = 'array'),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(order_id,document_key,version), UNIQUE(order_id,document_key,sha256), UNIQUE(id,order_id)
);
CREATE TABLE warehouse_jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), order_id uuid NOT NULL REFERENCES orders,
    warehouse_id uuid NOT NULL REFERENCES warehouses, assignee_id uuid REFERENCES staff,
    document_version_id uuid NOT NULL, ship_on date NOT NULL,
    state text NOT NULL DEFAULT 'new' CHECK (state IN ('new','accepted','picking','packed','shipped','issue')),
    FOREIGN KEY(document_version_id,order_id) REFERENCES document_versions(id,order_id),
    UNIQUE(id,order_id)
);
CREATE TABLE warehouse_job_items (
    job_id uuid NOT NULL, order_id uuid NOT NULL, item_id uuid NOT NULL,
    planned numeric(14,3) NOT NULL CHECK (planned > 0),
    picked numeric(14,3) NOT NULL DEFAULT 0 CHECK (picked BETWEEN 0 AND planned),
    PRIMARY KEY(job_id,item_id),
    FOREIGN KEY(job_id,order_id) REFERENCES warehouse_jobs(id,order_id),
    FOREIGN KEY(item_id,order_id) REFERENCES order_items(id,order_id)
);
CREATE TABLE shipments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), order_id uuid NOT NULL REFERENCES orders,
    method text NOT NULL CHECK (method IN ('courier','pickup','carrier')),
    warehouse_id uuid REFERENCES warehouses, courier_id uuid REFERENCES staff,
    scheduled_on date, address text, recipient text, phone text,
    cost_rub numeric(14,2) CHECK (cost_rub >= 0),
    state text NOT NULL DEFAULT 'planned' CHECK (state IN ('planned','in_transit','delivered','partial','failed','cancelled')),
    UNIQUE(id,order_id)
);
CREATE TABLE shipment_items (
    shipment_id uuid NOT NULL, order_id uuid NOT NULL, item_id uuid NOT NULL,
    planned numeric(14,3) NOT NULL CHECK (planned > 0),
    delivered numeric(14,3) NOT NULL DEFAULT 0 CHECK (delivered BETWEEN 0 AND planned),
    PRIMARY KEY(shipment_id,item_id),
    FOREIGN KEY(shipment_id,order_id) REFERENCES shipments(id,order_id),
    FOREIGN KEY(item_id,order_id) REFERENCES order_items(id,order_id)
);
CREATE TABLE transfers (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    origin_id uuid NOT NULL REFERENCES warehouses, destination_id uuid NOT NULL REFERENCES warehouses,
    scheduled_on date, sent_at timestamptz, received_at timestamptz,
    sender_id uuid REFERENCES staff, receiver_id uuid REFERENCES staff, document_ref text,
    CHECK(origin_id <> destination_id),
    CHECK(sent_at IS NULL OR sender_id IS NOT NULL),
    CHECK(received_at IS NULL OR (receiver_id IS NOT NULL AND sent_at IS NOT NULL AND received_at >= sent_at))
);
CREATE TABLE transfer_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), transfer_id uuid NOT NULL REFERENCES transfers,
    sku text NOT NULL, unit text NOT NULL, quantity numeric(14,3) NOT NULL CHECK(quantity > 0),
    received numeric(14,3) CHECK(received BETWEEN 0 AND quantity)
);
CREATE TABLE tasks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), parent_id uuid REFERENCES tasks,
    order_id uuid REFERENCES orders, author_id uuid NOT NULL REFERENCES staff, owner_id uuid NOT NULL REFERENCES staff,
    title text NOT NULL, expected_result text, due_at timestamptz, recurrence_rule text,
    priority smallint NOT NULL DEFAULT 2 CHECK(priority BETWEEN 1 AND 3),
    state text NOT NULL DEFAULT 'new' CHECK(state IN ('new','accepted','working','review','done','cancelled')),
    CHECK (parent_id IS DISTINCT FROM id)
);
CREATE TABLE task_assignees (
    task_id uuid REFERENCES tasks, staff_id uuid REFERENCES staff, PRIMARY KEY(task_id,staff_id)
);
CREATE TABLE activity (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    occurred_at timestamptz NOT NULL DEFAULT now(), actor_id uuid REFERENCES staff,
    client_id uuid REFERENCES clients, order_id uuid REFERENCES orders, task_id uuid REFERENCES tasks,
    deal_id uuid REFERENCES deals, transfer_id uuid REFERENCES transfers,
    event_type text NOT NULL, details jsonb NOT NULL DEFAULT '{}',
    CHECK(num_nonnulls(client_id,order_id,task_id,deal_id,transfer_id) >= 1)
);
CREATE INDEX tasks_due ON tasks(owner_id,due_at) WHERE state NOT IN ('done','cancelled');
CREATE INDEX warehouse_queue ON warehouse_jobs(warehouse_id,state,ship_on);
CREATE INDEX courier_queue ON shipments(courier_id,scheduled_on);
CREATE INDEX order_timeline ON activity(order_id,occurred_at);
