# Development online count

This is an isolated Development prototype. The stable catalog and skin registry do not host it.
The desktop client has a build-time hostname in `launcher/online.py`. An empty hostname keeps all
presence traffic off and shows the count of local Development windows, explicitly labelled as local.
A configured installation sends a random 24-byte token encoded as lowercase hex over HTTPS.
Windows sharing one launcher data directory use one short-lived code. No game profile or hardware
ID is sent. Like any web service the host processes the network address for transport.

The worker uses a separate D1 binding called DB and the ordered schema in drizzle. It stores only
the digest of that token and its server-side expiry. A POST to /v1/online refreshes the lease for
75 seconds. A POST to /v1/leave ends it. Both return a count only. Expired records no longer count
and are removed on the next request. Desktop requests run off the UI thread every 25 seconds.
A stale response shows a dash. The count represents recent sessions and is not authenticated
or suitable for analytics, billing or abuse-sensitive decisions.

Run the isolated SQLite tests with `node --test development-presence/worker.test.mjs` on Node 24.
