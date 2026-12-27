-- Optional task period start; due_at stays the period end.
ALTER TABLE crm.tasks ADD COLUMN IF NOT EXISTS starts_at timestamptz;
