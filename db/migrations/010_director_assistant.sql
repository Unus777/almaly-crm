-- The title travels with the director grant. Replacing the grant clears it.
SET LOCAL lock_timeout = '4s';
ALTER TABLE crm.staff_roles
    ADD COLUMN director_assistant boolean NOT NULL DEFAULT false,
    ADD CONSTRAINT assistant_requires_director CHECK (NOT director_assistant OR role = 'director');
