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
