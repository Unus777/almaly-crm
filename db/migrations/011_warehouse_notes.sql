-- Warehouse return/cancel states + strictly private per-employee personal notes.
SET LOCAL lock_timeout = '4s';

ALTER TABLE crm.warehouse_jobs DROP CONSTRAINT IF EXISTS warehouse_jobs_state_check;
ALTER TABLE crm.warehouse_jobs
    ADD CONSTRAINT warehouse_jobs_state_check
    CHECK (state IN ('new','accepted','picking','packed','shipped','issue','cancelled','returned'));

CREATE TABLE IF NOT EXISTS crm.user_notes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    staff_id uuid NOT NULL REFERENCES crm.staff(id) ON DELETE CASCADE,
    title text NOT NULL DEFAULT '' CHECK (char_length(title) <= 200),
    body text NOT NULL CHECK (char_length(body) BETWEEN 1 AND 8000),
    pinned boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS user_notes_owner ON crm.user_notes(staff_id, pinned DESC, updated_at DESC, id DESC);
