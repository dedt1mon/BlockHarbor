# Offline components

These files are consecutive 2 MiB slices of the deduplicated component cache
built by tools/build_builtin_pack.py. The last slice may be shorter.
The Windows builder reassembles them, checks the complete SHA-256 and verifies
every release against the launcher catalog before including the cache.
For reproducible maintenance, run the pack builder on the catalog's original
publisher JARs, check every updated pin and license, then split the resulting
bundled/e4steam/builtins-v1.bin into indexed parts starting at 000.
See THIRD_PARTY.md and bundled/e4steam/licenses.
