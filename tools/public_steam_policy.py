"""Fail closed when unreleased Steam components enter a player distribution.

The current public release has no approved production Steam component. Source
and test fixtures may describe the isolated prototype, but no runnable helper,
Steam redistributable, development App ID file or legacy e4steam JAR may enter
the runtime. Enabling a future production component requires a reviewed change
to this gate and its release evidence; a local build flag cannot bypass it.
"""

from pathlib import PurePosixPath

LEGACY_RUNTIME_FILES = frozenset({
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
        "/".join(lowered) in LEGACY_RUNTIME_FILES
        or "e4steam" in lowered
        or (filename.endswith(".jar") and "e4steam" in filename)
        or filename == "steam_appid.txt"
        or filename in {"steam_api.dll", "steam_api64.dll", "libsteam_api.so", "libsteam_api.dylib"}
        or filename.startswith("blockharbor-steam-")
        or filename in {"blockharbor-steam.exe", "blockharbor-steam", "steam-build.json",
                        "steam-bridge-build.json", "steam-component-build.json"}
    )


def verify_public_runtime(names):
    blocked = sorted(str(name) for name in names if blocked_runtime_member(name))
    if blocked:
        raise ValueError("Unreleased Steam component in public runtime: " + ", ".join(blocked))
    return {"status": "PASS", "steamComponent": "not-released", "appId": None,
            "twoClientAcceptance": "NOT_RUN"}
