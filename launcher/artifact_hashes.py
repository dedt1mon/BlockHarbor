"""Expected executable hashes, bound to publisher metadata or exact Maven sidecars.

No digest computed from a downloaded/local JAR becomes an expected checksum.
Receipts keep the original sidecar authority so verified libraries remain usable
offline without treating arbitrary existing files as trusted cache entries.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import lifecycle
from .transfers import allowed_url

_MAVEN_HOSTS = frozenset({
    "libraries.minecraft.net", "maven.fabricmc.net", "maven.quiltmc.org",
    "maven.minecraftforge.net", "maven.neoforged.net", "maven.cleanroommc.com",
    "repo.maven.apache.org", "repo1.maven.org",
})
_LENGTHS = {"sha1": 40, "sha256": 64}


def checksums(sha1=None, sha256=None):
    result = {}
    for algorithm, value in (("sha1", sha1), ("sha256", sha256)):
        if value is None:
            continue
        if not isinstance(value, str) or not re.fullmatch(r"[a-fA-F0-9]{%d}" % _LENGTHS[algorithm], value):
            raise ValueError("Источник указал некорректную контрольную сумму исполняемого файла.")
        result[algorithm] = value.lower()
    return result


def executable(url, path):
    names = (Path(path).name.lower(), unquote(urlsplit(url).path).rsplit("/", 1)[-1].lower())
    return any(
        name in {"java", "javaw"}
        or name.endswith((".jar", ".class", ".exe", ".dll", ".dylib"))
        or re.search(r"\.so(?:\.\d+)*$", name)
        for name in names
    )


def library_url(cache, path, metadata):
    """Resolve a declared Maven library; an explicit empty URL is local output."""
    from .preparation import _canonical_comparison_path

    root = (Path(cache) / "libraries").resolve()
    # Windows can resolve a newly created parent with an extended namespace,
    # while its existing root has the normal spelling. Compare those aliases
    # only after resolution; the actual target path remains untouched.
    relative = _canonical_comparison_path(Path(path).resolve()).relative_to(
        _canonical_comparison_path(root)).as_posix()
    if "name" in metadata:
        origin = metadata.get("url", "https://libraries.minecraft.net")
        address = origin.rstrip("/") + "/" + relative if origin else ""
    else:
        address = metadata.get("url", "")
    if address:
        # Hashes do not authorize plaintext transport or URL credentials.
        allowed_url(address, {urlsplit(address).hostname})
    return address


def official_maven(url):
    allowed_url(url, _MAVEN_HOSTS)
    parsed = urlsplit(url)
    path = unquote(parsed.path)
    if (parsed.query or not path.lower().endswith((".jar", ".zip"))
            or any(part in {".", ".."} for part in path.split("/"))
            or "\\" in path or any(ord(char) < 32 for char in path)):
        raise ValueError("Для этого файла нет разрешённого источника контрольной суммы.")
    return url


def sidecar_digest(raw, url, algorithm):
    """Accept a bare Maven digest or a checksum line naming this exact file."""
    text = raw.decode("ascii").strip()
    length = _LENGTHS[algorithm]
    match = re.fullmatch(r"([a-fA-F0-9]{%d})(?:[ \t]+\*?([^\r\n]+))?" % length, text)
    filename = unquote(urlsplit(url).path).rsplit("/", 1)[-1]
    if not match or (match[2] is not None and match[2] != filename):
        raise ValueError("Источник вернул неверную контрольную сумму библиотеки.")
    return match[1].lower()


def _receipt(cache, url):
    if cache is None:
        return None
    from .preparation import _canonical_comparison_path

    root = Path(cache).resolve()
    path = root / "artifact-checksums" / (hashlib.sha256(url.encode()).hexdigest() + ".json")
    for item in (path.parent, path):
        if (item.is_symlink() or getattr(item, "is_junction", lambda: False)()
                or _canonical_comparison_path(item.resolve()) != _canonical_comparison_path(item)):
            raise ValueError("Кэш контрольных сумм перенаправлен.")
    return path


def cached(cache, url):
    """Read only authoritative pins/receipts; this never hashes local artifacts."""
    if url.startswith("https://maven.neoforged.net/releases/"):
        from . import bundled_loaders

        for entry in bundled_loaders.entries():
            if entry["url"] == url:
                return checksums(entry["sha1"], entry["sha256"])
    try:
        official_maven(url)
    except ValueError:
        return {}
    path = _receipt(cache, url)
    if path is None:
        return {}
    try:
        if not 0 < path.stat().st_size <= 4096:
            return {}
        data = json.loads(path.read_bytes())
        algorithm = data.get("algorithm")
        if (data.get("format") != 1 or data.get("url") != url or algorithm not in _LENGTHS
                or data.get("source") != url + "." + algorithm):
            return {}
        return checksums(**{algorithm: data.get("digest")})
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return {}


def remember(cache, url, algorithm, digest):
    official_maven(url)
    digest = checksums(**{algorithm: digest})[algorithm]
    path = _receipt(cache, url)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".checksum-", delete=False) as out:
            temporary = Path(out.name)
            out.write(json.dumps({"format": 1, "url": url, "source": url + "." + algorithm,
                                  "algorithm": algorithm, "digest": digest}).encode())
        with lifecycle.guard():
            _receipt(cache, url)
            os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
