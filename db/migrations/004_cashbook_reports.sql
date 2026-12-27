SET LOCAL search_path = crm, public;

CREATE TABLE cashbooks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code text NOT NULL UNIQUE CHECK(code IN ('balashikha','yauza','lyublino','tver','office')),
    name text NOT NULL,
    kind text NOT NULL CHECK(kind IN ('showroom','office')),
    opening_safe_rub numeric(14,2) NOT NULL DEFAULT 0,
    opening_elec_rub numeric(14,2) NOT NULL DEFAULT 0,
    default_transfers_electronic boolean NOT NULL DEFAULT false,
    CHECK ((code='office')=(kind='office'))
);
INSERT INTO cashbooks(code,name,kind,default_transfers_electronic) VALUES
    ('balashikha','Балашиха','showroom',false),
    ('yauza','Яуза','showroom',false),
    ('lyublino','Люблино','showroom',true),
    ('tver','Тверь','showroom',false),
    ('office','Офис (ALMALI OFISE)','office',false);

CREATE TABLE cashbook_months (
    cashbook_id uuid REFERENCES cashbooks,
    year integer CHECK(year BETWEEN 1 AND 9999),
    month integer CHECK(month BETWEEN 1 AND 12),
    transfers_electronic boolean NOT NULL,
    closed boolean NOT NULL DEFAULT false,
    PRIMARY KEY(cashbook_id,year,month)
);
CREATE TABLE cashbook_staff (
    cashbook_id uuid REFERENCES cashbooks,
    staff_id uuid REFERENCES staff,
    PRIMARY KEY(cashbook_id,staff_id)
);

CREATE TABLE cashbook_entries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cashbook_id uuid NOT NULL REFERENCES cashbooks,
    entry_date date NOT NULL CHECK (entry_date BETWEEN DATE '0001-01-01' AND DATE '9999-12-31'),
    order_number text, order_id uuid REFERENCES orders,
    op_type text NOT NULL CHECK(op_type IN ('income','expense')),
    category text NOT NULL,
    source text, counterparty text, phone text, comment text,
    m2 numeric(12,3) NOT NULL DEFAULT 0 CHECK(m2>=0),
    pay_method text, recipient text,
    income_rub numeric(14,2) NOT NULL DEFAULT 0 CHECK(income_rub>=0),
    expense_rub numeric(14,2) NOT NULL DEFAULT 0 CHECK(expense_rub>=0),
    author_id uuid NOT NULL REFERENCES staff,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    fix_requested boolean NOT NULL DEFAULT false,
    fix_requested_by uuid REFERENCES staff, fix_reason text,
    fix_approved boolean NOT NULL DEFAULT false,
    fix_decided_by uuid REFERENCES staff, fix_decided_at timestamptz,
    CHECK(NOT fix_approved OR (fix_decided_by IS NOT NULL AND fix_requested_by IS NOT NULL)),
    CHECK(NOT fix_requested OR (fix_requested_by IS NOT NULL AND NOT fix_approved))
);
CREATE INDEX cashbook_chronology ON cashbook_entries(cashbook_id,entry_date,created_at,id);

-- A separate journal keeps financial details out of the general order timeline.
CREATE TABLE cashbook_journal (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cashbook_id uuid NOT NULL, actor_id uuid REFERENCES staff,
    happened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    entity text NOT NULL, operation text NOT NULL,
    previous_data jsonb, current_data jsonb
);

CREATE FUNCTION cashbook_actor() RETURNS uuid LANGUAGE sql STABLE AS $$
    SELECT t.staff_id FROM crm.api_tokens t JOIN crm.staff s ON s.id=t.staff_id
    WHERE t.digest=current_setting('crm.cashbook_token',true) AND t.expires_at>now() AND s.active
$$;

CREATE FUNCTION log_cashbook_change() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    before_row jsonb := to_jsonb(OLD);
    after_row jsonb := to_jsonb(NEW);
    data jsonb := coalesce(after_row,before_row);
    actor uuid := crm.cashbook_actor();
BEGIN
    IF TG_TABLE_NAME='cashbook_entries' AND TG_OP='INSERT' THEN
        actor := coalesce(actor,NEW.author_id);
    END IF;
    INSERT INTO crm.cashbook_journal(cashbook_id,actor_id,entity,operation,previous_data,current_data)
    VALUES (coalesce(data->>'cashbook_id',data->>'id')::uuid,actor,TG_TABLE_NAME,TG_OP,before_row,after_row);
    RETURN NULL;
END $$;
CREATE TRIGGER log_entry AFTER INSERT OR UPDATE OR DELETE ON cashbook_entries
    FOR EACH ROW EXECUTE FUNCTION log_cashbook_change();
CREATE TRIGGER log_month AFTER INSERT OR UPDATE OR DELETE ON cashbook_months
    FOR EACH ROW EXECUTE FUNCTION log_cashbook_change();
CREATE TRIGGER log_book AFTER INSERT OR UPDATE OR DELETE ON cashbooks
    FOR EACH ROW EXECUTE FUNCTION log_cashbook_change();
CREATE TRIGGER log_membership AFTER INSERT OR UPDATE OR DELETE ON cashbook_staff
    FOR EACH ROW EXECUTE FUNCTION log_cashbook_change();

CREATE FUNCTION guard_cashbook_entry() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    actor uuid := crm.cashbook_actor();
    director boolean := EXISTS(SELECT FROM crm.staff_roles WHERE staff_id=actor AND role='director');
    action text := current_setting('crm.cashbook_action',true);
    book uuid := coalesce(NEW.cashbook_id,OLD.cashbook_id);
    period date;
    metadata text[] := ARRAY['fix_requested','fix_requested_by','fix_reason','fix_approved','fix_decided_at','fix_decided_by'];
BEGIN
    IF TG_OP='INSERT' THEN
        IF NEW.fix_requested OR NEW.fix_approved OR NEW.fix_decided_by IS NOT NULL
           OR (actor IS NOT NULL AND NEW.author_id<>actor) THEN
            RAISE EXCEPTION 'invalid initial approval' USING ERRCODE='23514';
        END IF;
    ELSIF actor IS NULL THEN
        RAISE EXCEPTION 'authenticated actor required' USING ERRCODE='23514';
    END IF;
    IF actor IS NOT NULL AND NOT director
       AND NOT EXISTS(SELECT FROM crm.staff_roles WHERE staff_id=actor AND role='operations')
       AND NOT EXISTS(SELECT FROM crm.cashbook_staff WHERE staff_id=actor AND cashbook_id=book) THEN
        RAISE EXCEPTION 'wrong cashbook' USING ERRCODE='23514';
    END IF;
    IF TG_OP='UPDATE' AND (NEW.id,NEW.author_id,NEW.created_at,NEW.cashbook_id)
       IS DISTINCT FROM (OLD.id,OLD.author_id,OLD.created_at,OLD.cashbook_id) THEN
        RAISE EXCEPTION 'immutable identity' USING ERRCODE='23514';
    END IF;
    -- Lock both periods in chronological order for edits across month boundaries.
    FOR period IN SELECT DISTINCT date_trunc('month',d::timestamp)::date
                  FROM unnest(ARRAY[OLD.entry_date,NEW.entry_date]) d WHERE d IS NOT NULL ORDER BY 1
    LOOP
        INSERT INTO crm.cashbook_months(cashbook_id,year,month,transfers_electronic)
        SELECT book,extract(year FROM period),extract(month FROM period),default_transfers_electronic
        FROM crm.cashbooks WHERE id=book ON CONFLICT DO NOTHING;
        IF (SELECT closed FROM crm.cashbook_months WHERE cashbook_id=book
          AND year=extract(year FROM period) AND month=extract(month FROM period) FOR SHARE) THEN
            RAISE EXCEPTION 'closed month' USING ERRCODE='23514', CONSTRAINT='cashbook_closed';
        END IF;
    END LOOP;
    IF TG_OP='INSERT' THEN RETURN NEW; END IF;
    IF TG_OP='UPDATE' AND action IN ('request','decision') THEN
        IF (to_jsonb(NEW)-metadata) IS DISTINCT FROM (to_jsonb(OLD)-metadata) THEN
            RAISE EXCEPTION 'mixed correction and edit' USING ERRCODE='23514';
        END IF;
        IF action='request' AND NOT OLD.fix_requested AND NOT OLD.fix_approved
            AND nullif(trim(NEW.fix_reason),'') IS NOT NULL THEN
            NEW.fix_requested := true;
            NEW.fix_requested_by := actor;
            NEW.fix_approved := false;
            NEW.fix_decided_by := NULL;
            NEW.fix_decided_at := NULL;
        ELSIF action='decision' AND director AND OLD.fix_requested THEN
            NEW.fix_requested := false;
            NEW.fix_requested_by := OLD.fix_requested_by;
            NEW.fix_reason := OLD.fix_reason;
            NEW.fix_decided_by := actor;
            NEW.fix_decided_at := clock_timestamp();
        ELSE
            RAISE EXCEPTION 'invalid correction state' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END IF;
    IF NOT director AND NOT (OLD.fix_approved AND OLD.fix_requested_by IS NOT DISTINCT FROM actor) THEN
        RAISE EXCEPTION 'approval required' USING ERRCODE='23514';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    NEW.fix_requested := false;
    NEW.fix_approved := false;
    NEW.fix_requested_by := NULL;
    NEW.fix_reason := NULL;
    NEW.fix_decided_by := NULL;
    NEW.fix_decided_at := NULL;
    RETURN NEW;
END $$;
CREATE TRIGGER protect_entry BEFORE INSERT OR UPDATE OR DELETE ON cashbook_entries
    FOR EACH ROW EXECUTE FUNCTION guard_cashbook_entry();

-- Each posting uses its own month's setting, even when read as a carry-forward.
CREATE VIEW cashbook_movements AS
WITH postings AS (
    SELECT e.*, b.kind, e.income_rub-e.expense_rub AS net,
       (trim(e.pay_method) IN ('эквайринг','По счету','По счёту','на счёт','на счет','оплата с счета','оплата с счёта')
       OR (trim(e.pay_method)='перевод' AND m.transfers_electronic)) AS electronic
    FROM crm.cashbook_entries e JOIN crm.cashbooks b ON e.cashbook_id=b.id
    JOIN crm.cashbook_months m ON m.cashbook_id=b.id AND m.year=extract(year FROM e.entry_date)
       AND m.month=extract(month FROM e.entry_date)
)
SELECT p.*,
    CASE WHEN kind='office' THEN net
         WHEN category='Электронные → сейф' THEN income_rub
         WHEN category='Сейф → электронные' THEN -expense_rub
         WHEN electronic THEN 0 ELSE net END AS safe_delta,
    CASE WHEN kind='office' THEN 0
         WHEN category='Электронные → сейф' THEN -income_rub
         WHEN category='Сейф → электронные' THEN expense_rub
         WHEN electronic THEN net ELSE 0 END AS elec_delta,
    CASE WHEN trim(category)='' THEN 'нет категории'
         WHEN income_rub=0 AND expense_rub=0 THEN 'нет суммы'
         WHEN income_rub>0 AND expense_rub>0 THEN 'и приход и расход'
         WHEN op_type='income' AND expense_rub>0 THEN 'приход записан в расход'
         WHEN op_type='expense' AND income_rub>0 THEN 'расход записан в приход'
         WHEN kind='showroom' AND category='Продажа' AND nullif(trim(order_number),'') IS NULL AND order_id IS NULL THEN 'нет № заказа'
         ELSE '' END AS row_error
FROM postings p;

CREATE FUNCTION guard_cashbook_journal() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'cashbook journal is append-only' USING ERRCODE='23514';
END $$;
CREATE TRIGGER immutable_cashbook_log BEFORE UPDATE OR DELETE ON cashbook_journal
    FOR EACH ROW EXECUTE FUNCTION guard_cashbook_journal();
