SET LOCAL search_path = crm, public;

CREATE TABLE web_push_subscriptions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    staff_id uuid NOT NULL REFERENCES staff ON DELETE CASCADE,
    endpoint text NOT NULL UNIQUE CHECK(octet_length(endpoint) BETWEEN 1 AND 2048),
    p256dh text NOT NULL,
    auth text NOT NULL,
    user_agent text,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_sent_at timestamptz,
    failed_count integer NOT NULL DEFAULT 0 CHECK(failed_count>=0)
);
CREATE INDEX push_staff ON web_push_subscriptions(staff_id);

ALTER TABLE notifications
    ADD kind text NOT NULL DEFAULT 'general',
    ADD link_tab text,
    ADD entity_id uuid,
    ADD read_at timestamptz,
    ADD push_sent_at timestamptz;

-- Keep legacy role rows as history, materialize personal inboxes for current members once.
INSERT INTO notifications(staff_id,message,created_at)
SELECT r.staff_id,n.message,n.created_at FROM notifications n
JOIN staff_roles r ON r.role=n.role JOIN staff s ON s.id=r.staff_id WHERE s.active;
CREATE INDEX inbox_latest ON notifications(staff_id,created_at DESC,id DESC);
CREATE INDEX inbox_unread ON notifications(staff_id,created_at DESC,id DESC) WHERE read_at IS NULL;

-- Delivery retries are per device. Unsubscription also cancels outstanding jobs.
CREATE TABLE web_push_deliveries (
    notification_id uuid NOT NULL REFERENCES notifications ON DELETE CASCADE,
    subscription_id uuid NOT NULL REFERENCES web_push_subscriptions ON DELETE CASCADE,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    attempts int NOT NULL DEFAULT 0,
    PRIMARY KEY(notification_id,subscription_id)
);
CREATE INDEX push_due ON web_push_deliveries(next_attempt_at);
CREATE INDEX push_device ON web_push_deliveries(subscription_id);

CREATE FUNCTION forget_inactive_push() RETURNS trigger LANGUAGE plpgsql SET search_path=crm,pg_catalog AS $$
BEGIN
    DELETE FROM web_push_subscriptions WHERE staff_id=NEW.id;
    RETURN NEW;
END;
$$;
CREATE TRIGGER forget_push AFTER UPDATE OF active ON staff
FOR EACH ROW WHEN (OLD.active AND NOT NEW.active) EXECUTE FUNCTION forget_inactive_push();
