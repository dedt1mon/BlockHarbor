# Safe Windows data removal

The helper only operates on the current user's standard LocalAppData
`BlockHarbor` directory after validating both registered installation paths.
There is no configurable data-root argument. Personal data is preserved by
default in the wizard and on every silent uninstall.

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
isolated temporary fixture. No test targets real user data.
