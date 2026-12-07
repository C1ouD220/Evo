-- 002 is reserved for the nickname migration in the shared account Worker.
ALTER TABLE sessions ADD COLUMN scope TEXT NOT NULL DEFAULT 'desktop';

CREATE TABLE IF NOT EXISTS match_sync (
  revision INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  device TEXT NOT NULL,
  match_id INTEGER NOT NULL,
  generation INTEGER NOT NULL,
  record TEXT,
  UNIQUE (account_id, device, match_id)
);
CREATE INDEX IF NOT EXISTS match_sync_read ON match_sync (account_id, revision);
