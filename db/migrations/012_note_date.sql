-- T-21: optional calendar date for private personal notes.
SET LOCAL lock_timeout = '4s';

ALTER TABLE crm.user_notes ADD COLUMN IF NOT EXISTS note_date date;
