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
