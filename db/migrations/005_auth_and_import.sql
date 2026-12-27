SET LOCAL search_path = crm, public;
ALTER TABLE staff
    ADD login text UNIQUE CHECK(login <> '' AND login = btrim(login)),
    ADD password_hash text,
    ADD must_change_password boolean NOT NULL DEFAULT false,
    ADD last_login_at timestamptz,
    ADD CHECK((login IS NULL) = (password_hash IS NULL));

CREATE TABLE auth_limits (
    bucket text PRIMARY KEY,
    attempts integer NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE INDEX auth_limits_expiry ON auth_limits(expires_at);

ALTER TABLE cashbook_entries ADD external_row_key text CHECK (btrim(external_row_key) <> ''),
    ADD CONSTRAINT cashbook_external_key UNIQUE(cashbook_id,external_row_key);

CREATE TABLE cashbook_import_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cashbook_id uuid NOT NULL REFERENCES cashbooks,
    source_file text NOT NULL,
    year integer NOT NULL CHECK(year BETWEEN 1 AND 9999),
    imported_rows integer NOT NULL CHECK(imported_rows >= 0),
    expected_closing_safe numeric(18,2) NOT NULL,
    actual_closing_safe numeric(18,2) NOT NULL,
    diff_rub numeric(18,2) GENERATED ALWAYS AS (actual_closing_safe-expected_closing_safe) STORED,
    imported_at timestamptz NOT NULL DEFAULT now(),
    actor_id uuid NOT NULL REFERENCES staff,
    monthly_checks jsonb NOT NULL CHECK(jsonb_array_length(monthly_checks)=12)
);
CREATE INDEX import_history ON cashbook_import_runs(cashbook_id,year,imported_at);
