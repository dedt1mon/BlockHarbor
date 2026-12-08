# Owned NeoForge mod-route acceptance fixtures

Run `python -u tools/smoke_execution_mods.py`. `--java` selects a JDK 21 for
compilation. On Windows the actual JVM comes from the full, hash-verified Mojang
`21.0.13.1-1` image. Its object cache defaults to
`artifacts/execution-runtime-inputs/java`, shared with the preceding managed
runtime gate. Linux uses the supplied JDK for the native JVM proof. An optional
`--runtime-java` can select another runtime; on Windows it must still match every
file of the pinned Mojang image. The Windows image is physically restored under
an ASCII sibling of the Unicode fixture directory (`work.parent/runtime-cache`).
Its canonical image and executable paths must be ASCII, including when supplied
explicitly; a short alias cannot stand in for that condition. The report records
this placement and does not claim support for a Unicode Windows runtime image
root. Mod and loader inputs continue to use the separate real Unicode directory.

These owned sources are compiled with `--release 21`. No copied upstream class
source is compiled or shipped. All upstream JARs are either authenticated by
`launcher/neoforge_bundle.json` or by the size/SHA-1 entries inside the exact
SHA-256-pinned NeoForge installer `version.json`. Downloads remain on their exact
official URLs. Reports include observed SHA-256 values and source provenance.

## Actual upstream behavior exercised

`RouteBoot` creates the genuine SecureJarHandler modular/union layer and loads
the official FML 4.0.45 `FMLPaths` in its `fml_loader` module. The owned route
agent must transform that exact class before initialization and write its exact
receipt. `RouteProbe` then calls the upstream `ModDirTransformerDiscoverer` and
`ModsFolderLocator`. Its recording `IDiscoveryPipeline` uses the genuine
`JarModsDotTomlModFileReader` and `NestedLibraryModReader`; it rejects fake
`IModFile` implementations.

The early fixture implements the ordinary `ITransformationService` SPI. It is
discovered from the private candidate path, then instantiated through a real
service module layer after the original JARs have been removed. It supplies no
additional paths. The parent fixture is a manifest-declared `LIBRARY`, with a
delayed class/resource and an ordinary `META-INF/jarjar/metadata.json`. The real
`JarInJarDependencyLocator` opens its child after the same read gate; the child
retains the exact private parent and supplies a delayed class/resource through
a real module loader. Five resource path probes verify that a regular parent
archive remains in its union/ZipFS even for parent, absolute and backslash paths.

Two JVMs hold distinct, byte-identical ordinary copies of the selected mod JARs.
The shared original is replaced with same-size/different bytes and its timestamp
restored, then both original mod JARs are deleted before delayed reads. A third
JVM with an empty private selection must ignore mod JARs subsequently added to
the original directory. Game, config, options and world sentinel locations stay
unchanged. The report checks the actual process executable and `java.home`.
All mod and loader inputs, descriptors and the game working directory include
an actual space and non-ASCII characters. Linux retains `Моды test`. Windows
reads the actual `GetACP` and selects the first full physical path that round-trips
losslessly through that code page: `mod-fixture Моды test`, then
`mod-fixture Mód test`. For example, CP1251 and UTF-8 retain Cyrillic, while
CP1252 selects the accented Latin name. No ASCII-only fallback or code-page
change is allowed. Neither candidate being representable fails the gate, as does
an incompatible ancestor. This matches the production managed-image eligibility
boundary; unsupported physical Unicode paths are not claimed as supported.
The report records the actual code page, chosen name and successful round-trip.
Windows native argument transport also requires checked existing ASCII
directory aliases and preserves every
original relative path and JAR basename. An unavailable alias fails the gate.
The agent receives `config64/1:` followed by canonical padded Base64 of the
canonical UTF-8 config path; the config and receipt retain the real Unicode
paths. Layer inputs are read from a UTF-8 descriptor, and the JVM resolves
fixture arguments back to the same physical canonical paths. The report records
this transport separately from the selected runtime and actual loader evidence.

The negative fixture defines exact or deliberately changed target class bytes
under an explicit origin. A changed loader, changed target, foreign source or
malformed configuration must exit 86 before a target-allowed marker or receipt
can be written. Separate owned agent contracts exercise duplicate definitions,
duplicate premain, already-loaded targets and late agentmain.

## Deliberate scope

This is an executable proof of those exact upstream discovery components with
an owned recording pipeline. It does not execute Minecraft, the entire FML
`ModDiscoverer`, a real modpack, Steam, or the launcher's production retention
and process handoff. Those lifecycle gates remain separate. Arbitrary Java mod
code and transformation services can access other files; this gate does not
claim a hostile-mod sandbox or closure over every executable input. Native
Windows success must come from CI and is not inferred from a Linux pass.
