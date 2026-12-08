"""Owned premain adapter for the two stock FML 4.0.45 mod-folder reads.

Only a fully selected managed-Java revision can opt in. The private descriptor
contains local paths, never credentials; the public manifest contains relative
names only. A receipt confirms preparation of the pinned FMLPaths transform,
not a loaded world or compatibility of arbitrary mod code.
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
from dataclasses import dataclass, field
from pathlib import Path

from . import execution_neoforge, lifecycle, run_manifest

FORMAT = "BlockHarborExecutionMods/1"
RECEIPT_FORMAT = "BlockHarborExecutionModsReceipt/1"
ADAPTER = "neoforge-1.21.1-21.1.267-fml-4.0.45/1"
AGENT = "a/mod-route.jar"
CONFIG = "a/route.conf"
RECEIPT = "mod-route.receipt"
MODS = "m"
LOADER = "libraries/net/neoforged/fancymodloader/loader/4.0.45/loader-4.0.45.jar"
LOADER_SHA256 = "8390398e67df23e72d85ed809685be2752c8ec545b7cbb6ad4b70fdc81e4dcd4"
CLASS_SHA256 = "a1256c2f348cccb538eb340425edbfb4d1773019567186f3916d3d17f1f985b8"
MAX_CONFIG = 32768
MAX_AGENT = 256 * 1024


def _error(message):
    return ValueError("Закрепление модов запуска: " + message)


def _bytes(path, maximum):
    output = io.BytesIO()
    hashes = run_manifest._read_file(path, output=output, maximum=maximum, private=True)
    return output.getvalue(), hashes


def _encode(path):
    value = str(path)
    if (not path.is_absolute() or path != Path(os.path.normpath(value))
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise _error("путь адаптера не поддерживается.")
    return base64.b64encode(value.encode("utf-8")).decode("ascii")


def eligible(runtime, inputs, command, rows):
    """Reject unsupported forms before requesting a strict capture capability."""
    if not execution_neoforge.supports_runtime(runtime):
        return False
    loaders = [row for row in rows if row["sourcePath"] == LOADER]
    if not loaders:
        return False
    if len(loaders) != 1 or loaders[0]["sha256"] != LOADER_SHA256:
        raise _error("загрузчик не совпадает с проверенной версией.")
    # The JVM splits -javaagent at the first '='. There is no portable escaping
    # for that character inside the agent JAR name.
    if "=" in str(inputs / AGENT):
        return False
    if any(arg.startswith("-Djava.security.manager") for arg in command):
        return False
    main = command.index(execution_neoforge.MAIN_CLASS)
    game = command[main + 1:]
    return game.count("--gameDir") == 1 and not any(arg.startswith("--gameDir=") for arg in game)


def _owned_agent():
    root = Path(__file__).absolute().parent.parent
    raw, _ = _bytes(root / "launcher/execution_mod_agent.json", 64 * 1024)
    from .execution_revision import _json
    value = _json(raw)
    if (not isinstance(value, dict)
            or set(value) != {"format", "javaRelease", "file", "size", "sha256", "sha512", "sourceSha256"}
            or value["format"] != "BlockHarborExecutionModAgent/1"
            or type(value["javaRelease"]) is not int or value["javaRelease"] != 21
            or value["file"] != "bundled/execution/blockharbor-mod-route.jar"
            or type(value["size"]) is not int or not 0 < value["size"] <= MAX_AGENT
            or not isinstance(value["sourceSha256"], dict) or not value["sourceSha256"]):
        raise _error("описание собственного адаптера повреждено.")
    data, hashes = _bytes(root / value["file"], MAX_AGENT)
    if any(hashes[key] != value[key] for key in ("size", "sha256", "sha512")):
        raise _error("собственный адаптер повреждён.")
    return data, value["file"]


@dataclass(frozen=True)
class RoutePlan:
    inputs: Path = field(repr=False)
    command: tuple[str, ...] = field(repr=False)
    loader: str
    agent_source: str
    agent: bytes = field(repr=False)
    config: bytes = field(repr=False)

    @property
    def byte_count(self):
        return len(self.agent) + len(self.config)

    @property
    def manifest(self):
        return {"adapterId": ADAPTER, "agent": AGENT, "configuration": CONFIG,
                "receipt": RECEIPT, "loader": self.loader,
                "loaderSha256": LOADER_SHA256, "classSha256": CLASS_SHA256}

    def copy(self):
        from .execution_revision import _path, _write
        rows = []
        for name, source, kind, raw in (
                (AGENT, self.agent_source, "mod-adapter", self.agent),
                (CONFIG, "generated/mod-route.conf", "mod-route-config", self.config)):
            lifecycle.check()
            _write(_path(self.inputs, name, create=True), raw)
            rows.append({"path": name, "sourcePath": source, "kind": kind,
                         "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
                         "sha512": hashlib.sha512(raw).hexdigest()})
        return rows


def plan(inputs, command, rows, *, instance):
    inputs, instance = Path(inputs), Path(instance)
    matches = [row for row in rows if row["sourcePath"] == LOADER]
    if len(matches) != 1 or matches[0]["sha256"] != LOADER_SHA256:
        raise _error("загрузчик не совпадает с проверенной версией.")
    loader = matches[0]["path"]
    game = command[command.index(execution_neoforge.MAIN_CLASS) + 1:]
    if game[game.index("--gameDir") + 1] != str(instance):
        raise _error("команда относится к другой папке сборки.")
    receipt = inputs.parent / RECEIPT
    if os.path.lexists(receipt):
        raise _error("подтверждение адаптера уже существует.")
    config = (FORMAT + "\nmods=" + _encode(inputs / MODS) + "\nloader="
              + _encode(inputs / loader) + "\nreceipt=" + _encode(receipt) + "\n").encode("ascii")
    if len(config) > MAX_CONFIG:
        raise _error("описание адаптера превышает допустимый размер.")
    data, source = _owned_agent()
    selected = (command[0], "-javaagent:" + str(inputs / AGENT) + "=" + str(inputs / CONFIG), *command[1:])
    return RoutePlan(inputs, selected, loader, source, data, config)


def confirmed(directory):
    """A small, run-bound receipt; absence never widens the displayed scope."""
    directory = Path(directory)
    try:
        config, _ = _bytes(directory / "inputs" / CONFIG, MAX_CONFIG)
        lines = config.decode("ascii").split("\n")
        if (len(lines) != 5 or lines[0] != FORMAT or lines[4] != ""
                or not lines[1].startswith("mods=") or not lines[2].startswith("loader=")
                or not lines[3].startswith("receipt=")):
            return False
        values = []
        for line, prefix in zip(lines[1:4], ("mods=", "loader=", "receipt=")):
            encoded = line[len(prefix):]
            decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
            path = Path(decoded)
            if _encode(path) != encoded:
                return False
            values.append(path)
        mods, loader, receipt = values
        inputs = directory / "inputs"
        if (mods != inputs / MODS or receipt != directory / RECEIPT
                or not loader.is_relative_to(inputs) or loader.name != "loader-4.0.45.jar"
                or loader.is_relative_to(mods) or loader.is_relative_to(inputs / "a")):
            return False
        run_manifest._ordinary(inputs, directory=True)
        run_manifest._ordinary(mods, directory=True)
        run_manifest._ordinary(loader, private=True)
        raw, _ = _bytes(receipt, MAX_CONFIG)
        return raw == (RECEIPT_FORMAT + "\n" + lines[1] + "\n" + lines[2] + "\n").encode("ascii")
    except (OSError, ValueError, UnicodeError, IndexError):
        return False
