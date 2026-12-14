"""Scope the authorized Steam carrier to the isolated Development product.

The owner explicitly selected e4steam's App ID 480 transport for 2.7.13.
On 2026-12-14 the owner confirmed author permission to adapt the mod and use
its App ID. Only the exact M3 runtime directory is allowed in Development;
the earlier TCP experiment and stray SDK files remain excluded. Packaging
success never establishes live Steam or two-player acceptance.
"""

from pathlib import PurePosixPath

E4STEAM_RUNTIME_FILES = frozenset({
    "launcher/e4steam.py", "launcher/e4steam_catalog.json", "launcher/room_bridge.py",
    "bundled/bridge/blockharbor-room-status.jar",
})
STEAM_ROOM_DIRECTORY = "bundled/steam-room/windows-x64"
STEAM_ROOM_RUNTIME_FILES = frozenset(STEAM_ROOM_DIRECTORY + "/" + name for name in (
    "blockharbor-steam-room.exe", "steam_api64.dll", "steam_appid.txt", "steam-room-build.json",
))


def development_steam_member(name):
    """All native room bundle paths are omitted from stable/other OS packages."""
    normalized = str(name).replace("\\", "/").casefold()
    return normalized == "bundled/steam-room" or normalized.startswith("bundled/steam-room/")


def blocked_runtime_member(name):
    parts = PurePosixPath(str(name).replace("\\", "/")).parts
    lowered = tuple(part.casefold() for part in parts)
    if not lowered:
        return False
    filename = lowered[-1]
    return (
        filename == "steam_appid.txt"
        or filename in {"steam_api.dll", "steam_api64.dll", "libsteam_api.so", "libsteam_api.dylib"}
        or filename.startswith("blockharbor-steam-")
        or filename in {"blockharbor-steam.exe", "blockharbor-steam", "steam-build.json",
                        "steam-bridge-build.json", "steam-component-build.json", "steam-room-build.json"}
    )


def verify_public_runtime(names, *, profile="stable"):
    if profile not in {"stable", "development"}:
        raise ValueError("Unknown Steam packaging profile")
    names = tuple(str(name) for name in names)
    allowed = STEAM_ROOM_RUNTIME_FILES if profile == "development" else frozenset()
    blocked = sorted(name for name in names if blocked_runtime_member(name) and name not in allowed)
    if blocked:
        raise ValueError("Unreleased Steam component in public runtime: " + ", ".join(blocked))
    present = {name for name in names if development_steam_member(name)}
    if present and (profile != "development" or present != STEAM_ROOM_RUNTIME_FILES
                    or len([name for name in names if development_steam_member(name)]) != len(present)):
        raise ValueError("Incomplete or unexpected Development Steam room runtime")
    has_mod_catalog = "launcher/e4steam_catalog.json" in {name.replace("\\", "/").casefold() for name in names}
    return {"status": "PASS", "steamComponent": "e4steam-mod" if has_mod_catalog else "none",
            "appId": 480 if has_mod_catalog or present else None,
            "nativeHelper": "steam-room-development-480" if present else "not-released",
            "twoClientAcceptance": "NOT_RUN"}
