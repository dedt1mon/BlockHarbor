"""Quilt 1.17 Development route: avoid e4steam's guest lobby/login timeout.

Quilt supports a per-process mods directory and a UTF-8 @file of additional
mod paths. Keep the instance intact, including the pinned e4steam files for
other launchers. Never run both Steam implementations in a single game.
"""
from . import e4steam, product, room_bridge

_CLIENT = "org.quiltmc.loader.impl.launch.knot.KnotClient"


def supported(version, loader):
    return (version == "1.17" and loader == "quilt" and product.profile().development
            and product.friends_paused() and product.local_execution_enabled())


def arguments(instance, natives, command, loader_version):
    """Return None for custom layouts, disabled Steam or an unknown loader."""
    if (_CLIENT not in command or loader_version not in ("0.29.2", "0.30.2")
            or any(arg.startswith(("-Dloader.modsDir=", "-Dloader.addMods=", "-Dfabric.addMods=",
                                   "-Dfabric.loader.useCompatibilityClassLoader=")) for arg in command)):
        return None
    mods = e4steam._mods_folder(instance)
    assets = e4steam._plan("1.17", "quilt")
    active = e4steam._active_files(mods, assets, "1.17", "quilt")
    if not {"core", "addon", "fabric-api"}.issubset(active):
        return None
    omit = {active["core"], active["addon"]}
    bridge = mods / room_bridge.FILENAME
    if bridge.exists():
        if not room_bridge.installed(instance):
            return None
        omit.add(bridge)

    sources = []
    for path in sorted(mods.iterdir()):
        # Never change the semantics of a pack with custom discovery rules.
        if path.is_symlink() or path.resolve() != path or not path.is_file():
            return None
        if path in omit or path.name.startswith(".") or path.name.endswith(".disabled"):
            continue
        if path.suffix.lower() != ".jar" or any(c in path.name for c in "\n\r"):
            return None
        sources.append(str(path.relative_to(instance)))
    if str(active["fabric-api"].relative_to(instance)) not in sources:
        return None
    if natives.resolve() != natives or natives.parent != instance / ".blockharbor-natives":
        raise ValueError("Папка запуска Quilt перенаправлена.")
    folder = natives / "quilt-mods"
    listing = natives / "quilt-mods.txt"
    folder.mkdir()
    with listing.open("x", encoding="utf-8", newline="\n") as stream:
        stream.writelines(path + "\n" for path in sources)
    return ("-Dloader.modsDir=" + str(folder.relative_to(instance)),
            "-Dloader.addMods=@" + str(listing.relative_to(instance)))
