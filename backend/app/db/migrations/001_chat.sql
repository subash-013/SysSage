CREATE TABLE IF NOT EXISTS chat_sessions (
  id           TEXT PRIMARY KEY,              -- uuid4
  title        TEXT NOT NULL DEFAULT 'New chat',
  created_at   INTEGER NOT NULL,              -- epoch ms
  last_active  INTEGER NOT NULL,
  state_json   TEXT NOT NULL DEFAULT '{}'     -- SessionState
);
CREATE TABLE IF NOT EXISTS chat_messages (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id  TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
  role        TEXT NOT NULL CHECK (role IN ('user','assistant')),
  content     TEXT NOT NULL,
  ts          INTEGER NOT NULL,
  meta_json   TEXT                             -- {"window":{...},"topics":[...],"event_ids":[...]}
);
CREATE INDEX IF NOT EXISTS idx_msgs_session ON chat_messages(session_id, id);
CREATE INDEX IF NOT EXISTS idx_sessions_active ON chat_sessions(last_active DESC);
