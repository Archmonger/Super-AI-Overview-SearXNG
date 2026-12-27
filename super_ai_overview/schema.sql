CREATE TABLE IF NOT EXISTS super_ai_overview (
    key          TEXT PRIMARY KEY,
    answer       TEXT    NOT NULL,
    created_at   REAL    NOT NULL,
    accessed_at  REAL    NOT NULL DEFAULT 0,
    hits         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_super_ai_overview_created ON super_ai_overview (created_at);
CREATE INDEX IF NOT EXISTS ix_super_ai_overview_recent
    ON super_ai_overview ((COALESCE(NULLIF(accessed_at, 0), created_at)));
