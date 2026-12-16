CREATE TABLE development_presence (
  key_hash TEXT PRIMARY KEY NOT NULL CHECK(length(key_hash) = 64),
  expires_at INTEGER NOT NULL
) WITHOUT ROWID;
--> statement-breakpoint
CREATE INDEX development_presence_expiry ON development_presence(expires_at);
