"""Selected inputs for the pinned NeoForge 1.21.1 production client recipe.

BootstrapLauncher matches JAR filenames and compares module-path identities.
FML additionally locates four Minecraft/NeoForge artifacts by Maven path.
This adapter keeps those contracts; it does not isolate mods, Java or worlds.
"""

from __future__ import annotations

from collections.abc import Mapping

from . import execution_revision as revisions, run_manifest
from .execution_neoforge_indexes import INDEX_EXCEPTIONS

RUNTIME = {"minecraft": "1.21.1", "loader": "neoforge", "loaderVersion": "21.1.267",
           "installedId": "neoforge-21.1.267"}
MAIN_CLASS = "cpw.mods.bootstraplauncher.BootstrapLauncher"
MODULE_SOURCES = (
    "libraries/cpw/mods/bootstraplauncher/2.0.2/bootstraplauncher-2.0.2.jar",
    "libraries/cpw/mods/securejarhandler/3.0.8/securejarhandler-3.0.8.jar",
    "libraries/org/ow2/asm/asm-commons/9.10.1/asm-commons-9.10.1.jar",
    "libraries/org/ow2/asm/asm-util/9.10.1/asm-util-9.10.1.jar",
    "libraries/org/ow2/asm/asm-analysis/9.10.1/asm-analysis-9.10.1.jar",
    "libraries/org/ow2/asm/asm-tree/9.10.1/asm-tree-9.10.1.jar",
    "libraries/org/ow2/asm/asm/9.10.1/asm-9.10.1.jar",
    "libraries/net/neoforged/JarJarFileSystems/0.4.1/JarJarFileSystems-0.4.1.jar",
)
LOADER_SOURCES = (
    "libraries/net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-srg.jar",
    "libraries/net/minecraft/client/1.21.1-20240808.144430/client-1.21.1-20240808.144430-extra.jar",
    "libraries/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-client.jar",
    "libraries/net/neoforged/neoforge/21.1.267/neoforge-21.1.267-universal.jar",
)
GAME_ARGUMENTS = (
    "--fml.neoForgeVersion", "21.1.267", "--fml.fmlVersion", "4.0.45",
    "--fml.mcVersion", "1.21.1", "--fml.neoFormVersion", "20240808.144430",
    "--launchTarget", "forgeclient",
)
JVM_ARGUMENTS = (
    "-Djava.net.preferIPv6Addresses=system", "-DignoreList=client-extra,${version_name}.jar",
    "-DlibraryDirectory=${library_directory}", "-p",
    "${classpath_separator}".join("${library_directory}/" + path.removeprefix("libraries/")
                                 for path in MODULE_SOURCES),
    "--add-modules", "ALL-MODULE-PATH",
    "--add-opens", "java.base/java.util.jar=cpw.mods.securejarhandler",
    "--add-opens", "java.base/java.lang.invoke=cpw.mods.securejarhandler",
    "--add-exports", "java.base/sun.security.util=cpw.mods.securejarhandler",
    "--add-exports", "jdk.naming.dns/com.sun.jndi.dns=java.naming",
)
_LIBRARY = "-DlibraryDirectory="
_IGNORE = "-DignoreList="
_IGNORES = "client-extra,neoforge-21.1.267.jar"
_HIDDEN = ("-DlegacyClassPath.file", "-DmergeModules", "-Dfml.", "-Dforge.",
           "-Dmodlauncher.", "-Djava.class.path", "-Djava.system.class.loader",
           "-Djdk.module.", "-Xrun", "--limit-modules", "--add-modules=",
           "-Dlog4j2.configurationFile", "-Dlog4j.configurationFactory")


def supports_runtime(runtime):
    """Eligibility only; prepare still validates frozen metadata and command."""
    return isinstance(runtime, Mapping) and dict(runtime) == RUNTIME


def _unsupported(reason):
    raise revisions.UnsupportedExecutionRevision(reason)


def metadata(base, loader, runtime):
    """Recognize one official installer generation, before building its command.

    Exact arguments intentionally bound the implicit FML input recipe. Library
    payload provenance remains the existing installer's responsibility; hashes
    in an execution revision record observed bytes, not author signatures.
    """
    if (not supports_runtime(runtime) or "inheritsFrom" in base
            or base.get("mainClass") != "net.minecraft.client.main.Main"
            or base.get("jar") or loader.get("jar")
            or loader.get("inheritsFrom") != RUNTIME["minecraft"]
            or loader.get("mainClass") != MAIN_CLASS
            or loader.get("arguments") != {"game": list(GAME_ARGUMENTS), "jvm": list(JVM_ARGUMENTS)}
            or not isinstance(loader.get("libraries"), list)):
        _unsupported("unsupported-neoforge-metadata")
    downloads = loader.get("downloads", {})
    if not isinstance(downloads, dict) or downloads.get("client"):
        _unsupported("unsupported-neoforge-client")
    installed = runtime["installedId"]
    return MAIN_CLASS, "versions/" + installed + "/" + installed + ".jar"


def environment(value):
    # FML's development entrypoints can discover class directories through this
    # variable. They are not part of the bounded production client recipe.
    if any(str(key).upper() == "MOD_CLASSES" and item for key, item in value.items()):
        _unsupported("neoforge-environment")


def _paths(inputs, value, separator):
    result = [revisions._relative(inputs, item) for item in value.split(separator)]
    if not result or len(result) > revisions.MAX_FILES:
        _unsupported("unsupported-classpath")
    run_manifest._validate_paths(result)
    return result


def plan(command, inputs, cache, main_class, client, separator):
    """Return a rebased command and one physical copy for every selected input.

    The command builder points at inputs/libraries before this mapping. Only
    the four FML lookups retain Maven hierarchy in inputs/l; other JARs retain
    their basename in a short numbered directory to fit ordinary Windows paths.
    """
    if (not isinstance(command, (list, tuple)) or not 2 <= len(command) <= 4096
            or not command[0]
            or any(not isinstance(arg, str) or len(arg) > 32768
                   or any(ord(c) < 32 for c in arg) for arg in command)
            or sum(map(len, command)) > revisions.MAX_COMMAND):
        _unsupported("unsupported-command")
    command = list(command)
    slots = {}
    handled = {0}
    index, main_index = 1, None
    while index < len(command):
        arg = command[index]
        if arg in revisions._CP_FLAGS or arg in {"-p", "--module-path", "--add-modules"}:
            key = "classpath" if arg in revisions._CP_FLAGS else "modules" if arg != "--add-modules" else "add-modules"
            if key in slots or index + 1 >= len(command):
                _unsupported("unsupported-neoforge-command")
            slots[key] = index + 1
            handled.add(index + 1)
            if key == "add-modules" and command[index + 1] != "ALL-MODULE-PATH":
                _unsupported("unsupported-neoforge-command")
            index += 2
            continue
        if (arg.startswith("@") or arg in {"-jar", "-m", "--module"}
                or arg.startswith(revisions._UNSUPPORTED) or arg.startswith(_HIDDEN)):
            _unsupported("unsupported-command")
        prefixes = (("library", _LIBRARY), ("ignore", _IGNORE),
                    ("legacy", revisions._LEGACY_CP), ("logging", revisions._LOGGING))
        matched = False
        for key, prefix in prefixes:
            if arg.startswith(prefix):
                if key in slots:
                    _unsupported("unsupported-neoforge-command")
                slots[key] = index
                handled.add(index)
                matched = True
                break
            if arg == prefix[:-1]:
                _unsupported("unsupported-neoforge-command")
        if not matched:
            if arg in {"--add-opens", "--add-exports", "--add-reads", "--enable-native-access"}:
                if index + 1 >= len(command) or not command[index + 1] or command[index + 1].startswith(("-", "@")):
                    _unsupported("unsupported-command")
                index += 2
                continue
            if not arg.startswith("-"):
                main_index = index
                break
        index += 1
    if (main_index is None or command[main_index] != main_class or main_class != MAIN_CLASS
            or not {"classpath", "modules", "add-modules", "library", "ignore"} <= slots.keys()
            or any(arg.startswith("@") for arg in command)):
        _unsupported("unsupported-neoforge-command")
    sources = _paths(inputs, command[slots["classpath"]], separator)
    modules = _paths(inputs, command[slots["modules"]], separator)
    if (sources.count(client) != 1 or tuple(modules) != MODULE_SOURCES
            or not set(modules) <= set(sources)
            or any(name != client and (not name.startswith("libraries/") or not name.lower().endswith(".jar"))
                   for name in sources)):
        _unsupported("unsupported-neoforge-classpath")
    if (command[slots["library"]] != _LIBRARY + str(inputs / "libraries")
            or command[slots["ignore"]] != _IGNORE + _IGNORES):
        _unsupported("unsupported-neoforge-command")
    if "legacy" in slots and command[slots["legacy"]] != revisions._LEGACY_CP + command[slots["classpath"]]:
        _unsupported("unsupported-classpath")

    game = command[main_index + 1:]
    expected = dict(zip(GAME_ARGUMENTS[::2], GAME_ARGUMENTS[1::2]))
    for flag, value in expected.items():
        locations = [i for i, arg in enumerate(game) if arg == flag]
        if len(locations) != 1 or locations[0] + 1 >= len(game) or game[locations[0] + 1] != value:
            _unsupported("unsupported-neoforge-target")
        if any(arg.startswith(flag + "=") for arg in game):
            _unsupported("unsupported-neoforge-target")
    # jopt-simple accepts single-dash long options and their abbreviations.
    # Looking only for '--fml.' would leave '-fml.mavenRoots' able to add an
    # external discovery root while claiming this closed production recipe.
    if any(arg.startswith(("--fml", "-fml")) and arg not in expected for arg in game):
        _unsupported("unsupported-neoforge-target")

    logging_source = None
    if "logging" in slots:
        logging_source = revisions._relative(inputs, command[slots["logging"]][len(revisions._LOGGING):])
        parts = logging_source.split("/")
        if len(parts) != 3 or parts[:2] != ["assets", "log_configs"] or not parts[2].lower().endswith(".xml"):
            _unsupported("unsupported-logging")
    assets_seen = False
    for index in range(main_index + 1, len(command)):
        if command[index] != "--assetsDir":
            continue
        if assets_seen or index + 1 >= len(command) or command[index + 1] != str(inputs / "assets"):
            _unsupported("unsupported-assets")
        assets_seen = True
        command[index + 1] = str(cache / "assets")
        handled.add(index + 1)
    if revisions._contains_path(command[0], inputs):
        _unsupported("unsupported-java")
    for index, arg in enumerate(command):
        if index not in handled and (revisions._contains_path(arg, inputs) or revisions._contains_path(arg, cache)):
            _unsupported("unsupported-cache-reference")

    # Deduplicate across classpath, boot modules and the implicit FML lookups,
    # retaining order inside each route. Bootstrap compares Path, not file hash.
    selected = list(dict.fromkeys([*sources, *modules, *LOADER_SOURCES]))
    if len(selected) + 3 > revisions.MAX_FILES:
        _unsupported("unsupported-classpath")
    run_manifest._validate_paths(selected)
    destinations = {}
    for index, source in enumerate(selected):
        destinations[source] = ("l/" + source.removeprefix("libraries/") if source in LOADER_SOURCES
                                else f"j/{index:04d}/" + source.rsplit("/", 1)[1])
    selections = [(source, destinations[source], "client" if source == client else "library")
                  for source in selected]
    classpath = [destinations[source] for source in sources]
    module_path = [destinations[source] for source in modules]
    logging = "log.xml" if logging_source is not None else None
    if logging is not None:
        selections.append((logging_source, logging, "logging-config"))
    command[slots["classpath"]] = separator.join(str(inputs / path) for path in classpath)
    command[slots["modules"]] = separator.join(str(inputs / path) for path in module_path)
    command[slots["library"]] = _LIBRARY + str(inputs / "l")
    if "legacy" in slots:
        command[slots["legacy"]] = revisions._LEGACY_CP + command[slots["classpath"]]
    if logging is not None:
        command[slots["logging"]] = revisions._LOGGING + str(inputs / logging)
    extra = {"modulePath": module_path, "libraryDirectory": "l",
             "loaderInputs": [destinations[source] for source in LOADER_SOURCES]}
    coverage = {"modulePath": "independent-copies", "libraryDirectory": "selected-maven-inputs-only",
                "loaderGeneratedFiles": "selected-inputs-only"}
    return tuple(command), selections, classpath, logging, extra, coverage
