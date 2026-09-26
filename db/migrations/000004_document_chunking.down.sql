DROP TABLE IF EXISTS document_chunks;
ALTER TABLE tasks DROP CONSTRAINT IF EXISTS tasks_document_task_type_unique;
ALTER TABLE outbox_events DROP CONSTRAINT IF EXISTS outbox_events_event_type_check;
ALTER TABLE outbox_events ADD CONSTRAINT outbox_events_event_type_check CHECK (event_type = 'document.process');
