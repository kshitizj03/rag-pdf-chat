ALTER TABLE usage_events
  DROP CONSTRAINT usage_events_kind_check,
  ADD CONSTRAINT usage_events_kind_check
    CHECK (kind IN ('visitor', 'upload', 'question', 'model_call', 'page'));
