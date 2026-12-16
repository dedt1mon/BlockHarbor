"""Cached, read-only descriptions of independent multiplayer capabilities.

These rows describe available recipes/components, never a current permission,
installed-file proof, active Steam connection or successful game admission.
The M4/M5 coordinators retain their exact process/world/component checks.
"""

from __future__ import annotations

import copy
from functools import lru_cache
import platform
import re
import sys

from . import aliases, e4steam, game_wardrobe, room_bridge


FORMAT = "BlockHarborRoomCapabilities/1"
ROOM_RECIPE = "minecraft-1.21.1-neoforge-21.1.267"
TCP_RECIPE = "minecraft-1.21.1-vanilla-tcp-v1"
FEATURES = ("transport", "worldDetection", "automaticJoin", "skinDisplay", "liveSkinChange", "voice")
STATUSES = frozenset({"recipe", "catalog", "component", "manual", "unavailable"})
REASONS = frozenset({
    "pinned-e4steam", "read-only-status", "e4steam-menu", "ordinary-skin-source",
    "quickskin-menu", "skinss-menu", "skinss-command", "voice-not-verified",
    "no-catalog-component", "no-world-adapter", "no-skin-selector", "room-recipe-mismatch",
    "loader-pin-required", "owned-room-recipe", "owned-appearance-recipe",
    "platform-unavailable", "tcp-recipe-mismatch", "tcp-component-pending",
    "owned-tcp-component", "confirm-lan-world", "manual-loopback-join",
    "no-private-appearance", "tcp-no-udp",
})
_VALUE = re.compile(r"[A-Za-z0-9._+\-]{1,80}\Z")


def _value(value):
    # Presentation never coerces foreign objects or reflects arbitrary text.
    return value if type(value) is str and _VALUE.fullmatch(value) else ""


def _feature(status, reason):
    return {"status": status, "reason": reason}


def _unavailable(reason):
    return {key: _feature("unavailable", reason) for key in FEATURES}


@lru_cache(maxsize=256)
def _describe(version, loader, loader_version, supported_platform, tcp_component):
    # These helpers consult module-level catalogues only. In particular, do not
    # call installed(), inspect_bundle(), capability() or any launch observer.
    release = e4steam.release_info(version, loader)
    wardrobe = game_wardrobe.provider(version, loader)
    ordinary = _unavailable("no-catalog-component")
    if release["artifactVerified"]:
        ordinary["transport"] = _feature("catalog", "pinned-e4steam")
        ordinary["automaticJoin"] = _feature("manual", "e4steam-menu")
    ordinary["worldDetection"] = (_feature("component", "read-only-status")
                                  if room_bridge.supported(version, loader)
                                  else _feature("unavailable", "no-world-adapter"))
    if aliases.skin_release(version, loader) is not None:
        ordinary["skinDisplay"] = _feature("catalog", "ordinary-skin-source")
    if wardrobe is not None:
        # A menu component is not a report that the texture was applied, nor
        # the private room delivery implemented by the separate M5 recipe.
        interaction = game_wardrobe.interaction(version, loader, wardrobe)
        reason = "quickskin-menu" if wardrobe == "quickskin" else "skinss-menu" if interaction == "menu" else "skinss-command"
        ordinary["liveSkinChange"] = _feature("catalog", reason)
    else:
        ordinary["liveSkinChange"] = _feature("unavailable", "no-skin-selector")
    ordinary["voice"] = _feature("unavailable", "voice-not-verified")

    exact_room = (version, loader, loader_version) == ("1.21.1", "neoforge", "21.1.267")
    room_reason = ("loader-pin-required" if (version, loader) == ("1.21.1", "neoforge")
                   and not loader_version else "room-recipe-mismatch")
    room = _unavailable(room_reason)
    if exact_room:
        for key in FEATURES[:-1]:
            room[key] = _feature("recipe", "owned-appearance-recipe" if key in {"skinDisplay", "liveSkinChange"}
                                 else "owned-room-recipe")
    room["voice"] = _feature("unavailable", "voice-not-verified")

    exact_tcp = (version, loader, loader_version) == ("1.21.1", "vanilla", "")
    tcp = _unavailable("tcp-recipe-mismatch")
    if exact_tcp:
        if tcp_component:
            tcp["transport"] = _feature("component", "owned-tcp-component")
            tcp["worldDetection"] = _feature("manual", "confirm-lan-world")
            tcp["automaticJoin"] = _feature("manual", "manual-loopback-join")
        else:
            for key in FEATURES[:3]:
                tcp[key] = _feature("unavailable", "tcp-component-pending")
        tcp["skinDisplay"] = _feature("unavailable", "no-private-appearance")
        tcp["liveSkinChange"] = _feature("unavailable", "no-private-appearance")
        tcp["voice"] = _feature("unavailable", "tcp-no-udp")

    routes = [
        {"id": "e4steam", "family": release["family"] or "none", "recipe": None,
         "componentVersion": release["coreVersion"], "capabilities": ordinary},
        {"id": "room", "family": "neoforge", "recipe": ROOM_RECIPE,
         "componentVersion": "", "capabilities": room},
        {"id": "tcp", "family": "vanilla", "recipe": TCP_RECIPE,
         "componentVersion": "", "capabilities": tcp},
    ]
    if not supported_platform:
        for row in routes:
            row["capabilities"] = _unavailable("platform-unavailable")
    return {"format": FORMAT,
            "selection": {"version": version, "loader": loader, "loaderVersion": loader_version},
            "platform": "windows-x64" if supported_platform else "unsupported",
            "liveAcceptance": "NOT_RUN", "routes": routes}


def describe(profile, *, system=None, machine=None, tcp_component=False):
    """Describe supplied version/loader/pin, without inspecting or starting it.

    ``loaderVersion`` must be supplied by the caller's selected runtime or
    installation metadata. A Minecraft version never implies that loader pin.
    ``tcp_component`` is an application wiring flag, not proof of a live link.
    """
    profile = profile if type(profile) is dict else {}
    values = tuple(_value(profile.get(key)) for key in ("version", "loader", "loaderVersion"))
    system = sys.platform if system is None else system
    machine = platform.machine() if machine is None else machine
    supported = (system == "win32" and type(machine) is str
                 and machine.lower() in {"amd64", "x86_64"} and sys.maxsize > 2**32)
    result = _describe(*values, supported, tcp_component is True)
    # A UI caller may annotate its copy; it must not poison cached advice for
    # later requests, profiles or other launcher windows.
    return copy.deepcopy(result)
