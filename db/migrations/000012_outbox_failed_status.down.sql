UPDATE outbox_events
SET status = 'pending',
    available_at = NOW(),
    locked_until = NULL
WHERE status = 'failed';

ALTER TABLE outbox_events
    DROP CONSTRAINT outbox_events_status_check;

ALTER TABLE outbox_events
    ADD CONSTRAINT outbox_events_status_check
    CHECK (status IN ('pending', 'processing', 'published'));
