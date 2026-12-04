#!/usr/bin/env python3
"""Collect exact-source platform evidence before the Windows release is published.

Only the standalone Linux TEST bundle is a public installer. Safe diagnostics
are retained in the verified Actions artifact by prepare_release_downloads.py.
The internal Mac
DMG is verified in a temporary directory, then discarded. Loopback repositories,
descriptors, keys and arbitrary artifact contents never become release assets.
GitHub CLI owns authentication and redirects; credentials and signed URLs are
never copied into Python HTTP requests or printed.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlencode, urlsplit
import zipfile

REPOSITORY = "dedt1mon/BlockHarbor"
APP_ID = "io.github.dedt1mon.BlockHarbor"
RUNTIME_REPO = "https://dl.flathub.org/repo/flathub.flatpakrepo"
MAX_WAIT = 2100
MAX_ARCHIVE = 384 * 1024**2
MAX_EXPANDED = 768 * 1024**2
MAX_MEMBER = 256 * 1024**2
MAX_JSON = 2 * 1024**2
MAX_ENTRIES = 64
MAX_API = 4 * 1024**2
MANIFEST = "platform-release-assets.json"
WORKFLOWS = {
    "linux": {"file": "flatpak.yml", "job": "local-update",
              "artifact": "BlockHarbor-linux-x86_64-internal-verification"},
    "macos": {"file": "macos.yml", "job": "apple-silicon",
              "artifact": "BlockHarbor-macOS-arm64-internal-{sha}"},
}
LINUX_REPORTS = (
    "after/flatpak-build.json", "before/flatpak-build.json",
    "flatpak-update-smoke.json", "flatpak-backend-smoke.json",
    "flatpak-native-host-smoke.json", "flatpak-standalone-install-smoke.json",
)
MAC_REPORTS = (
    "BlockHarbor-macOS/macos-build-report.json",
    "BlockHarbor-macOS/backend-smoke.json",
    "BlockHarbor-macOS/cocoa-smoke.json",
    "macos-source-initialization.json",
)
BACKEND_CHECKS = (
    "packagedMainStartup", "authenticatedState", "unauthenticatedStateDenied",
    "expectedVersion", "expectedUpdateProvider", "starterProfile",
    "productionStaticAssets", "freshDataCreated", "starterPersisted",
    "ownSessionReleased", "boundedCleanShutdown", "temporaryDataRemoved",
)


class CollectionError(ValueError):
    """A bounded, public failure message, without raw provider diagnostics."""


def require(condition, message):
    if not condition:
        raise CollectionError(message)


def positive_int(value):
    return type(value) is int and value > 0


def digest_text(value, length=64):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{" + str(length) + "}", value) is not None


def digest_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024**2), b""):
            digest.update(block)
    return digest.hexdigest()


def strict_json(data):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "Duplicate JSON keys in platform evidence")
            result[key] = value
        return result

    def invalid_constant(_value):
        raise CollectionError("Non-finite JSON value in platform evidence")

    try:
        return json.loads(data, object_pairs_hook=pairs, parse_constant=invalid_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise CollectionError("Invalid JSON platform evidence") from None


def timestamp(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(result.tzinfo is not None, "Platform timestamps must include a timezone")
        return result
    except (AttributeError, TypeError, ValueError):
        raise CollectionError("Invalid platform evidence timestamp") from None


class Expected:
    def __init__(self, repository, sha, branch, version):
        require(repository == REPOSITORY, "Only the BlockHarbor repository is supported")
        require(digest_text(sha, 40), "A complete lowercase source SHA is required")
        require(isinstance(branch, str) and len(branch) <= 200
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", branch)
                and ".." not in branch and "//" not in branch
                and (branch == "main" or branch.startswith("preview/")
                     or re.fullmatch(r"feature/platform-installers-[A-Za-z0-9._-]+", branch)),
                "The branch is not an authorized release candidate branch")
        require(isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version),
                "A stable three-component version is required")
        self.repository, self.sha, self.branch, self.version = repository, sha, branch, version

    def assets(self):
        return [
            f"BlockHarbor-{self.version}-linux-x86_64-test.flatpak",
            f"BlockHarbor-{self.version}-platform-testing-README.txt",
            f"BlockHarbor-{self.version}-platform-evidence.zip",
            f"BlockHarbor-{self.version}-platform-SHA256SUMS.txt",
        ]


class GitHub:
    def __init__(self, deadline):
        self.deadline = deadline

    def remaining(self, maximum=60):
        left = self.deadline - time.monotonic()
        require(left > 0, "Timed out collecting exact-source platform evidence")
        return min(maximum, left)

    def command(self, endpoint):
        # No shell, arbitrary URLs, auth header construction, or HTTP redirects
        # in this script. Explicit host also prevents GH_HOST from changing origin.
        return ["gh", "api", "--hostname", "github.com", "--method", "GET",
                "-H", "X-GitHub-Api-Version: 2022-11-28", endpoint]

    @staticmethod
    def environment():
        environment = dict(os.environ)
        environment.pop("GH_DEBUG", None)
        environment.pop("DEBUG", None)
        environment["GH_PROMPT_DISABLED"] = "1"
        return environment

    def read(self, endpoint):
        try:
            result = subprocess.run(self.command(endpoint), stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=self.environment(),
                                    timeout=self.remaining(), check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise CollectionError("GitHub metadata request failed or timed out") from None
        require(result.returncode == 0, "GitHub metadata request failed")
        require(len(result.stdout) <= MAX_API, "GitHub metadata exceeds its size limit")
        data = strict_json(result.stdout)
        require(isinstance(data, dict), "GitHub returned an unexpected metadata shape")
        return data

    def download(self, artifact, destination):
        endpoint = f"repos/{REPOSITORY}/actions/artifacts/{artifact['id']}/zip"
        # stdout goes straight to a binary file, including on Windows. In
        # particular it must never pass through PowerShell text redirection.
        try:
            with Path(destination).open("xb") as target:
                process = subprocess.Popen(self.command(endpoint), stdout=target,
                                           stderr=subprocess.DEVNULL, env=self.environment())
                started = time.monotonic()
                try:
                    while process.poll() is None:
                        require(time.monotonic() - started < 180 and self.remaining(180) > 0,
                                "GitHub artifact download timed out")
                        require(Path(destination).stat().st_size <= artifact["size_in_bytes"],
                                "GitHub artifact exceeds its declared size")
                        time.sleep(min(0.1, self.remaining()))
                    require(process.returncode == 0, "GitHub artifact download failed")
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            raise CollectionError("GitHub artifact download failed or timed out") from None
        verify_archive_bytes(destination, artifact)


def run_endpoint(expected, spec):
    query = urlencode({"head_sha": expected.sha, "branch": expected.branch,
                       "event": "push", "per_page": 100})
    return f"repos/{REPOSITORY}/actions/workflows/{spec['file']}/runs?{query}"


def select_run(payload, expected, spec):
    rows = payload.get("workflow_runs")
    require(isinstance(rows, list) and payload.get("total_count") == len(rows)
            and len(rows) <= 100, "Workflow run results are incomplete or malformed")
    if not rows:
        return None
    for row in rows:
        require(isinstance(row, dict)
                and row.get("path") == ".github/workflows/" + spec["file"]
                and row.get("head_sha") == expected.sha
                and row.get("head_branch") == expected.branch and row.get("event") == "push"
                and row.get("repository", {}).get("full_name") == REPOSITORY
                and row.get("head_repository", {}).get("full_name") == REPOSITORY
                and positive_int(row.get("repository", {}).get("id"))
                and row["head_repository"].get("id") == row["repository"]["id"]
                and positive_int(row.get("id")) and positive_int(row.get("run_attempt")),
                "Workflow provenance does not match the requested source push")
    # Never fall back to an older successful run if a newer one failed or is
    # still running. Re-runs retain their ID but advance run_attempt.
    selected = max(rows, key=lambda row: (row["id"], row["run_attempt"]))
    if selected.get("status") == "completed":
        require(selected.get("conclusion") == "success", "A required platform workflow did not succeed")
    else:
        require(selected.get("status") in {"queued", "in_progress", "waiting", "pending", "requested"},
                "A required platform workflow has an unknown status")
    return selected


def wait_for_runs(client, expected, deadline, *, clock=time.monotonic, sleep=time.sleep):
    while True:
        require(clock() < deadline, "Timed out waiting for exact-source platform workflows")
        runs = {platform: select_run(client.read(run_endpoint(expected, spec)), expected, spec)
                for platform, spec in WORKFLOWS.items()}
        if all(run is not None and run["status"] == "completed" for run in runs.values()):
            return runs
        print("Waiting for successful Linux and macOS workflows for the exact source push.", flush=True)
        sleep(min(30, max(0, deadline - clock())))


def verified_job(client, run, spec):
    payload = client.read(f"repos/{REPOSITORY}/actions/runs/{run['id']}/attempts/"
                          f"{run['run_attempt']}/jobs?per_page=100")
    jobs = payload.get("jobs")
    require(isinstance(jobs, list) and len(jobs) <= 100 and payload.get("total_count") == len(jobs),
            "Workflow job results are incomplete or malformed")
    matches = [job for job in jobs if isinstance(job, dict) and job.get("name") == spec["job"]]
    require(len(matches) == 1, "The current workflow attempt has no unique native packaging job")
    job = matches[0]
    require(job.get("run_id") == run["id"] and job.get("head_sha") == run["head_sha"]
            and job.get("status") == "completed" and job.get("conclusion") == "success",
            "The current native packaging job did not succeed for this source")
    require(timestamp(job.get("started_at")) <= timestamp(job.get("completed_at")),
            "Native packaging job timestamps are inconsistent")
    return job


def select_artifact(payload, run, job, spec, expected):
    artifacts = payload.get("artifacts")
    require(isinstance(artifacts, list) and payload.get("total_count") == len(artifacts)
            and len(artifacts) <= 100, "Artifact results are incomplete or malformed")
    name = spec["artifact"].format(sha=expected.sha)
    started, completed = timestamp(job["started_at"]), timestamp(job["completed_at"])
    # GitHub retains same-name artifacts from earlier attempts of a rerun.
    # Select within the current successful job, never by highest artifact ID
    # or by falling back to a stale attempt after a current candidate fails.
    named = [item for item in artifacts if isinstance(item, dict) and item.get("name") == name]
    matches = [item for item in named if started <= timestamp(item.get("created_at")) <= completed]
    require(len(matches) == 1, "The current native job has no unique expected artifact")
    artifact = matches[0]
    workflow = artifact.get("workflow_run", {})
    require(positive_int(artifact.get("id")) and artifact.get("expired") is False
            and positive_int(artifact.get("size_in_bytes")) and artifact["size_in_bytes"] <= MAX_ARCHIVE
            and isinstance(artifact.get("digest"), str)
            and re.fullmatch(r"sha256:[0-9a-f]{64}", artifact["digest"])
            and workflow.get("id") == run["id"]
            and workflow.get("head_sha") == expected.sha
            and workflow.get("head_branch") == expected.branch
            and workflow.get("repository_id") == run["repository"]["id"]
            and workflow.get("head_repository_id") == run["repository"]["id"],
            "Artifact provenance, digest, expiry or size is invalid")
    created = timestamp(artifact.get("created_at"))
    require(timestamp(job["started_at"]) <= created <= timestamp(job["completed_at"]),
            "Artifact was not produced by the successful current native job")
    return artifact


def verify_archive_bytes(path, artifact):
    path = Path(path)
    require(not path.is_symlink() and path.is_file()
            and path.stat().st_size == artifact["size_in_bytes"]
            and path.stat().st_size <= MAX_ARCHIVE, "Artifact ZIP size differs from GitHub metadata")
    require("sha256:" + digest_file(path) == artifact["digest"],
            "Artifact ZIP SHA-256 differs from GitHub metadata")


def safe_zip_name(name):
    require(isinstance(name, str) and len(name) <= 240
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", name) is not None,
            "Artifact ZIP contains an unsafe path")
    pieces = name.rstrip("/").split("/")
    for piece in pieces:
        require(piece not in {"", ".", ".."} and not piece.endswith(".")
                and not re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", piece),
                "Artifact ZIP contains an unsafe path")
    return name.rstrip("/").casefold()


@contextmanager
def checked_zip(path):
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            require(0 < len(entries) <= MAX_ENTRIES, "Artifact ZIP entry count exceeds its limit")
            total, seen, files = 0, set(), set()
            for entry in entries:
                require(entry.orig_filename == entry.filename, "Artifact ZIP contains a truncated filename")
                name = safe_zip_name(entry.filename)
                require(name not in seen, "Artifact ZIP contains duplicate or aliased filenames")
                seen.add(name)
                mode = stat.S_IFMT(entry.external_attr >> 16)
                require(mode in {0, stat.S_IFREG, stat.S_IFDIR}
                        and (mode != stat.S_IFDIR or entry.is_dir())
                        and not entry.flag_bits & 1
                        and entry.compress_type in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED},
                        "Artifact ZIP contains a link, special file or unsupported encoding")
                require(0 <= entry.file_size <= MAX_MEMBER
                        and (not entry.is_dir() or entry.file_size == 0),
                        "Artifact ZIP member exceeds its limit")
                total += entry.file_size
                require(total <= MAX_EXPANDED, "Artifact ZIP expanded size exceeds its limit")
                if not entry.is_dir():
                    files.add(name)
            for name in seen:
                parents = name.split("/")[:-1]
                require(not any("/".join(parents[:count]) in files
                                for count in range(1, len(parents) + 1)),
                        "Artifact ZIP has conflicting file and directory paths")
            yield archive
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError):
        raise CollectionError("Artifact ZIP is corrupt or unsupported") from None


def report(archive, name):
    try:
        member = archive.getinfo(name)
    except KeyError:
        raise CollectionError("Required platform report is missing: " + name) from None
    require(not member.is_dir() and member.file_size <= MAX_JSON, "Platform report exceeds its size limit")
    value = strict_json(archive.read(member))
    require(isinstance(value, dict) and type(value.get("schema")) is int and value["schema"] == 1,
            "Platform report has an unsupported schema: " + name)
    return value


def fields(value, expected, message):
    require(isinstance(value, dict)
            and all(key in value and type(value[key]) is type(item) and value[key] == item
                    for key, item in expected.items()), message)


def passed(value, *, kind=None, scope=None, checks=()):
    fields(value, {"status": "PASS"}, "A required platform report did not pass")
    if kind is not None:
        fields(value, {"kind": kind}, "Platform report kind is incorrect")
    if scope is not None:
        fields(value, {"scope": scope}, "Platform report scope is incorrect")
    fields(value.get("checks", {}), dict.fromkeys(checks, "PASS"), "A required platform check did not pass")


def package_identity(value, expected, label):
    fields(value, {"appId": APP_ID, "version": expected.version, "sourceCommit": expected.sha,
                   "sourceDirty": False, "architecture": "x86_64", "branch": "test",
                   "distribution": "flatpak-test", "buildLabel": label},
           "Linux package identity differs from the requested release source")


def verify_member(archive, name, receipt, *, size_field, destination=None):
    fields(receipt, {"file": name.rsplit("/", 1)[-1]}, "Packaged filename differs from the expected asset")
    require(positive_int(receipt.get(size_field)) and receipt[size_field] <= MAX_MEMBER
            and digest_text(receipt.get("sha256")), "Packaged file receipt is invalid")
    try:
        member = archive.getinfo(name)
    except KeyError:
        raise CollectionError("Required packaged file is missing") from None
    require(not member.is_dir() and member.file_size == receipt[size_field],
            "Packaged file size differs from its receipt")
    digest = hashlib.sha256()
    size = 0
    target = Path(destination).open("xb") if destination is not None else None
    try:
        with archive.open(member) as source:
            for block in iter(lambda: source.read(1024**2), b""):
                size += len(block)
                require(size <= receipt[size_field], "Packaged file exceeds its declared size")
                digest.update(block)
                if target is not None:
                    target.write(block)
    finally:
        if target is not None:
            target.close()
    require(size == receipt[size_field] and digest.hexdigest() == receipt["sha256"],
            "Packaged file SHA-256 differs from its receipt")


def validate_linux(archive, expected, stage):
    reports = {name: report(archive, name) for name in LINUX_REPORTS}
    build, before, update, backend, native, standalone = (reports[name] for name in LINUX_REPORTS)
    package_identity(build, expected, "update-probe-after")
    package_identity(before, expected, "update-probe-before")
    fields(build.get("validation", {}), {"packageBuild": "PASS"}, "Linux package build did not pass")
    commit, old = build.get("ostreeCommit"), build.get("previousCommit")
    require(digest_text(commit) and digest_text(old) and commit != old and before.get("ostreeCommit") == old,
            "The Linux installed package did not advance to the verified build")
    channel = build.get("channel", {})
    fields(channel, {"appId": APP_ID, "branch": "test", "architecture": "x86_64",
                     "collectionId": APP_ID + ".Test", "localTestOnly": True},
           "Linux test channel identity is incorrect")
    require(before.get("channel") == channel
            and re.fullmatch(r"[0-9A-F]{40}|[0-9A-F]{64}", channel.get("gpgFingerprint", "")),
            "Linux test update changed its signing identity")
    try:
        url = urlsplit(channel.get("url", ""))
        valid_url = (url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost", "::1"}
                     and url.port is not None and 1 <= url.port <= 65535 and url.path == "/"
                     and not url.username and not url.password and not url.query and not url.fragment)
    except ValueError:
        valid_url = False
    require(valid_url, "Expected the isolated local verification channel")
    require(digest_text(build.get("runtimeCommit")) and digest_text(build.get("sdkCommit")),
            "Linux runtime and SDK commit evidence is missing")
    sources = build.get("sourceFiles", {})
    require(isinstance(sources, dict) and all(name in sources for name in ("main.py", "launcher/version.py"))
            and all(digest_text(value) for value in sources.values()), "Linux source file hashes are missing")
    passed(update, kind="local-signed-flatpak-update")
    fields(update, {"appId": APP_ID, "publicChannel": False, "oldCommit": old, "newCommit": commit,
                    "repositoryUrl": channel["url"], "gpgFingerprint": channel["gpgFingerprint"]},
           "Linux update evidence differs from the package")
    for phase, label in (("before", "update-probe-before"), ("after", "update-probe-after")):
        sample = update.get(phase, {})
        package_identity(sample.get("package", {}), expected, label)
        fields(sample, {"hostHomeDenied": True}, "Linux sandbox did not deny host home access")
    fixtures = update["before"].get("fixtureHashes", {})
    require(isinstance(fixtures, dict) and len(fixtures) >= 3
            and all(digest_text(value) for value in fixtures.values())
            and fixtures == update["after"].get("fixtureHashes")
            and update["before"].get("dataRoot")
            and update["before"]["dataRoot"] == update["after"].get("dataRoot"),
            "Linux settings, instance or world fixture data changed during update")
    passed(backend, kind="packaged-backend-and-production-assets", checks=BACKEND_CHECKS)
    fields(backend, {"publicChannel": False, "architecture": "x86_64", "provider": "flatpak",
                     "expectedVersion": expected.version, "ostreeCommit": commit},
           "Linux packaged backend tested a different package")
    passed(native, kind="installed-flatpak-native-host", checks=(
        "installedSecondPackage", "packagedDesktopDispatch", "nativeWindowReady",
        "loopbackJavaScript", "commandsAndCleanExit"))
    fields(native, {"appId": APP_ID, "publicChannel": False, "architecture": "x86_64",
                    "ostreeCommit": commit, "exitCode": 0}, "Linux native host tested a different package")
    passed(standalone, kind="standalone-flatpak-install", checks=(
        "bundleDigest", "loopbackRepositoryStopped", "ordinaryConsumerInstall",
        "gpgVerificationRetained", "expectedCommit", "installedPackageRead"))
    fields(standalone, {"appId": APP_ID, "publicChannel": False, "origin": None,
                        "sourceCommit": expected.sha, "installedCommit": commit,
                        "localRepositoryStopped": True, "installationIsolated": True},
           "Linux standalone installation evidence is incomplete")
    package_identity(standalone.get("installedPackage", {}), expected, "update-probe-after")
    fields(standalone.get("signatureVerification", {}),
           {"origin": None, "gpgVerify": True, "gpgVerifySummary": True},
           "Linux standalone installation lost signature verification or acquired an update URL")
    fields(standalone.get("bundleMetadata", {}),
           {"appId": APP_ID, "architecture": "x86_64", "branch": "test", "commit": commit,
            "origin": None, "runtimeRepo": RUNTIME_REPO}, "Linux bundle metadata differs from the tested package")
    require(standalone.get("bundle") == build.get("bundle"), "Linux standalone bundle receipt differs")
    bundle_name = expected.assets()[0]
    verify_member(archive, "after/" + bundle_name, build.get("bundle", {}),
                  size_field="bytes", destination=Path(stage) / bundle_name)
    return reports


def validate_macos(archive, expected):
    reports = {name: report(archive, name) for name in MAC_REPORTS}
    build, backend, cocoa, source = (reports[name] for name in MAC_REPORTS)
    fields(build, {"applicationId": APP_ID, "version": expected.version, "architecture": "arm64",
                   "sourceCommit": expected.sha, "sourceDirty": False, "mode": "internal",
                   "cleanMacAcceptance": "NOT_RUN", "publicReleaseEligible": False,
                   "developerIdTeam": None, "appNotarization": None, "dmgNotarization": None},
           "macOS internal build identity or publication boundary is incorrect")
    require(isinstance(build.get("nativeBinariesVerified"), list) and build["nativeBinariesVerified"],
            "macOS native architecture verification is missing")
    passed(backend, kind="packaged-backend-and-production-assets", checks=BACKEND_CHECKS)
    fields(backend, {"publicChannel": False, "architecture": "arm64", "provider": "macos",
                     "expectedVersion": expected.version}, "macOS backend tested a different package")
    passed(cocoa, scope="frozen-cocoa-host-only", checks=(
        "frozenDesktopDispatch", "nativeWindowReady", "loopbackJavaScript", "commandsAndCleanExit"))
    passed(source, scope="source-cocoa-initialization-only", checks=(
        "sourceDesktopDispatch", "nativeWindowReady", "commandsAndCleanExit"))
    fields(source.get("checks", {}), {"loopbackJavaScript": "NOT_RUN"},
           "Source Cocoa initialization scope changed unexpectedly")
    for receipt in (cocoa, source):
        fields(receipt, {"architecture": "arm64", "exitCode": 0}, "macOS native host did not exit cleanly")
    name = f"BlockHarbor-{expected.version}-macOS-arm64-INTERNAL.dmg"
    # Hash directly from the archive. There is intentionally no DMG destination.
    verify_member(archive, "BlockHarbor-macOS/" + name, build.get("dmg", {}), size_field="size")
    return reports


def evidence_identity(run, artifact, spec):
    return {"workflow": ".github/workflows/" + spec["file"], "event": "push",
            "runId": run["id"], "runAttempt": run["run_attempt"],
            "runUrl": f"https://github.com/{REPOSITORY}/actions/runs/{run['id']}",
            "artifactId": artifact["id"], "artifactName": artifact["name"],
            "artifactBytes": artifact["size_in_bytes"], "artifactDigest": artifact["digest"],
            "artifactUrl": f"https://github.com/{REPOSITORY}/actions/runs/{run['id']}/artifacts/{artifact['id']}"}


def testing_readme(expected, provenance):
    bundle, _readme, _evidence, sums = expected.assets()
    return f"""BlockHarbor {expected.version}: Linux TEST и состояние macOS

Исходный коммит: {expected.sha}

LINUX x86-64 — ТЕСТОВЫЙ ОТДЕЛЬНЫЙ ПАКЕТ
Файл: {bundle}
Постоянный ID: {APP_ID}; ветка: test; среда: GNOME 49.
Установка: flatpak install --user ./{bundle}
Запуск: flatpak run {APP_ID}
Нужны установленный Flatpak и доступная среда GNOME 49 либо сеть для её загрузки.
Проверка файлов: sha256sum -c {sums}

В CI прошли сборка, установка и обновление из одного подписанного локального
репозитория, сохранение байтов тестовых настроек/сборки/мира, отказ в доступе
к домашней папке, запуск GTK/WebKit и упакованного backend, затем обычная
установка этого файла при уже остановленном локальном репозитории.
Обновление сравнивало два пакета одной версии с разными buildLabel и OSTree
коммитами. Тестовые файлы мира не являются полноценным игровым сохранением.

У этого отдельного файла нет действующего канала обновлений. Локальный CI-ключ
не является постоянным ключом издателя. Файлы .flatpakref, .flatpakrepo и архив
репозитория из CI здесь намеренно не публикуются: их сервер уже остановлен.
Постоянный подписанный тестовый репозиторий публикуется отдельной процедурой
после настройки адреса и ключа. Этот файл не заявлен как пакет Flathub.

Не подтверждены: выбор архива системным диалогом, вход Microsoft, загрузка Java
и Minecraft, игровой мир и его повторное открытие после обновления, физический
GPU, Ubuntu desktop, Fedora KDE, Steam Deck Desktop/Gaming Mode, друзья Steam.
Тестовый пакет не означает поддержку этих комбинаций.
Данные: ~/.var/app/{APP_ID}/data/BlockHarbor
Linux CI: {provenance["linux"]["runUrl"]}

macOS APPLE SILICON — ВНУТРЕННЯЯ ПРОВЕРКА, БЕЗ ПУБЛИЧНОГО DMG
ARM64-приложение, Cocoa и упакованный backend прошли CI. SHA-256 внутреннего
DMG сверена, но сам INTERNAL DMG не включён в релиз. Developer ID, нотарификация
и проверка скачанного пакета на чистом Mac остаются отдельными условиями
публичного установщика. Отключать Gatekeeper не требуется и не предлагается.
Intel Mac, игровой запуск старых профилей и физическая графика не подтверждены.
Mac CI: {provenance["macos"]["runUrl"]}

ZIP с доказательствами содержит только разрешённые JSON-отчёты и provenance.
Статусы NOT_RUN и список неподтверждённых сценариев сохранены без повышения.
"""


def collect(client, expected, output, deadline):
    output = Path(output)
    require(not output.is_symlink(), "Release output must not be a symlink")
    output.mkdir(parents=True, exist_ok=True)
    names = expected.assets()
    require(all(not (output / name).exists() and not (output / name).is_symlink()
                for name in names + [MANIFEST]), "Refusing to overwrite staged platform release assets")
    runs = wait_for_runs(client, expected, deadline)
    with tempfile.TemporaryDirectory(prefix="blockharbor-platform-release-") as temporary:
        work = Path(temporary)
        stage = work / "stage"
        stage.mkdir()
        provenance, reports = {}, {}
        for platform, spec in WORKFLOWS.items():
            run = runs[platform]
            job = verified_job(client, run, spec)
            artifacts = client.read(f"repos/{REPOSITORY}/actions/runs/{run['id']}/artifacts?per_page=100")
            artifact = select_artifact(artifacts, run, job, spec, expected)
            archive_path = work / (platform + ".zip")
            client.download(artifact, archive_path)
            # Keep this explicit even for injected/test transports.
            verify_archive_bytes(archive_path, artifact)
            with checked_zip(archive_path) as archive:
                reports[platform] = (validate_linux(archive, expected, stage) if platform == "linux"
                                     else validate_macos(archive, expected))
            provenance[platform] = evidence_identity(run, artifact, spec)
        # A rerun/new push workflow begun while downloading invalidates these
        # receipts. Do not publish evidence selected before that latest attempt.
        for platform, spec in WORKFLOWS.items():
            current = select_run(client.read(run_endpoint(expected, spec)), expected, spec)
            previous = runs[platform]
            require(current is not None and current.get("status") == "completed"
                    and (current["id"], current["run_attempt"]) == (previous["id"], previous["run_attempt"]),
                    "Platform workflow changed during artifact verification; collect again after it completes")
        require(time.monotonic() < deadline, "Timed out collecting exact-source platform evidence")
        readme = testing_readme(expected, provenance)
        (stage / names[1]).write_text(readme, encoding="utf-8")
        identity = {"schema": 1, "kind": "platform-release-evidence", "repository": REPOSITORY,
                    "sourceCommit": expected.sha, "sourceBranch": expected.branch,
                    "version": expected.version, "platforms": provenance,
                    "linuxPublicUpdateChannel": False, "macosPublicInstaller": False,
                    "collectedAssets": names}
        with zipfile.ZipFile(stage / names[2], "x", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("platform-provenance.json", json.dumps(identity, indent=2) + "\n")
            for platform, entries in reports.items():
                for name, value in entries.items():
                    archive.writestr(platform + "/" + name, json.dumps(value, indent=2) + "\n")
        hashes = "".join(digest_file(stage / name) + "  " + name + "\n" for name in names[:3])
        (stage / names[3]).write_text(hashes, encoding="ascii")
        # Only these four explicit basenames are copied. No wildcard publication.
        for name in names:
            with (stage / name).open("rb") as source, (output / name).open("xb") as target:
                shutil.copyfileobj(source, target)
        # Written last: its absence prevents a partially collected publication.
        with (output / MANIFEST).open("x", encoding="utf-8") as target:
            json.dump(names, target, indent=2)
            target.write("\n")
    return names


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--wait-seconds", type=int, default=MAX_WAIT)
    args = parser.parse_args(argv)
    try:
        require(1 <= args.wait_seconds <= MAX_WAIT, "Collection timeout must be 1–2100 seconds")
        require(bool(os.environ.get("GH_TOKEN")), "GH_TOKEN with Actions read permission is required")
        expected = Expected(args.repository, args.sha, args.branch, args.version)
        deadline = time.monotonic() + args.wait_seconds
        assets = collect(GitHub(deadline), expected, args.output, deadline)
    except CollectionError as error:
        print("Platform release collection failed: " + str(error), file=sys.stderr)
        return 1
    except (OSError, KeyError, TypeError, OverflowError):
        print("Platform release collection failed: malformed evidence or a filesystem error", file=sys.stderr)
        return 1
    print(json.dumps({"status": "PASS", "sourceCommit": expected.sha, "assets": assets,
                      "macosPublicInstaller": False, "linuxPublicUpdateChannel": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
