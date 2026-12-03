# Better than Adventure! 8.0.1

BlockHarbor imports the **official BTA 8.0.1 MultiMC/Prism instance** through
**Сборки → Загрузить сборку**, and starts the resulting separate profile through
the usual **Играть** action. Prism is not needed for this native launch path.

Download the `MultiMC/Prism Instance` under the manual methods on the
[official downloads page](https://www.betterthanadventure.net/downloads/):
[bta.v8.0.1.mmc.zip](https://downloads.betterthanadventure.net/bta-client/release/v8.0.1/bta.v8.0.1.mmc.zip).
The separate BTA updater archive is **not** this profile and is not supported.

## Exact supported composition

| Component | Pinned value |
| --- | --- |
| Better than Adventure! | 8.0.1 |
| Base Minecraft | Beta 1.7.3 |
| LWJGL | 3.3.3 |
| Java | Eclipse Temurin 17.0.19+10, x64 |
| Native platforms represented by the recipe | Windows x64; Linux x64 for isolated client verification |
| Official instance ZIP SHA-256 | `22fca951e22f9572e2e23437ce828bb67424f773eb913082e2e36aa917764236` |
| Official embedded BTA client SHA-256 | `66d1c754ce8521ad4631ef4a22f3c91373ea89cb03517da6779ce86a30d10eec` |

The checked catalogue is `launcher/bta_catalog.json`. It records the exact
official components and hashes, all 42 game library artifacts for the supported
platforms, the original Beta client, and the Java archives. The official Java
17.0.19 build is retained even when Adoptium publishes a newer Java 17 update;
changing the recipe requires another review and verification run.

## Import and launch boundaries

The archive is identified by its contents, including the three exact components
`net.minecraft`, `org.lwjgl`, and `custom.jarmod.bta`. It can have the official
root layout or one containing directory. Checks reject duplicate/aliased paths,
symlinks and Windows reparse entries, oversized records, unexpected payloads,
changed client bytes, and any component whose metadata differs from the reviewed
release. JSON whitespace and object-key order do not affect recognition.

The launcher does not interpret MultiMC. It compares the component descriptions
with its bundled recipe and uses reviewed constants for the main class, game
arguments, library URLs, and JVM arguments. `instance.cfg`, `pathmap.json`, icons,
custom Java paths, wrapper commands, pre-launch commands, and post-exit commands
are not installed or executed. A changed `instance.cfg` produces a warning in
the import preview. Unknown components are named in the rejection message.

The checked client is copied to the new profile at
`resources/blockharbor-bta/client.jar`. The mandatory import plan also downloads
the release's 271 unique sound files to `resources/minecraft/sounds`, using
pinned SHA-256 checksums. The original official index has 287 rows: 16 pairs
under `newsound/` and `sound/` map to identical destinations with identical
publisher MD5/size values and are represented once. Every retained file was
downloaded, checked against the publisher index, and then pinned by SHA-256.
The preview includes their download size and progress.

The receipt `.blockharbor-bta.json` binds
that profile to the reviewed recipe. While the profile is still unpublished,
the importer verifies its runtime libraries and Java, creates the private merged
client, and performs the existing final local scan. Failure or cancellation
leaves the profile list and every existing build unchanged. Verified shared
downloads can be reused on a later attempt.

The merged client preserves BTA's directory entries as well as file entries.
BTA resolves language and texture directories as classpath resources; dropping
directory entries causes missing translations and textures even when the files
remain present. The game JAR is constructed in BlockHarbor's private version
cache; the original Beta client and ordinary Minecraft installations are not
modified. Every preparation verifies the pinned client and libraries and repairs
generated launch metadata from the trusted recipe.

The initial release does not import arbitrary existing saves, additional mods,
extra patches, or custom MultiMC commands from a modified BTA archive. It also
does not imply support for other MultiMC, PolyMC, or Prism archives. Exporting
these special profiles requires a dedicated future portable format; current
generic export paths explain this restriction.

## Verification and remaining acceptance

`tests/test_bta.py` exercises archive recognition, component errors, launch-hook
handling, traversal/alias/reparse rejection, client hash checking, directory-safe
JAR overlays, native command construction, preparation before publication,
failure/cancellation rollback, unchanged original builds, cache redirection, and
repair of generated launch files. It also covers sound path aliases, mandatory
verified sound entries, and preserving existing options during repeated launch.
An initially empty runtime cache is exercised with the real `TransferManager`
and pinned Java extractor; only the external HTTP response is replaced by
deterministic fixture bytes. Destination containment and checksum validation
remain active for the base client, libraries, and Java archive.

The separate [cold runtime import report](testing/bta-cold-runtime-import-2026-12-03.json)
records 36 real official HTTPS downloads (83,835,807 bytes) into an absent game
cache. A second fresh import deliberately removed two sound cache objects,
including a source name with a space, and completed both real HTTPS downloads.
The other 269 sounds reused verified content cache. All 295 runtime files and
271 installed sounds matched the profile used by the native gameplay test.
This check fixed the runtime transfer manager's root without weakening path
containment. The earlier native probe had a populated runtime cache; its
original source hashes and observations remain unchanged.

Actual client acceptance is recorded separately in the Point 4 runtime report:
clean import, first launch, world creation, normal exit, relaunch, and reopening
the same world. A software-rendered Linux client run is separate from Windows
11 hardware, audio, Defender, and native packaging acceptance; passing one does
not assert that the others have been performed.

The original BTA client downloads its legacy sound resources from its own
service on first launch. BlockHarbor prepares that exact set before publishing
the profile, then creates a minimal new `options.txt` with
`downloadSoundfiles:false` to avoid the redundant Java-side download. This is
done only for a newly imported profile with no existing options file. Later
Play actions do not change the player's options or custom sound overrides.
Physical audio output remains part of Windows hardware acceptance; a null audio
device used in a headless test does not verify speaker/headphone playback.

## Primary sources

- [Official BTA downloads](https://www.betterthanadventure.net/downloads/)
- [Official installation guide](https://www.betterthanadventure.net/installation-guide/)
- [Official website source](https://github.com/Better-than-Adventure/bta-website-src)
- [Official release API source](https://github.com/Better-than-Adventure/bta-release-api)
- [Official sound resource index](https://api.betterthanadventure.net/MinecraftResources/)
- [Temurin 17.0.19+10](https://github.com/adoptium/temurin17-binaries/releases/tag/jdk-17.0.19%2B10)

Artifact provenance and verification details are recorded in
`docs/testing/bta-research-2026-12-03.json`.
