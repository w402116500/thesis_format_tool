-- Position-specific edit request / plan / run history.

CREATE TABLE IF NOT EXISTS position_edit_requests (
    edit_request_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    position_id TEXT NOT NULL,
    user_intent TEXT NOT NULL,
    status TEXT NOT NULL,
    context_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE,
    FOREIGN KEY (task_id, position_id) REFERENCES positions(task_id, position_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_position_edit_requests_task_id ON position_edit_requests(task_id);
CREATE INDEX IF NOT EXISTS idx_position_edit_requests_position ON position_edit_requests(task_id, position_id);
CREATE INDEX IF NOT EXISTS idx_position_edit_requests_status ON position_edit_requests(status);

CREATE TABLE IF NOT EXISTS position_edit_plans (
    edit_plan_id TEXT PRIMARY KEY,
    edit_request_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    position_id TEXT NOT NULL,
    plan_json_path TEXT NOT NULL,
    status TEXT NOT NULL,
    operation_count INTEGER NOT NULL DEFAULT 0,
    requires_review INTEGER NOT NULL DEFAULT 1,
    summary_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (edit_request_id) REFERENCES position_edit_requests(edit_request_id) ON DELETE CASCADE,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE,
    FOREIGN KEY (task_id, position_id) REFERENCES positions(task_id, position_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_position_edit_plans_request ON position_edit_plans(edit_request_id);
CREATE INDEX IF NOT EXISTS idx_position_edit_plans_task_id ON position_edit_plans(task_id);
CREATE INDEX IF NOT EXISTS idx_position_edit_plans_status ON position_edit_plans(status);

CREATE TABLE IF NOT EXISTS position_edit_runs (
    edit_run_id TEXT PRIMARY KEY,
    edit_plan_id TEXT NOT NULL,
    edit_request_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    position_id TEXT NOT NULL,
    status TEXT NOT NULL,
    input_docx_path TEXT,
    output_docx_path TEXT,
    apply_result_json_path TEXT,
    pdf_gate_result_json_path TEXT,
    visual_review_json_path TEXT,
    summary_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (edit_plan_id) REFERENCES position_edit_plans(edit_plan_id) ON DELETE CASCADE,
    FOREIGN KEY (edit_request_id) REFERENCES position_edit_requests(edit_request_id) ON DELETE CASCADE,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE,
    FOREIGN KEY (task_id, position_id) REFERENCES positions(task_id, position_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_position_edit_runs_plan ON position_edit_runs(edit_plan_id);
CREATE INDEX IF NOT EXISTS idx_position_edit_runs_task_id ON position_edit_runs(task_id);
CREATE INDEX IF NOT EXISTS idx_position_edit_runs_status ON position_edit_runs(status);
