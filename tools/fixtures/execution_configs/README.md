# Selected COMMON configuration acceptance

This owned driver executes the exact NeoForge 21.1.267 `commonSpec`, FML 4.0.45
`ConfigTracker`, `LoadedConfig` and `ConfigWatcher`, and NightConfig 3.8.3. The
private upstream JARs are authenticated by the existing installer/bundle lock.
They are not shipped inside the owned agent or fixture JARs.

The boot driver uses the genuine SecureJarHandler 3.0.8 union filesystem and
named `ModuleClassLoader`. It supplies the production mod-id module name
`neoforge` to the unchanged universal JAR; the real game supplies that metadata
through FML `ModJarMetadata`. The owned `ModContainer` has no event bus. This is
an acceptance test of the selected config consumer, not Minecraft startup,
mod event listeners, script loaders or world loading.

The probe also calls the exact `NeoForgeClientLaunchHandler` and confirms its
single universal-JAR `PathBasedLocator` is separate from `ProductionClientProvider`.
The actual `JarModsDotTomlModFileReader` must then produce `neoforge` metadata
with that same primary path. This covers the production source-topology boundary
without generating or launching Minecraft's separate patched client payload.

Each of two JVMs starts from its own immutable seed and independent writable
copy. The host changes the original slot file before `loadConfigs`. The probe
then observes the five actual loaded values and private full path, exercises
`ILoadedConfig.save`, and changes that private file again to observe a genuine
FileWatcher reload. An unrelated `addWatchFuture`/`removeWatchFuture` pair only
drains the watch-registration queue; it does not replace FML's callback.

The initial receipt must appear after loading, bind the exact descriptor and
seed, and remain unchanged after later saves/reloads. The companion M1g agent
also runs and produces its own receipt. Unselected CLIENT and per-world SERVER
config routes, game directory, cwd, worlds, options and personal skin files are
checked separately. Two refusal JVMs require exit 86 without initial receipt.

On Windows the actual JVM is the complete pinned 402-file Mojang image in a
physical ASCII sibling directory. Configs, private inputs and cwd use a genuine
Unicode and space path that round-trips through the actual ACP; checked ASCII
aliases carry native argument paths. This does not claim arbitrary Unicode JRE
image support. The config agent also preserves its checked ASCII own-agent argv
path for the bootstrap append API, whose Windows conversion can use the user's
locale code page rather than ACP.
