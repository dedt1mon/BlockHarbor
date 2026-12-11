# Genuine selected Paxi ZIP consumer proof

`tools/verify_execution_datapack_consumer.py` runs the production datapack agent
against the accepted Paxi 5.1.3, YUNG's API 5.1.9, Minecraft 1.21.1 and NeoForge
21.1.267 inputs. It does not start the Minecraft client or server.

## Genuine executable inputs

The verifier authenticates the unchanged official NeoForge installer against
`launcher/neoforge_bundle.json`. It obtains the official Minecraft client and
mappings through the exact Mojang metadata already pinned in
`launcher/execution_mod_libraries.json`. The installer's normal offline client
processors run in a fresh temporary directory: MCP data extraction, mappings
merge, JAR splitting, AutoRenamingTool and BinaryPatcher. The generated Minecraft
JARs are temporary acceptance inputs, not distributable application files.

The fixture uses the real SecureJarHandler 3.0.8 `ModuleClassLoader`, the actual
processed Minecraft union in its normal SRG/extra/patched order, and the original
Paxi, YUNG's API, NeoForge and supporting runtime JARs. The verifier checks nine
original consumer class entries against reviewed SHA-256 values before running
the fixture. No owned Minecraft class, replacement method body or Unsafe-created
receiver supplies positive consumer behavior.

The fixture defines controlled module metadata for the genuine `paxi`,
`yungsapi`, `neoforge` and `minecraft` JARs. It calls the real Paxi constructor and
reflectively invokes the real private `createPackResourcesSupplier(Path)`
method. The production agent rewrites that exact method. Both `openPrimary` and
`openFull` execute real Minecraft resource implementations; the latter uses an
owned metadata value with an empty overlay list. Every selected read obtains the
data member through `getResource(SERVER_DATA, ResourceLocation)`, invokes the
actual `IoSupplier.get()`, and consumes the resulting stream. Reading only
`pack.mcmeta` cannot satisfy the fixture.

## Required behavior

Two JVMs receive separate selected ZIP copies with different markers. Each reads
its own marker seven times. The checks include reopening the same supplier and
creating new suppliers after the original ZIP is replaced and then deleted.
Two real Python launch helpers exit before these delayed reads. The fixture
also checks that an unselected Paxi ZIP and a root `datapacks` ZIP continue to
read their original bytes, and that calling the bridge directly cannot
impersonate the genuine Paxi factory.

Four failure cases must exit with the production refusal code 88 before a
consumer result exists: a corrupted private ZIP, genuine pinned Paxi bytes
loaded from an unselected foreign path, genuine Paxi loaded under the wrong
module name, and duplicate agent startup. On Windows, while each JVM is alive,
attempts to write, rename, delete and replace its private ZIP must fail. Windows
executes the complete pinned Mojang Java image restored by the existing runtime
gate; Linux runs the supplied JDK and makes no POSIX write-exclusion claim.

## Scope of the evidence

The descriptor, private copies, module metadata and helper processes are owned
acceptance fixtures. This tool does not exercise production snapshot capture or
the launcher's process-lease journal; its report records
`productionCaptureExercised=false`, `processLeaseExercised=false`, and
`manualDescriptorFixture=true`. Production capture, revision and lease binding
have separate Python contracts. The two helpers really exit, but this fact does
not establish a complete launcher-close workflow.

The fixture does not call `PaxiRepositorySource.loadPacks`, bootstrap Mixins,
dispatch `AddPackFindersEvent`, discover or enable packs, resolve effective pack
ordering, or open a world. Supplying `SERVER_DATA` to Minecraft's resource API
does not attest that Paxi's source was registered for that event in a live game.
No EULA file or acceptance is created. The runtime adapter supplies no member-read
receipt; its route counters describe path substitution only. The external
fixture's actual member reads do not change snapshot completeness, sharing or
world-compatibility claims.

Run the mandatory consumer gate with a full JDK 21:

```text
python tools/verify_execution_datapack_consumer.py --output artifacts/execution-datapack-consumer/report.json
```

The JSON report and adjacent logs are the deliverables. Missing artifacts,
unexpected class bytes, unobserved positive cases and failed negative cases are
failures, never successful skips. The exact expected consumer result fields are
validated before the report can pass.
