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
    metadata_json TEXT,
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

-- Template-First Rebuild compatible storage.

CREATE TABLE IF NOT EXISTS content_blocks (
    block_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    source_document_id TEXT,
    source_position_id TEXT,
    block_type TEXT NOT NULL,
    role TEXT NOT NULL,
    block_order INTEGER NOT NULL,
    text_preview TEXT,
    text_hash TEXT,
    style_id TEXT,
    risk_level TEXT,
    requires_review INTEGER NOT NULL DEFAULT 0,
    artifact_json_path TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, block_id),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE,
    FOREIGN KEY (source_document_id) REFERENCES documents(document_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_content_blocks_task_id ON content_blocks(task_id);
CREATE INDEX IF NOT EXISTS idx_content_blocks_type ON content_blocks(block_type);
CREATE INDEX IF NOT EXISTS idx_content_blocks_role ON content_blocks(role);

CREATE TABLE IF NOT EXISTS template_slots (
    slot_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    template_document_id TEXT,
    slot_type TEXT NOT NULL,
    slot_order INTEGER NOT NULL,
    label TEXT NOT NULL,
    target_style_id TEXT,
    section_index INTEGER,
    anchor_position_id TEXT,
    accepted_block_types_json TEXT,
    preserves_template_structure INTEGER NOT NULL DEFAULT 1,
    required INTEGER NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 0.7,
    artifact_json_path TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (task_id, slot_id),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE,
    FOREIGN KEY (template_document_id) REFERENCES documents(document_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_template_slots_task_id ON template_slots(task_id);
CREATE INDEX IF NOT EXISTS idx_template_slots_type ON template_slots(slot_type);

CREATE TABLE IF NOT EXISTS migration_plans (
    plan_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    source_document_id TEXT,
    template_document_id TEXT,
    plan_json_path TEXT NOT NULL,
    content_blocks_json_path TEXT,
    template_slots_json_path TEXT,
    status TEXT NOT NULL,
    action_count INTEGER NOT NULL DEFAULT 0,
    review_required_count INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE,
    FOREIGN KEY (source_document_id) REFERENCES documents(document_id) ON DELETE SET NULL,
    FOREIGN KEY (template_document_id) REFERENCES documents(document_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_migration_plans_task_id ON migration_plans(task_id);
CREATE INDEX IF NOT EXISTS idx_migration_plans_status ON migration_plans(status);

CREATE TABLE IF NOT EXISTS rebuild_runs (
    rebuild_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    migration_plan_id TEXT,
    rebuild_result_json_path TEXT NOT NULL,
    status TEXT NOT NULL,
    deliverable INTEGER NOT NULL DEFAULT 0,
    formatted_docx_path TEXT,
    formatted_pdf_path TEXT,
    step_count INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE,
    FOREIGN KEY (migration_plan_id) REFERENCES migration_plans(plan_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_rebuild_runs_task_id ON rebuild_runs(task_id);
CREATE INDEX IF NOT EXISTS idx_rebuild_runs_status ON rebuild_runs(status);

CREATE TABLE IF NOT EXISTS provider_capabilities (
    provider_id TEXT PRIMARY KEY,
    task_id TEXT,
    provider_name TEXT NOT NULL,
    model_name TEXT,
    capability_json TEXT NOT NULL,
    status TEXT NOT NULL,
    error_message TEXT,
    checked_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_provider_capabilities_task_id ON provider_capabilities(task_id);
CREATE INDEX IF NOT EXISTS idx_provider_capabilities_name ON provider_capabilities(provider_name);

-- Visual QA run storage for Template-First PDF/screenshot review.

CREATE TABLE IF NOT EXISTS visual_review_runs (
    visual_review_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    provider_name TEXT NOT NULL,
    model_name TEXT,
    pdf_visual_review_json_path TEXT NOT NULL,
    source_pdf_path TEXT,
    status TEXT NOT NULL,
    item_count INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_visual_review_runs_task_id ON visual_review_runs(task_id);
CREATE INDEX IF NOT EXISTS idx_visual_review_runs_status ON visual_review_runs(status);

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
