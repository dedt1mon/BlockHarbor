"""Public Steam release policy and read-only detection of the retired transport.

The development helper and e4steam installer are deliberately not imported here.
An installed mod is user data: identifying it never establishes ownership and
never authorizes deleting or rewriting it.
"""

from __future__ import annotations

from pathlib import Path

from .modfiles import file_stamp, mod_info

REASON = "steamworks-release-blocked"
MESSAGE = "Совместная игра через Steam пока недоступна в этом выпуске. Одиночная игра, обычные серверы и LAN доступны."
LEGACY_MESSAGE = "В сборке включены устаревшие компоненты Steam. Открой «Содержимое → Моды» и отключи указанные файлы перед запуском."
LEGACY_IDS = frozenset({"e4steam", "e4steam_minecraft", "e4steam_public_servers", "blockharbor_room_status"})
BLOCKED_ACTIONS = frozenset({"enableSteam", "prepareSteam", "repairSteamSettings", "shareInvite", "shareAddServer"})


def capability(version="", loader=""):
    """A release decision, independent of old mod catalogs or user settings."""
    return {
        "available": False, "supported": False, "installed": False, "ready": False,
        "canEnable": False, "canContinue": True, "acknowledged": True,
        "version": version, "loader": loader, "reason": REASON, "message": MESSAGE,
        "productionReady": False, "appId": None, "twoClientAcceptance": "NOT_RUN",
    }


def require_available():
    raise ValueError(MESSAGE)


def mods_folder(folder):
    root = Path(folder).resolve()
    mods = root / "mods"
    if mods.is_symlink() or mods.resolve() != mods:
        raise ValueError("Папка модов перенаправлена. Проверь «Содержимое → Моды» перед запуском.")
    return mods


def legacy_status(folder=None, loader=""):
    """Identify enabled legacy mods by their declared IDs, including renamed JARs.

    Disabled archives, similarly named unrelated mods and Fabric API do not
    match. Vanilla/BTA do not load the mods directory. No hashes are used as
    ownership evidence; the ordinary content controls remain the user's choice.
    """
    files = []
    if folder is not None:
        mods = mods_folder(folder)
        if mods.is_dir():
            for path in sorted(mods.iterdir(), key=lambda item: item.name.casefold()):
                if path.suffix.lower() != ".jar":
                    continue
                if path.is_symlink() or path.resolve() != path or not path.is_file():
                    raise ValueError("В mods есть ссылка или нечитаемый JAR. Проверь «Содержимое → Моды» перед запуском.")
                ids, _ = mod_info(path, file_stamp(path))
                if LEGACY_IDS.intersection(ids):
                    files.append(path.name)
    blocked = bool(files) and loader not in {"", "vanilla", "bta"}
    return {
        "detected": bool(files), "blocked": blocked, "files": files,
        "reason": "legacy-steam-unsupported" if files else None,
        "message": LEGACY_MESSAGE if blocked else "",
        "action": "openMods" if files else None,
    }


def require_safe_launch(folder, loader):
    status = legacy_status(folder, loader)
    if status["blocked"]:
        raise ValueError(LEGACY_MESSAGE + " " + ", ".join(status["files"]))
