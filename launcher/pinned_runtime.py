"""Materialize an exact publisher-hashed Java archive in a private cache.

The caller supplies a code-owned catalogue entry, never archive/user metadata.
No executable discovered through PATH or an imported profile is consulted.
Every use compares the installed runtime to the authenticated archive. Legal
notice links in Unix JRE archives are flattened to regular files after resolving
them inside that archive; filesystem links are never created or followed.
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import re
import shutil
import stat
import tarfile
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from . import lifecycle

MAX_ARCHIVE = 512 * 1024**2
MAX_EXPANDED = 1024**3
MAX_FILES = 30000
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,99}\Z")


def platform_id():
    system = {"Windows": "windows", "Linux": "linux"}.get(platform.system())
    if not system or platform.machine().lower() not in {"x86_64", "amd64"}:
        raise ValueError("Этот проверочный комплект Java доступен для Windows и Linux x64.")
    return system + "-x64"


def contained(root, relative):
    root = Path(root).absolute()
    parts = PurePosixPath(relative).parts
    if (not parts or relative != "/".join(parts) or relative.startswith("/")
            or any(p in {".", ".."} or not p or "\\" in p or ":" in p
                   or any(ord(c) < 32 for c in p) or p.endswith((".", " ")) for p in parts)):
        raise ValueError("Недопустимый путь компонента Java.")
    for part in (root, *root.parents):
        if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
            raise ValueError("Каталог Java перенаправлен.")
    value = root
    for part in parts:
        value = value / part
        if value.is_symlink() or getattr(value, "is_junction", lambda: False)():
            raise ValueError("Файл Java перенаправлен.")
    return value


def verified(path, artifact):
    path = Path(path)
    try:
        before = path.lstat()
        if (not stat.S_ISREG(before.st_mode) or getattr(before, "st_file_attributes", 0) & 0x400
                or before.st_size != artifact["size"] or not 0 < before.st_size <= MAX_ARCHIVE):
            return False
        digest = hashlib.sha256()
        with path.open("rb") as source:
            if not os.path.samestat(before, os.fstat(source.fileno())):
                return False
            while chunk := source.read(1024**2):
                lifecycle.check()
                digest.update(chunk)
        return digest.hexdigest() == artifact["sha256"]
    except FileNotFoundError:
        return False


def _relative(name, root):
    # Directories may carry a terminal slash, but duplicate/slashed paths may not
    # normalize into another accepted file.
    name = name.rstrip("/")
    path = PurePosixPath(name)
    if (name != str(path) or path.is_absolute() or not path.parts
            or path.parts[0] != root or len(path.parts) > 32):
        raise ValueError("Архив Java содержит путь вне ожидаемого каталога.")
    if len(path.parts) == 1:
        return ""
    value = "/".join(path.parts[1:])
    # Reuse full filesystem path validation without touching the archive root.
    contained(Path.cwd(), value)
    return value


@contextmanager
def _members(archive, artifact):
    root = artifact["root"]
    if not _ID.fullmatch(root):
        raise ValueError("Некорректный каталог Java в комплекте.")
    if artifact["format"] == "zip":
        with zipfile.ZipFile(archive) as source:
            members, names, total = [], set(), 0
            for entry in source.infolist():
                lifecycle.check()
                name = _relative(entry.filename, root)
                if not name or entry.is_dir():
                    continue
                mode = entry.external_attr >> 16
                if entry.flag_bits & 1 or stat.S_ISLNK(mode) or stat.S_IFMT(mode) not in {0, stat.S_IFREG}:
                    raise ValueError("Архив Java содержит неподдерживаемый тип файла.")
                total += entry.file_size
                if name.casefold() in names or total > MAX_EXPANDED or len(names) >= MAX_FILES:
                    raise ValueError("Архив Java превышает лимит или содержит повторные пути.")
                names.add(name.casefold())
                members.append((name, entry.file_size, mode, entry))
            yield members, source.open
    elif artifact["format"] == "tar.gz":
        with tarfile.open(archive, "r:gz") as source:
            raw = source.getmembers()
            if len(raw) > MAX_FILES * 2:
                raise ValueError("В архиве Java слишком много файлов.")
            by_name, names, members, total = {}, set(), [], 0
            for entry in raw:
                relative = _relative(entry.name, root)
                if entry.name in by_name:
                    raise ValueError("В архиве Java повторяется путь.")
                by_name[entry.name] = entry
                if not relative or entry.isdir():
                    continue
                if not (entry.isfile() or entry.issym() or entry.islnk()):
                    raise ValueError("Архив Java содержит неподдерживаемый тип файла.")
                if relative.casefold() in names:
                    raise ValueError("В архиве Java повторяется путь.")
                names.add(relative.casefold())

            def dereference(entry, seen=()):
                if entry.isfile():
                    return entry
                if entry.name in seen or len(seen) >= 16:
                    raise ValueError("Циклическая ссылка в архиве Java.")
                base = PurePosixPath(entry.name).parent if entry.issym() else PurePosixPath()
                if PurePosixPath(entry.linkname).is_absolute() or "\\" in entry.linkname:
                    raise ValueError("Ссылка в архиве Java выходит из каталога.")
                parts = []
                for part in (base / entry.linkname).parts:
                    if part == "..":
                        if not parts:
                            raise ValueError("Ссылка в архиве Java выходит из каталога.")
                        parts.pop()
                    elif part != ".":
                        parts.append(part)
                target = "/".join(parts)
                _relative(target, root)
                found = by_name.get(target)
                if found is None or found.isdir():
                    raise ValueError("Ссылка в архиве Java не указывает на файл.")
                return dereference(found, (*seen, entry.name))

            linked_targets = set()
            for entry in raw:
                name = _relative(entry.name, root)
                if not name or entry.isdir():
                    continue
                target = dereference(entry)
                if target is not entry:
                    linked_targets.add(target.name)
                total += target.size
                if total > MAX_EXPANDED or len(members) >= MAX_FILES:
                    raise ValueError("Архив Java превышает допустимый размер.")
                members.append((name, target.size, target.mode, target))
            # Keep gzip reads forward-only. Repeated legal notice links usually
            # point backwards in the tar; naïve seeks would inflate the entire
            # JRE hundreds of times. Cache only those small referenced objects.
            members.sort(key=lambda item: item[3].offset_data)
            links = {}

            def read(entry):
                if entry.name not in linked_targets:
                    return source.extractfile(entry)
                if entry.name not in links:
                    if entry.size > 16 * 1024**2:
                        raise ValueError("Ссылка Java указывает на слишком большой файл.")
                    links[entry.name] = source.extractfile(entry).read()
                return io.BytesIO(links[entry.name])

            yield members, read
    else:
        raise ValueError("Неподдерживаемый формат архива Java.")


def _matches(directory, members, read):
    if not directory.is_dir():
        return False
    expected = {name for name, *_ in members}
    actual = set()
    for base, dirs, files in os.walk(directory, followlinks=False):
        for name in [*dirs, *files]:
            contained(directory, (Path(base) / name).relative_to(directory).as_posix())
        actual.update((Path(base) / name).relative_to(directory).as_posix() for name in files)
    if actual != expected:
        return False
    for name, size, _mode, entry in members:
        path = contained(directory, name)
        if not path.is_file() or path.stat().st_size != size:
            return False
        with read(entry) as wanted, path.open("rb") as saved:
            while chunk := wanted.read(1024**2):
                lifecycle.check()
                if chunk != saved.read(len(chunk)):
                    return False
    return True


def ensure(cache, spec, fetch, status=lambda _message: None):
    """Return the exact Java executable; callers serialize cache mutations.

    ``fetch(artifact, target)`` performs a cancellable, verified transfer.
    This helper also rechecks the digest independently before extracting.
    """
    if not _ID.fullmatch(spec["id"]):
        raise ValueError("Некорректная версия комплекта Java.")
    target_platform = platform_id()
    artifact = spec["platforms"][target_platform]
    if (not re.fullmatch(r"[a-f0-9]{64}", artifact["sha256"])
            or type(artifact["size"]) is not int or not 0 < artifact["size"] <= MAX_ARCHIVE):
        raise ValueError("Некорректная контрольная сумма комплекта Java.")
    root = contained(cache, "runtime-pinned/" + spec["id"])
    root.mkdir(parents=True, exist_ok=True)
    archive = contained(root, artifact["sha256"] + (".zip" if artifact["format"] == "zip" else ".tar.gz"))
    if not verified(archive, artifact):
        status("Загружаем Java " + spec["version"] + " для этой тестовой связки…")
        fetch(artifact, archive)
    if not verified(archive, artifact):
        raise ValueError("Контрольная сумма Java не совпала с закреплённым комплектом.")
    directory = contained(root, target_platform)
    with _members(archive, artifact) as (members, read):
        if not _matches(directory, members, read):
            status("Подготавливаем закреплённую Java " + spec["version"] + "…")
            stage = Path(tempfile.mkdtemp(prefix="java-stage-", dir=root))
            old = None
            try:
                for name, size, mode, entry in members:
                    target = contained(stage, name)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    written = 0
                    with read(entry) as src, target.open("xb") as dst:
                        while chunk := src.read(1024**2):
                            lifecycle.check()
                            written += len(chunk)
                            if written > size:
                                raise ValueError("Файл Java превышает заявленный размер.")
                            dst.write(chunk)
                    if written != size:
                        raise ValueError("Архив Java обрывается внутри файла.")
                    target.chmod(0o755 if mode & 0o111 else 0o644)
                release = (stage / "release").read_text(encoding="utf-8")
                if f'JAVA_VERSION="{spec["version"]}"' not in release:
                    raise ValueError("Версия внутри архива Java не совпала с комплектом.")
                with lifecycle.guard():
                    if directory.exists():
                        old = Path(tempfile.mkdtemp(prefix="java-old-", dir=root))
                        old.rmdir()
                        os.replace(directory, old)
                    try:
                        os.replace(stage, directory)
                    except BaseException:
                        if old is not None:
                            os.replace(old, directory)
                            old = None
                        raise
            finally:
                shutil.rmtree(stage, ignore_errors=True)
                if old is not None:
                    shutil.rmtree(old, ignore_errors=True)
    executable = contained(directory, "bin/javaw.exe" if target_platform == "windows-x64" else "bin/java")
    if not executable.is_file():
        raise ValueError("Закреплённый комплект Java не содержит исполняемого файла.")
    return executable
