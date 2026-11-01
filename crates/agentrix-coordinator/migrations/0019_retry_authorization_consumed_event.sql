ALTER TABLE workflow_inference_events
    DROP CONSTRAINT workflow_inference_events_event_type_check;

ALTER TABLE workflow_inference_events
    ADD CONSTRAINT workflow_inference_events_event_type_check
    CHECK (
        event_type IN (
            'prepared',
            'dispatch_reserved',
            'dispatched',
            'succeeded',
            'failed_confirmed',
            'outcome_unknown',
            'cancelled_before_dispatch',
            'recovery_authorized',
            'retry_authorization_consumed'
        )
    );
