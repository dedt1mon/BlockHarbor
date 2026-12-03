# Datapacks: verified Minecraft and Paxi contracts

Checked on 2026-12-03 for the first BlockHarbor implementation. The supported
build-wide installer target is **Minecraft 1.21.1 + NeoForge**. This restriction
is a BlockHarbor rollout choice; Paxi's upstream release metadata also lists 1.21.

## Pinned dependencies

| Component | Modrinth project/version | Exact file | Bytes |
| --- | --- | --- | ---: |
| Paxi | `CU0PAyzb` / `CLZfFbCx` | `Paxi-1.21.1-NeoForge-5.1.3.jar` | 102980 |
| YUNG's API | `Ua7DFN59` / `2prKITKh` | `YungsApi-1.21.1-NeoForge-5.1.9.jar` | 413763 |

The official API responses and full downloaded JARs were checked. SHA-512:

```text
Paxi: ed6a33eb9a4ac6ce4dd0cd03a45aba6068536121ab89cd4040d8c53964d59a7a8ceaee2f3bae13a3df3813eaf8d4fc4f82883e28ac4577b53aa26b750a181699
YUNG: 7e3cf0b429e8a1c51dca094c2d8eabf12245bb42cbcd8b6e3e54959f931bef93201b81a08d200b417059aaa438e8eb445c3978a09568597bfb588199b7775967
```

Primary metadata and artifacts:

- [Paxi release](https://modrinth.com/mod/paxi/version/CLZfFbCx),
  [version API](https://api.modrinth.com/v2/version/CLZfFbCx),
  [JAR](https://cdn.modrinth.com/data/CU0PAyzb/versions/CLZfFbCx/Paxi-1.21.1-NeoForge-5.1.3.jar).
- [YUNG's API release](https://modrinth.com/mod/yungs-api/version/2prKITKh),
  [version API](https://api.modrinth.com/v2/version/2prKITKh),
  [JAR](https://cdn.modrinth.com/data/Ua7DFN59/versions/2prKITKh/YungsApi-1.21.1-NeoForge-5.1.9.jar).

Both JARs contain `META-INF/neoforge.mods.toml`, use `javafml` with
`loaderVersion="[4,)"`, and declare Minecraft `[1.21, 1.22)` and NeoForge
`[21.0.0,)`. Paxi's actual descriptor requires `yungsapi` version
`[1.21.1-NeoForge-5.1.4,)`. Modrinth's dependency entry only names the project;
the descriptor supplies the important minimum version. YUNG's API 5.1.9 has no
additional required mod dependency.

Installed detection must read bounded archive metadata and match `modId="paxi"`
or `modId="yungsapi"`, loader and version information. A filename containing
`paxi` is insufficient. Disabled JARs, duplicates, unreadable descriptors and
unknown versions must not be counted as a verified working provider. An
existing incompatible dependency must not be silently upgraded or replaced.

## Paxi storage and ordering

The source examined is the official `1.21.1` branch at commit
[`be73c0f6029f6c00829620e17660ef0deca6acc1`](https://github.com/YUNG-GANG/Paxi/tree/be73c0f6029f6c00829620e17660ef0deca6acc1).
Relevant implementation:

- [PaxiNeoForge](https://github.com/YUNG-GANG/Paxi/blob/be73c0f6029f6c00829620e17660ef0deca6acc1/NeoForge/src/main/java/com/yungnickyoung/minecraft/paxi/PaxiNeoForge.java)
  registers a repository source for every server-data pack discovery and uses
  the current game/config directory.
- [PaxiRepositorySource](https://github.com/YUNG-GANG/Paxi/blob/be73c0f6029f6c00829620e17660ef0deca6acc1/Common/src/main/java/com/yungnickyoung/minecraft/paxi/PaxiRepositorySource.java)
  discovers paths, reads the order file and marks packs required.
- [MixinPackRepositoryNeoForge](https://github.com/YUNG-GANG/Paxi/blob/be73c0f6029f6c00829620e17660ef0deca6acc1/NeoForge/src/main/java/com/yungnickyoung/minecraft/paxi/mixin/MixinPackRepositoryNeoForge.java)
  places explicitly ordered Paxi entries after the other selected packs.
- [ConfigModuleNeoForge](https://github.com/YUNG-GANG/Paxi/blob/be73c0f6029f6c00829620e17660ef0deca6acc1/NeoForge/src/main/java/com/yungnickyoung/minecraft/paxi/module/ConfigModuleNeoForge.java)
  and [ConfigGeneralNeoForge](https://github.com/YUNG-GANG/Paxi/blob/be73c0f6029f6c00829620e17660ef0deca6acc1/NeoForge/src/main/java/com/yungnickyoung/minecraft/paxi/config/ConfigGeneralNeoForge.java)
  define the root-datapack switch.

Paths relative to one Minecraft instance:

| Path | Meaning |
| --- | --- |
| `config/paxi/datapacks/` | Paxi's normal shared datapack directory |
| `config/paxi/datapack_load_order.json` | Optional explicit order |
| `datapacks/` | Also auto-loaded by Paxi 5.1.3, unless disabled in its config |
| `config/paxi-neoforge-1_21.toml` | NeoForge common configuration |

The order file is an **object**, not a bare array:

```json
{"loadOrder": ["base.zip", "override.zip"]}
```

Unlisted packs are still loaded. Every Paxi pack uses a required selection at the
top of the pack stack. The NeoForge mixin removes explicitly ordered entries
from their initial positions and appends them after all other packs in the
specified sequence. Later entries therefore have higher override priority for
the same resource. Unordered packs remain mixed with normal selected packs;
the launcher must not promise a universal world-versus-build priority.
Runtime evidence belongs in the separate acceptance report.

Paxi 5.1.3 resolves each explicit entry against the **game directory first**,
then its Paxi pack directory. The published description emphasizes relative
paths; the source also makes the first probe for simple basenames. Pack IDs are
the final basename, not the relative path. Two different paths with the same
basename can consequently collide. Importing or adding a pack requires checks
against the Paxi directory, enabled root datapacks, explicit paths and world
datapacks where relevant.

The TOML switch is:

```toml
[General]
"Load from base 'datapacks' directory" = true
```

Its default is true. Imported configuration and load-order bytes must be
preserved. A corrupt or unsupported order/configuration document is a reason
to report uncertainty, not a reason to rewrite it. Explicit entries outside
the instance must never authorize a launcher write outside the instance.

Paxi accepts files ending in lowercase `.zip` and directories containing a
root `pack.mcmeta`. Renaming a directory inside a scanned location does **not**
disable it. For a regular managed ZIP, renaming it to `.zip.disabled` is
sufficient: explicitly referenced files pass the same `PACK_FILTER` as
automatic discovery, so a regular `.zip.disabled` file is skipped even when
named in `loadOrder`. The launcher does not rename imported pack directories;
those remain read-only. Leaving an explicit order entry for a disabled or
removed file makes Paxi skip the missing file and log it; do not silently
remove or reorder author configuration.

These repository hooks apply when loading existing worlds as well as creating
new worlds. They do not copy packs to saves. The scope follows Minecraft's
game/config directory, so independent BlockHarbor instance paths provide the
intended build boundary.

## Minecraft compatibility metadata

The selected map is explicit release IDs. Do not infer support for arbitrary
snapshots, future versions, or invented intermediate versions.

| Minecraft release(s) | Data pack format |
| --- | --- |
| 1.13–1.14.4 | 4 |
| 1.15–1.16.1 | 5 |
| 1.16.2–1.16.5 | 6 |
| 1.17–1.17.1 | 7 |
| 1.18–1.18.1 | 8 |
| 1.18.2 | 9 |
| 1.19–1.19.3 | 10 |
| 1.19.4 | 12 |
| 1.20–1.20.1 | 15 |
| 1.20.2 | 18 |
| 1.20.3–1.20.4 | 26 |
| 1.20.5–1.20.6 | 41 |
| 1.21–1.21.1 | 48 |
| 1.21.2–1.21.3 | 57 |
| 1.21.4 | 61 |
| 1.21.5 | 71 |
| 1.21.6 | 80 |
| 1.21.7–1.21.8 | 81 |
| 1.21.9–1.21.10 | 88.0 |
| 1.21.11 | 94.1 |

The data values for the major boundaries and hotfix releases were read from
`version.json` in the official Mojang client JARs; 1.13 uses its built-in
`pack.mcmeta` because that JAR predates `version.json`. The source URLs,
official metadata checksums and inspected versions are recorded in
`testing/datapacks-research-2026-12-03.json`. The range reads do not constitute a
full client-JAR checksum verification. Resource pack numbers differ: for
example 1.19.3 uses resource format 12 but **data format 10**.

Primary release notes corroborate the newer boundaries:
[1.20.2](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-20-2),
[1.20.5](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-20-5),
[1.21](https://feedback.minecraft.net/hc/en-us/articles/27547857163917-Minecraft-Java-Edition-1-21-Tricky-Trials),
[1.21.2](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-21-2),
[1.21.4](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-21-4),
[1.21.5](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-21-5),
[1.21.6](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-21-6),
[1.21.7](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-21-7),
[1.21.9](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-21-9),
[1.21.11](https://www.minecraft.net/en-us/article/minecraft-java-edition-1-21-11).

Compatibility rules:

`pack.description` is required in 1.21.1. The official mapped server's
`PackMetadataSection` codec uses `ComponentSerialization.CODEC.fieldOf` for
that field, not an optional field. A correct format number alone cannot make
missing or invalid component metadata a usable pack.

1. Before 1.20.2, use `pack_format` alone. These games ignore
   `supported_formats`; do not accept a range they cannot read.
2. From 1.20.2 through 1.21.8, `pack_format` remains required. Optional
   `supported_formats` is one integer, a two-integer inclusive range, or an
   object with `min_inclusive`/`max_inclusive`. The declared range must contain
   `pack_format`. Absent `supported_formats`, use the single format.
3. Starting with 1.21.9, `min_format` and `max_format` express major/minor
   bounds. An integer or one-element list for a minimum means minor zero; for
   a maximum it includes all minors (`2147483647`). Two-element lists specify
   both components. A pack declaring support below data format 82 also needs
   legacy `pack_format` and `supported_formats`; otherwise `supported_formats`
   is prohibited. Do not round 94.1 down to 94.0.
4. Older targets still need their own legacy fields even if modern min/max
   fields claim a broad range. Malformed, inconsistent, unknown or ambiguous
   metadata must not be shown as confirmed compatibility.

The comparison checks the author's declaration, not every command, registry,
mod dependency, or world-generation consequence. Datapacks can execute game
commands and persist state. Removing a ZIP cannot promise to undo generated
chunks, saved entities, storage or registry dependencies. Backups and a real
world-load check remain necessary.

A world ZIP's presence is also separate from Minecraft's saved selected-pack
state. If the player disables a world pack in-game, putting its file back is
not permission to rewrite `level.dat` or force-enable it. The world manager
labels the file as installed; it does not infer the game's enabled selection
from its extension. Paxi's required global packs have a different selection
contract.

## Acceptance boundary

Use disposable instances and worlds. Check the game-observed pack list and a
small function with an observable marker, rather than file placement alone.
Cover one-world isolation, both existing worlds plus a new world for the
build scope, a second independent build, and world/build conflicts under
both unordered and explicitly ordered loading. Preserve a byte snapshot of
the author's order file. Backup/restore, API consent and malformed archives
are additionally checked by launcher tests.

The optional server harness requires a flag confirming acceptance of the
standard [Minecraft EULA](https://www.minecraft.net/en-us/eula) for local QA.
It binds to loopback, creates its own world folders, and distributes neither
the game server nor modified game binaries. It uses the production
`DatapackService` for placement and consent, `BuildCare` for backups and
restoration, and the actual server for function/pack-list observations.
Official mod files are supplied from a digest-verified local cache; the normal
production digest and mod metadata checks are still executed.

The recorded [runtime check](testing/datapacks-runtime-2026-12-03.json) passed
eleven primary server cases. Both initial worlds existed before changes;
world-only installation initially had no Paxi or YUNG's API installed. Missing
provider consent was enforced before writes, then the verified official mods
were installed through the service. Seventeen files in the backed-up world
were restored byte-for-byte before loading it again. In this specific
unordered fixture the global resource overrode the world's resource; an
explicitly ordered final pack won, and disabling it exposed the preceding
ordered pack without changing the author's JSON.

Two later focused server observations confirmed that Minecraft's in-game
disabled choice survives the launcher's file disable/enable cycle. The
original eleven-case source hashes and the later fresh-import service hash
are recorded separately. The latter checks used the final input-validation
and wording changes; the report does not relabel the earlier run as a full
rerun of that revision. These are Linux dedicated-server observations, not
native Windows launcher or graphical Minecraft acceptance.
