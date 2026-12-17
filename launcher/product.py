"""Fixed product identities shared by runtime and Windows packaging.

The packager writes a small, verified identity into the executable payload.
An environment variable, command-line path or user setting cannot select a
different product. A source checkout without that file retains stable defaults.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import platform
from pathlib import Path
import re
import sys


METADATA_PATH = "launcher/_build_profile.json"
MAX_METADATA_BYTES = 4096
# Build-time pause only. No setting, command line or browser request can
# re-enable the Development launcher peer services.
DEVELOPMENT_FRIENDS_ENABLED = False

# In-game mod exchange changes the Steam discovery protocol and adds
# another native session on e4steam. Keep it out of the recovery build.
# Manual, pre-launch exchange by code is a separate user action.
DEVELOPMENT_JOIN_SYNC_ENABLED = False


def join_sync_enabled():
    return DEVELOPMENT_JOIN_SYNC_ENABLED and profile().development


@dataclass(frozen=True)
class ProductProfile:
    name: str
    display_name: str
    data_directory: str
    app_user_model_id: str
    app_registry_key: str
    uninstall_registry_key: str
    shortcut_name: str
    shortcut_group: str
    installer_mutex: str
    bootstrap_mutex_prefix: str
    credential_prefix: str
    window_class: str

    @property
    def development(self):
        return self.name == "development"


_PROFILES = {
    "stable": ProductProfile(
        name="stable", display_name="BlockHarbor", data_directory="BlockHarbor",
        app_user_model_id="BlockHarbor.Launcher", app_registry_key=r"Software\BlockHarbor",
        uninstall_registry_key=r"Software\Microsoft\Windows\CurrentVersion\Uninstall\BlockHarbor",
        shortcut_name="BlockHarbor", shortcut_group="BlockHarbor",
        installer_mutex=r"Local\BlockHarbor.Installer",
        bootstrap_mutex_prefix="Local\\BlockHarbor-Setup-",
        credential_prefix="BlockHarbor/SharedSkin/v1/", window_class="BlockHarborWindow",
    ),
    "development": ProductProfile(
        name="development", display_name="BlockHarbor Development", data_directory="BlockHarbor-Dev",
        app_user_model_id="BlockHarbor.Development", app_registry_key=r"Software\BlockHarbor-Dev",
        uninstall_registry_key=r"Software\Microsoft\Windows\CurrentVersion\Uninstall\BlockHarbor-Dev",
        shortcut_name="BlockHarbor Development", shortcut_group="BlockHarbor Development",
        installer_mutex=r"Local\BlockHarbor-Dev.Installer",
        bootstrap_mutex_prefix="Local\\BlockHarbor-Dev-Setup-",
        credential_prefix="BlockHarbor-Dev/SharedSkin/v1/", window_class="BlockHarborDevelopmentWindow",
    ),
}


@dataclass(frozen=True)
class BuildIdentity:
    profile: ProductProfile
    build_id: str


def get_profile(name):
    if not isinstance(name, str) or name not in _PROFILES:
        raise ValueError("Unknown BlockHarbor product profile")
    return _PROFILES[name]


def make_identity(name, build_id=""):
    selected = get_profile(name)
    if (not isinstance(build_id, str)
            or (build_id and re.fullmatch(r"[0-9a-f]{40}", build_id) is None)
            or (selected.development and not build_id)):
        raise ValueError("Development builds require a full lowercase Git commit ID")
    return BuildIdentity(selected, build_id)


def encode_identity(identity):
    # Revalidate even a manually constructed dataclass before generating code.
    expected = make_identity(identity.profile.name, identity.build_id)
    if identity != expected:
        raise ValueError("Product identity must use a fixed profile")
    return (json.dumps({"schema": 1, "profile": expected.profile.name, "buildId": expected.build_id},
                       sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate product metadata key")
        result[key] = value
    return result


def decode_identity(data):
    if not isinstance(data, bytes) or not data or len(data) > MAX_METADATA_BYTES:
        raise ValueError("Invalid product metadata size")
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid product metadata") from exc
    if (not isinstance(value, dict) or set(value) != {"schema", "profile", "buildId"}
            or type(value["schema"]) is not int or value["schema"] != 1):
        raise ValueError("Unsupported product metadata schema")
    return make_identity(value["profile"], value["buildId"])


def _load_identity(path):
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(MAX_METADATA_BYTES + 1)
    except FileNotFoundError:
        return make_identity("stable")
    return decode_identity(data)


_identity = _load_identity(Path(__file__).with_name("_build_profile.json"))


def profile():
    return _identity.profile


def build_id():
    return _identity.build_id


def room_feature_build_eligible(identity, *, version=None):
    """Keep feature selection separate from writable product identity.

    Windows packaging can run on another OS, so this predicate deliberately
    has no host check. The stable source fallback has no build ID and cannot
    activate the packaged 3.0 game features.
    """
    if not isinstance(identity, BuildIdentity):
        return False
    try:
        expected = make_identity(identity.profile.name, identity.build_id)
    except (AttributeError, TypeError, ValueError):
        return False
    if identity != expected:
        return False
    if version is None:
        from .version import VERSION
        version = VERSION
    return identity.profile.development or (version in ("3.0.0", "3.0.1") and bool(identity.build_id))


def local_execution_enabled():
    """Local run isolation and crash recovery do not depend on peer exchange."""
    if not room_feature_build_eligible(_identity):
        return False
    # Preserve Development's local/test primitives. Individual adapters and
    # the native carrier still apply their own platform and recipe checks.
    return _identity.profile.development or (
        sys.platform == "win32" and sys.maxsize > 2 ** 32
        and platform.machine().lower() in {"amd64", "x86_64"}
    )


def game_features_enabled():
    """Enable the tested game integrations without inheriting Dev identity.

    A stable Windows build must carry its verified Git revision. Never
    promote the source checkout, another release or an unsupported host.
    """
    return profile().development or (profile() == _identity.profile and local_execution_enabled())


def friends_paused():
    # Only Development test fixtures can exercise the archived launcher UI.
    # The game-only LAN transport and the old room service share one helper.
    if profile().development:
        return not DEVELOPMENT_FRIENDS_ENABLED
    return game_features_enabled()


def room_features_enabled():
    return not friends_paused() and local_execution_enabled()


def display_version(version):
    if profile().development:
        return f"{version} · Development {build_id()[:12]}"
    return version
