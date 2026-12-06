"""Keep the author-provided e4steam mod separate from the unused native draft.

The owner explicitly selected e4steam's App ID 480 transport for 2.7.13.
Its pinned installer/catalog/addons are public runtime components again. The
separate BlockHarbor native-helper experiment and loose Steam SDK files remain
outside the installer. Packaging success never establishes two-player success.
"""

from pathlib import PurePosixPath

E4STEAM_RUNTIME_FILES = frozenset({
    "launcher/e4steam.py", "launcher/e4steam_catalog.json", "launcher/room_bridge.py",
    "bundled/bridge/blockharbor-room-status.jar",
})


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
                        "steam-bridge-build.json", "steam-component-build.json"}
    )


def verify_public_runtime(names):
    names = tuple(str(name) for name in names)
    blocked = sorted(str(name) for name in names if blocked_runtime_member(name))
    if blocked:
        raise ValueError("Unreleased Steam component in public runtime: " + ", ".join(blocked))
    has_mod_catalog = "launcher/e4steam_catalog.json" in {name.replace("\\", "/").casefold() for name in names}
    return {"status": "PASS", "steamComponent": "e4steam-mod" if has_mod_catalog else "none",
            "appId": 480 if has_mod_catalog else None, "nativeHelper": "not-released",
            "twoClientAcceptance": "NOT_RUN"}
