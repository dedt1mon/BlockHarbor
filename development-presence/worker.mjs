// Test-only Development counter. No accounts, world metadata or file transfers.
const lease = 75;
const response = (status, body = {}) => Response.json(body, {
  status, headers: {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
});

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.search || !["/v1/online", "/v1/leave"].includes(url.pathname)) return response(404);
    if (request.method !== "POST") return response(405);
    if (request.headers.get("origin") || request.headers.get("content-type") !== "text/plain"
        || request.headers.get("content-length") !== "48") return response(400);
    const token = await request.text();
    if (!/^[0-9a-f]{48}$/.test(token)) return response(400);
    const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token));
    const key = Array.from(new Uint8Array(hash), x => x.toString(16).padStart(2, "0")).join("");
    // Only server time determines expiry. Batch cleanup and a bounded upsert
    // atomically with the count so duplicate windows never increment it twice.
    const db = env.DB;
    const leave = url.pathname === "/v1/leave";
    try {
      const result = await db.batch([
        db.prepare("DELETE FROM development_presence WHERE expires_at <= unixepoch()"),
        leave
          ? db.prepare("DELETE FROM development_presence WHERE key_hash=?").bind(key)
          : db.prepare(`INSERT INTO development_presence (key_hash,expires_at)
              SELECT ?, unixepoch()+? WHERE EXISTS (SELECT 1 FROM development_presence WHERE key_hash=?)
              OR (SELECT count(*) FROM development_presence)<2000
              ON CONFLICT(key_hash) DO UPDATE SET expires_at=excluded.expires_at`).bind(key, lease, key),
        db.prepare("SELECT count(*) AS total FROM development_presence WHERE expires_at > unixepoch()")
      ]);
      const count = result[2].results[0].total;
      if (!leave && !result[1].meta.changes) return response(429);
      if (!Number.isSafeInteger(count) || count < 0) return response(503);
      return response(200, {count});
    } catch {
      return response(503);
    }
  }
};
