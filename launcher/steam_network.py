"""Read-only build comparison; public Steam transport is release-gated."""

import hashlib

from . import steam_release
from .modfiles import file_hash, file_stamp


def _mods(folder, profile):
    mods = steam_release.mods_folder(folder)
    paths = (
        sorted(
            (p for p in mods.iterdir() if p.suffix.lower() == ".jar"),
            key=lambda p: p.name,
        )
        if mods.is_dir()
        else []
    )
    if any(p.is_symlink() or not p.is_file() for p in paths):
        raise ValueError(
            "В mods есть ссылка или нечитаемый JAR. Код сравнения недоступен."
        )
    # Game/loader version and active archive contents matter; installation path,
    # nickname and Jar filenames don't. Duplicate copies count separately.
    hashes = sorted(file_hash(p, file_stamp(p), "sha256") for p in paths)
    value = (
        hashlib.sha256(
            "\n".join(
                ["BlockHarbor mods 1", profile["version"], profile["loader"], *hashes]
            ).encode()
        )
        .hexdigest()[:16]
        .upper()
    )
    return len(hashes), "-".join(value[i : i + 4] for i in range(0, 16, 4))

def check(store, pid):
    from . import game

    profile = store.profile(pid)
    folder = store.folder(pid).resolve()
    version, loader = profile["version"], profile["loader"]
    try:
        count, code = _mods(folder, profile)
        mod_note = ""
    except (ValueError, OSError):
        count, code, mod_note = (
            None, "",
            "Код сравнения недоступен. Проверь, что все JAR в папке mods доступны.",
        )
    try:
        legacy = steam_release.legacy_status(folder, loader)
    except (ValueError, OSError) as exc:
        legacy = {"detected": False, "blocked": True, "files": [], "reason": "legacy-check-unavailable",
                  "message": str(exc), "action": "openMods"}
    install = game._record(folder)
    pin = (
        install.get("loader_version")
        if (install.get("loader"), install.get("version")) == (loader, version)
        else ""
    )
    return {
        **steam_release.capability(version, loader),
        "profile": profile["name"], "loaderVersion": pin or "",
        "modCount": count, "modCode": code, "modNote": mod_note,
        "legacyStatus": legacy,
    }


def repair_settings(folder):
    # Kept as a rejecting API for older callers. Never rewrite steam_appid.txt
    # or a user's e4steam configuration, including on an upgraded installation.
    steam_release.require_available()
