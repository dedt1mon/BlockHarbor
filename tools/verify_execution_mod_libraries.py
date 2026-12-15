"""Verify M1g's library policy against the actual official Windows recipe.

The exact installer profile and Minecraft metadata are authenticated before
the production inheritance/platform helpers select their libraries. Every
selected artifact is downloaded only from its pinned official URL and checked
against the authenticated size/hash. This gate does not run Minecraft or its
installer-generated game payloads. The client alias is excluded by the real
Bootstrap ignoreList; those generated payloads are covered by the native FML
recipe gate, not represented as downloaded libraries here.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch
from urllib.request import Request, urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import bundled_loaders, execution_mods, execution_neoforge, game, run_manifest
from tools import smoke_neoforge_execution as neo

BASE_URL = "https://piston-meta.mojang.com/v1/packages/4ff15ed09cdf54e6fc68fed9f24ac0b6a5cad437/1.21.1.json"
BASE_SHA1 = "4ff15ed09cdf54e6fc68fed9f24ac0b6a5cad437"
BASE_SHA256 = "41ffb7479ad33680d8c0f0bdba31c45cd0ab418cf6bfa91cce07f5497866abf1"
BASE_SIZE = 38472
INSTALLER_SHA256 = "25bbe66e82205abeccdfd23bdac61e6a8e9ff1333885f3c9f31d392a5ec97e60"
PROFILE_SHA256 = "cba7cf63090340ba32670ac337652581a031168effee00b4a629039484ebfd34"
MOJANG = "https://libraries.minecraft.net/"


def _verified(path, entry):
    raw = Path(path).read_bytes()
    if len(raw) != entry["size"] or hashlib.sha1(raw, usedforsecurity=False).hexdigest() != entry["sha1"]:
        raise ValueError("Official library failed authenticated size/hash: " + entry["path"])
    return raw


def _mojang(entry, cache):
    if (entry["url"] != MOJANG + entry["path"] or not 0 < entry["size"] <= 64 * 1024**2
            or any(part in ("", ".", "..") for part in entry["path"].split("/"))
            or "\\" in entry["path"]):
        raise ValueError("Unsupported official artifact URL")
    path = cache / ("profile-" + entry["sha1"])
    if path.is_file():
        _verified(path, entry)
        return path
    with urlopen(Request(entry["url"], headers={"User-Agent": "BlockHarbor-owned-acceptance/1"}), timeout=45) as response:
        if response.status != 200 or response.url != entry["url"]:
            raise ValueError("Official library download changed origin")
        raw = response.read(entry["size"] + 1)
    if len(raw) != entry["size"] or hashlib.sha1(raw, usedforsecurity=False).hexdigest() != entry["sha1"]:
        raise ValueError("Official library download failed size/hash")
    with tempfile.NamedTemporaryFile(dir=cache, prefix="library-", suffix=".part", delete=False) as output:
        temporary = Path(output.name)
        output.write(raw)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _base(cache):
    path = cache / ("metadata-" + BASE_SHA256)
    if path.is_file():
        raw = path.read_bytes()
    else:
        with urlopen(Request(BASE_URL, headers={"User-Agent": "BlockHarbor-owned-acceptance/1"}), timeout=45) as response:
            if response.status != 200 or response.url != BASE_URL:
                raise ValueError("Minecraft metadata changed origin")
            raw = response.read(BASE_SIZE + 1)
    if (len(raw) != BASE_SIZE or hashlib.sha256(raw).hexdigest() != BASE_SHA256
            or hashlib.sha1(raw, usedforsecurity=False).hexdigest() != BASE_SHA1):
        raise ValueError("Minecraft metadata differs from reviewed pin")
    path.write_bytes(raw)
    value = json.loads(raw)
    if value.get("id") != "1.21.1":
        raise ValueError("Minecraft metadata changed version")
    return value


def verify(cache, output, *, write_catalog=False):
    cache = Path(cache).resolve()
    cache.mkdir(parents=True, exist_ok=True)
    base = _base(cache)
    version, _modules, _paths, _proof = neo._upstream(cache)
    lock = bundled_loaders.load_manifest()
    known = {row["path"]: row for row in lock["files"] if row["kind"] == "library"}
    installer = next(row for row in lock["files"] if row["kind"] == "installer")
    installer_path = neo._fetch(installer, cache, ROOT / "bundled" / lock["directory"])
    if hashlib.sha256(installer_path.read_bytes()).hexdigest() != INSTALLER_SHA256:
        raise ValueError("NeoForge installer differs from reviewed pin")
    with zipfile.ZipFile(installer_path) as archive:
        if hashlib.sha256(archive.read("version.json")).hexdigest() != PROFILE_SHA256:
            raise ValueError("NeoForge profile differs from reviewed pin")
    with tempfile.TemporaryDirectory(prefix="blockharbor-library-policy-") as temporary:
        work = Path(temporary).resolve()
        for identifier, value in (("1.21.1", base), (execution_neoforge.RUNTIME["installedId"], version)):
            path = work / "versions" / identifier / (identifier + ".json")
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(value), encoding="utf-8")
        with patch("platform.system", return_value="Windows"), patch("platform.architecture", return_value=("64bit", "")):
            inherited = game._launch_metadata(work, execution_neoforge.RUNTIME["installedId"])
            selected = game._library_files(work, inherited)
        entries = {path.relative_to(work / "libraries").as_posix(): entry for path, entry in selected}

        def fetch(item):
            name, entry = item
            if name in known:
                artifact = neo._fetch(known[name], cache, ROOT / "bundled" / lock["directory"])
            else:
                artifact = _mojang(entry, cache)
            raw = _verified(artifact, entry)
            return name, artifact, {"path": "libraries/" + name, "size": len(raw),
                                    "sha1": hashlib.sha1(raw, usedforsecurity=False).hexdigest(),
                                    "sha256": hashlib.sha256(raw).hexdigest()}

        with ThreadPoolExecutor(max_workers=6) as pool:
            fetched = list(pool.map(fetch, sorted(entries.items())))
        extras = []
        rows = []
        inputs = work / "inputs"
        inputs.mkdir()
        for index, (name, artifact, proof) in enumerate(fetched):
            data = artifact.read_bytes()
            if name not in known:
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    if not execution_mods._archive_policy(archive, class_path=True):
                        extras.append(proof)
            target = inputs / "j" / f"{index:04d}" / Path(name).name
            target.parent.mkdir(parents=True)
            shutil.copyfile(artifact, target)
            rows.append({"path": target.relative_to(inputs).as_posix(), "sourcePath": "libraries/" + name,
                         "kind": "library", "size": proof["size"], "sha256": proof["sha256"],
                         "sha512": hashlib.sha512(data).hexdigest()})
        catalog = {"format": execution_mods.LIBRARY_FORMAT, "runtime": dict(execution_neoforge.RUNTIME),
                   "provenance": {"minecraft": {"url": BASE_URL, "sha1": BASE_SHA1, "sha256": BASE_SHA256,
                                                 "size": BASE_SIZE},
                                  "neoforge": {"installerSha256": INSTALLER_SHA256, "member": "version.json",
                                               "memberSha256": PROFILE_SHA256}},
                   "files": sorted(extras, key=lambda row: row["path"])}
        raw_catalog = (json.dumps(catalog, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if write_catalog:
            execution_mods.LIBRARY_CATALOG.write_bytes(raw_catalog)
        elif execution_mods.LIBRARY_CATALOG.read_bytes() != raw_catalog:
            raise ValueError("Library exception catalog differs from actual pinned official recipe")
        if not execution_mods.policy_for_libraries(rows, inputs):
            raise ValueError("Actual official Windows classpath declined M1g")
        report = {"schema": 1, "status": "passed", "scope": "artifact-backed-selected-libraries",
                  "runtime": dict(execution_neoforge.RUNTIME),
                  "platform": "Windows x64", "selectedLibraries": len(rows),
                  "selectedBytes": sum(row["size"] for row in rows),
                  "generatedGamePayloads": "not-materialized",
                  "excludedGeneratedInputs": ["client-srg", "client-extra", "neoforge-client"],
                  "stockExceptionFiles": len(extras), "catalogSha256": hashlib.sha256(raw_catalog).hexdigest(),
                  "sourceHashes": {"launcher/execution_mods.py": hashlib.sha256((ROOT / "launcher/execution_mods.py").read_bytes()).hexdigest(),
                                   "tools/verify_execution_mod_libraries.py": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()},
                  "provenance": catalog["provenance"], "libraries": [proof for _name, _path, proof in fetched]}
        output = Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print("PASS: official Windows artifact-backed selected libraries accepted; "
              + f"{len(rows)} libraries, {len(extras)} additional pinned module/provider exceptions")
        print("Catalog SHA-256: " + report["catalogSha256"])
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / "artifacts/execution-mod-library-objects")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--write-catalog", action="store_true")
    args = parser.parse_args()
    verify(args.cache, args.output, write_catalog=args.write_catalog)


if __name__ == "__main__":
    main()
