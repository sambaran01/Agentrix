CREATE TABLE workflow_step_dependencies (
    workflow_run_id UUID NOT NULL,
    step_id UUID NOT NULL,
    depends_on_step_id UUID NOT NULL,
    PRIMARY KEY (workflow_run_id, step_id, depends_on_step_id),
    CONSTRAINT workflow_step_dependencies_no_self CHECK (step_id <> depends_on_step_id),
    CONSTRAINT workflow_step_dependencies_step_run_fk
        FOREIGN KEY (step_id, workflow_run_id)
        REFERENCES workflow_steps (id, workflow_run_id) ON DELETE RESTRICT,
    CONSTRAINT workflow_step_dependencies_prerequisite_run_fk
        FOREIGN KEY (depends_on_step_id, workflow_run_id)
        REFERENCES workflow_steps (id, workflow_run_id) ON DELETE RESTRICT
);

CREATE INDEX workflow_step_dependencies_prerequisite_idx
    ON workflow_step_dependencies (workflow_run_id, depends_on_step_id, step_id);

-- Preserve the serial execution order of workflows created before graph support.
WITH predecessors AS (
    SELECT workflow_run_id, id AS step_id,
           lag(id) OVER (PARTITION BY workflow_run_id ORDER BY ordinal) AS depends_on_step_id
    FROM workflow_steps
)
INSERT INTO workflow_step_dependencies (workflow_run_id, step_id, depends_on_step_id)
SELECT workflow_run_id, step_id, depends_on_step_id
FROM predecessors
WHERE depends_on_step_id IS NOT NULL;
