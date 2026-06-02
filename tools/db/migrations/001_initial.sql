-- Initial SQLite schema for Thesis Format Tool.
-- Keep this file idempotent where practical.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    checksum TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0 CHECK (progress >= 0 AND progress <= 100),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    template_path TEXT,
    thesis_path TEXT,
    output_dir TEXT,
    error_message TEXT
);

CREATE TABLE IF NOT EXISTS documents (
    document_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_hash TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_documents_task_id ON documents(task_id);
CREATE INDEX IF NOT EXISTS idx_documents_file_hash ON documents(file_hash);

CREATE TABLE IF NOT EXISTS template_profiles (
    profile_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    template_document_id TEXT,
    profile_json_path TEXT NOT NULL,
    template_hash TEXT,
    summary_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE,
    FOREIGN KEY (template_document_id) REFERENCES documents(document_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_template_profiles_task_id ON template_profiles(task_id);
CREATE INDEX IF NOT EXISTS idx_template_profiles_hash ON template_profiles(template_hash);

CREATE TABLE IF NOT EXISTS thesis_structures (
    structure_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    thesis_document_id TEXT,
    structure_json_path TEXT NOT NULL,
    summary_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE,
    FOREIGN KEY (thesis_document_id) REFERENCES documents(document_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_thesis_structures_task_id ON thesis_structures(task_id);

CREATE TABLE IF NOT EXISTS positions (
    position_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    object_type TEXT NOT NULL,
    paragraph_index INTEGER,
    section_index INTEGER,
    text_preview TEXT,
    full_text_hash TEXT,
    detected_role TEXT,
    style_id TEXT,
    risk_level TEXT,
    modifiable_fields_json TEXT,
    user_location_label TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, position_id),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_positions_task_id ON positions(task_id);
CREATE INDEX IF NOT EXISTS idx_positions_object_type ON positions(object_type);
CREATE INDEX IF NOT EXISTS idx_positions_role ON positions(detected_role);

CREATE TABLE IF NOT EXISTS agent_runs (
    run_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    node_name TEXT NOT NULL,
    input_summary TEXT,
    output_summary TEXT,
    status TEXT NOT NULL,
    error_message TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_agent_runs_task_id ON agent_runs(task_id);
CREATE INDEX IF NOT EXISTS idx_agent_runs_thread_id ON agent_runs(thread_id);

CREATE TABLE IF NOT EXISTS review_items (
    review_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    position_id TEXT,
    issue TEXT NOT NULL,
    suggested_action_json TEXT,
    user_decision TEXT,
    final_action_json TEXT,
    decided_at TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_review_items_task_id ON review_items(task_id);
CREATE INDEX IF NOT EXISTS idx_review_items_position ON review_items(task_id, position_id);

CREATE TABLE IF NOT EXISTS patches (
    action_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    position_id TEXT,
    operation TEXT NOT NULL,
    field TEXT,
    before_json TEXT,
    after_json TEXT,
    source TEXT,
    review_status TEXT NOT NULL,
    apply_status TEXT NOT NULL,
    error_message TEXT,
    created_at TEXT NOT NULL,
    applied_at TEXT,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_patches_task_id ON patches(task_id);
CREATE INDEX IF NOT EXISTS idx_patches_position ON patches(task_id, position_id);
CREATE INDEX IF NOT EXISTS idx_patches_apply_status ON patches(apply_status);

CREATE TABLE IF NOT EXISTS reports (
    report_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    report_json_path TEXT,
    report_html_path TEXT,
    summary_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_reports_task_id ON reports(task_id);

CREATE TABLE IF NOT EXISTS templates (
    template_id TEXT PRIMARY KEY,
    template_name TEXT NOT NULL,
    file_path TEXT NOT NULL,
    file_hash TEXT,
    profile_id TEXT,
    last_used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_templates_hash ON templates(file_hash);

CREATE TABLE IF NOT EXISTS diagnostics (
    diagnostic_id TEXT PRIMARY KEY,
    task_id TEXT,
    file_path TEXT NOT NULL,
    redacted INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_diagnostics_task_id ON diagnostics(task_id);
