# Safe Windows data removal

The helper only operates on the current user's standard LocalAppData
directory for its compiled product: `BlockHarbor` for stable builds and
`BlockHarbor-Dev` for development builds. It validates both product-specific
registered installation paths before removal.
There is no configurable data-root argument. Personal data is preserved by
default in the wizard and on every silent uninstall.

The installer builder stages this dependency-free Go package and generates
fixed identity constants from `launcher/product.py`. It does not edit the
checkout to switch profiles. The portable's embedded identity must match the
requested installer profile before either helper or installer is built.

The separate `--check-install-target --install-dir` mode is read-only and runs
before installation or application removal. It rejects overlap with the other
product's default data/install folders or registered install locations,
resolves existing ancestors and junctions, and classifies an existing portable
from bounded ZIP metadata without executing it. Historical packages without
metadata count as stable. A corrupt or ambiguous unregistered executable
fails closed. Repair or removal of a corrupt registered executable requires
both of the current product's registry paths to match its canonical directory
after every other-product boundary check; valid foreign metadata is always
rejected. Development also refuses a redirected or non-directory data root
before NSIS can seed language or privacy preferences. This mode does not show
a helper dialog, so a rejected silent setup returns an error rather than
waiting for an invisible modal window.

## Shared-skin full removal (2.6.29)

Explicit full removal also clears the current Windows user's generic
`BlockHarbor/SharedSkin/v1/<origin-sha256>/<nickname>` credentials for stable
builds, or `BlockHarbor-Dev/SharedSkin/v1/<origin-sha256>/<nickname>` for
development builds. The other product's keys are excluded. App-only
and silent uninstall, and cancellation before cleanup starts, preserve them.
No credential or HTTP operation runs before registration/path validation,
directory and EXE pins, bootstrap/session/legacy/game guards, and publication
of the helper's own uninstall gate. A reparse point at the data root aborts
full removal without following the target or touching credentials. A missing
data root is recreated only at the fixed standard path to take the same
barriers, then removed during successful cleanup.

Before clearing local keys, the helper attempts authenticated `DELETE` against
the fixed official HTTPS skin origin. Redirects are refused. Only validated
keys from matching local credentials and completed SQLite snapshots are sent,
with an eight-second shared network deadline and a three-second request limit.
An unknown origin is cleared locally without contacting that origin or sending
its key to the official service. A nickname alone never authorizes removal.

Database reading loads `winsqlite3.dll` from System32 and uses UTF-8 file URIs
with `mode=ro&immutable=1`. Parent and leaf identities remain pinned; regular
bounded files with no journal/WAL/SHM are required. The helper never follows a
rollback junction, repairs a database, or creates SQLite sidecars. It reads
the main database and at most 24 backup snapshots, with a shared two-second
SQLite progress deadline and bounded rows/field sizes. Go pointer conversions
for SQLite open/prepare stay directly in `syscall.SyscallN` to retain the
compiler's pointer lifetime guarantees.

Windows DOS 8.3 aliases are expanded for the database path comparison while
the original file handle stays pinned. This only reconciles short and long
names; it never resolves a junction on the expected side or replaces the
subsequent volume/file identity check.

Remote failure does not prevent requested local deletion. Exit `0` means
local cleanup completed and every discovered remote removal was confirmed;
exit `3` means local cleanup completed but remote removal was not fully
confirmed. NSIS accepts `3`, removes the application, and explains on the finish
page that the shared record may remain. Lost keys, unknown origins, unreadable
snapshots and connectivity failures cannot be presented as a released nickname.
A local credential or file error returns `2`, stops further application and
registration removal, and reports any work already completed. No other Windows
credential namespace, Microsoft account or Steam account is deleted.

## Why the old gate publication failed

The reported `renameat launcher-sessions/uninstall-*.tmp -> update.json`
sharing violation was caused by the helper's own directory pin. Windows opens
a rename destination directory with `FILE_ADD_FILE`; the retained pin
intentionally denies write/delete sharing. Retrying the rename or asking the
user to close an already-closed launcher could not resolve this conflict.

Publication now keeps all directory pins unchanged. With bootstrap's log,
operations, registry, and legacy owner barriers held, the helper rechecks and
removes only a proven stale update gate, then creates a new `update.json` with
`CREATE_NEW`. Its parent cannot be redirected; an existing leaf cannot be
followed as a link. The complete JSON is written and flushed before any
personal data is removed. A write failure deletes that exact open file handle
and returns an error while all personal data remains intact.

The gate contains the helper's PID **and process birth time**, so it remains a
launch barrier while the remaining locks are removed. Live or malformed
updater/session records still stop cleanup. A later failure removes only our
own gate before releasing the other barriers; no unrelated process is killed.

This is serialization under existing launch locks, not a relaxation of the
directory pin or a retry around an unsafe path operation. Relevant Windows
contracts are [Set File Information Processing](https://learn.microsoft.com/windows-hardware/drivers/ifs/set-file-information-processing)
and [FILE_RENAME_INFORMATION](https://learn.microsoft.com/windows-hardware/drivers/ddi/ntifs/ns-ntifs-_file_rename_information).

## Regression checks

Portable tests exercise record parsing, identity checks, retained coordination
paths, and link-safe tree removal. Windows tests also cover native directory
pins, a live launcher byte lock, stale/live/malformed update gates, a failed
partial gate write followed by a successful retry, release of the bootstrap
barrier after an aborted removal, and a complete cleanup/teardown of an
isolated temporary fixture. Shared-skin tests cover namespace and origin
boundaries, fixed-origin requests with redirects refused, the common deadline,
offline local cleanup, and rejection before any identity operation when a
barrier is absent. Native tests use unique credential fixtures to verify actual
WinCred round trips and replacement protection, plus read-only SQLite with
Cyrillic paths, sidecar rejection, rollback junctions, missing roots and root
creation races. No test targets real user data. Run `go test ./...` in this
directory on Windows for the native cases; a portable run does not establish
WinCred, SQLite ABI or actual NSIS behavior.
