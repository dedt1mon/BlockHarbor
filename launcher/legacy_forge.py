"""Install the embedded client from the early Forge installer format."""

import hashlib
from http.client import HTTPException
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path

from . import forge_install, legacy_assets, lifecycle, modfiles, preparation, product


VERSIONS = {"1.5.2", "1.6.1", "1.6.2", "1.6.3", "1.6.4", "1.7.2"}
# SHA-1 of the publisher's recommended installers, also covering their embedded JAR.
INSTALLERS = {
    "1.5.2-7.8.1.738": "69cf98dbaa771545678fdb60b8a6a22019146dfb",
    "1.6.1-8.9.0.775": "3aa3f3155847fcf989bf2e3fb494e7d9cdeb592b",
    "1.6.2-9.10.1.871": "dc61161257a4fd9c22245952a14f9dd2b92d566d",
    "1.6.3-9.11.0.878": "f52020cba059232d9598480eb0ca2166a3bd80c5",
    "1.6.4-9.11.1.1345": "7a57c0febe74260bfdee1a5d4968982d8863a02c",
    "1.7.2-10.12.2.1161-mc172": "7b4103625b7a62253620031410e8f09cfcfd9195",
}

# Exact .sha1 sidecars of the published -universal.jar for our recommended
# versionInfo profiles. Other pins use that artifact's Maven sidecar at runtime.
# Some old installers (1.8 and 1.8.8) recompressed the embedded JAR, in which
# case the verified standalone file replaces it.
_UNIVERSAL_SHA1 = {
    "1.7.10-10.13.4.1614-1.7.10": "25fd97f72beca728112256938e03e8105b1b78cc",
    "1.8-11.14.4.1563": "ea2ecd939c063e753552364a2171efb7704e94a7",
    "1.8.8-11.15.0.1655": "b08fd9c7e0a3a3e12099011208126070de219dab",
    "1.8.9-11.15.1.2318-1.8.9": "beda619c465af293e63952dd573c137c17c0a4cd",
    "1.9-12.16.1.1887": "2fb97de2462a3fbff35ad8de3cb82e075357b65a",
    "1.9.4-12.17.0.2317-1.9.4": "c6ad3066d8a6ec4011a32c17787e1440de618857",
    "1.10-12.18.0.2000-1.10.0": "55825382251de8f38308a30f13c1c8d65dd069e6",
    "1.10.2-12.18.3.2511": "7560ca0432084f1b34d8b355371ba5889000544a",
    "1.11-13.19.1.2189": "c390949fbb97f48e706ca8bf1c4bbe2e35a72898",
    "1.11.2-13.20.1.2588": "acd5d24c3f58590b6a9da6e0e2aa14bd6dcc5166",
    "1.12-14.21.1.2387": "9f33fece8221e20d9165e9e1d378494511ce9d06",
    "1.12.1-14.22.1.2478": "4d35c6fe3d50398a8cb84856656ffa7243ba3edf",
}
_UNIVERSAL_NAME = re.compile(
    r"net\.minecraftforge:forge:(1\.(?:7\.10|(?:8|9|10|11|12)(?:\.[0-9]+)?)-"
    r"[0-9]+(?:\.[0-9]+){3}(?:-[a-zA-Z0-9_.+-]+)?)"
)
# Exact client hashes from the classic versionInfo.libraries[].checksums and
# official Maven .sha1 sidecars for coordinates that omitted checksums.
# Forge serves both Scala XML and parser-combinators without sidecars. The
# alternative Maven Central scala-xml is not byte-identical to the Forge file.
_FORGE_SHA1 = {
    "org.ow2.asm:asm-all:5.2": "2ea49e08b876bbd33e0a7ce75c8f371d29e1f10a",
    "jline:jline:2.13": "2d9530d0a25daffaffda7c35037b046b627bb171",
    "com.typesafe.akka:akka-actor_2.11:2.3.3": "ed62e9fc709ca0f2ff1a3220daa8b70a2870078e",
    "com.typesafe:config:1.2.1": "f771f71fdae3df231bcd54d5ca2d57f0bf93f467",
    "org.scala-lang:scala-actors-migration_2.11:1.1.0": "dfa8bc42b181d5b9f1a5dd147f8ae308b893eb6f",
    "org.scala-lang:scala-compiler:2.11.1": "56ea2e6c025e0821f28d73ca271218b8dd04926a",
    "org.scala-lang.plugins:scala-continuations-library_2.11:1.0.2": "0e517c53a7e9acd6b1668c5a35eccbaa3bab9aac",
    "org.scala-lang.plugins:scala-continuations-plugin_2.11.1:1.0.2": "f361a3283452c57fa30c1ee69448995de23c60f7",
    "org.scala-lang:scala-library:2.11.1": "0e11da23da3eabab9f4777b9220e60d44c1aab6a",
    "org.scala-lang:scala-parser-combinators_2.11:1.0.1": "f05d7345bf5a58924f2837c6c1f4d73a938e1ff0",
    "org.scala-lang:scala-reflect:2.11.1": "6580347e61cc7f8e802941e7fde40fa83b8badeb",
    "org.scala-lang:scala-swing_2.11:1.0.1": "b1cdd92bd47b1e1837139c1c53020e86bb9112ae",
    "org.scala-lang:scala-xml_2.11:1.0.2": "7a80ec00aec122fba7cd4e0d4cdd87ff7e4cb6d0",
}
_MOJANG_SHA1 = {
    "net.minecraft:launchwrapper:1.12": "111e7bea9c968cdb3d06ef4632bf7ff0824d0f36",
    "lzma:lzma:0.0.1": "521616dc7487b42bef0e803bd2fa3faf668101d7",
    "net.sf.jopt-simple:jopt-simple:4.5": "6065cc95c661255349c1d0756657be17c29a4fd3",
    "net.sf.jopt-simple:jopt-simple:4.6": "306816fb57cf94f108a43c95731b08934dcae15c",
    "net.sf.jopt-simple:jopt-simple:5.0.3": "cdd846cfc4e0f7eefafc02c0f5dce32b9303aa2a",
    "java3d:vecmath:1.5.2": "79846ba34cbd89e2422d74d53752f993dcc2ccaf",
    "net.sf.trove4j:trove4j:3.0.3": "42ccaf4761f0dfdfa805c9e340d99a755907e2dd",
    "org.ow2.asm:asm-all:5.0.3": "4333508b8dd8ee72aa4e39afa713b3a74579b773",
    "com.google.guava:guava:17.0": "9c6ef172e8de35fd8d4d8783e4821e57cdef7445",
    "org.apache.commons:commons-lang3:3.3.2": "90a3822c38ec8c996e84c16a3477ef632cbc87a3",
    "io.netty:netty-all:4.0.15.Final": "085cad5eb4fc8ae2ecc990dc7c411771a091ded5",
    "io.netty:netty-all:4.0.23.Final": "0294104aaf1781d6a56a07d561e792c5d0c95f45",
}


def library_artifact(entry):
    """Keep launcher-lib's local paths but resolve the real classic publisher files."""
    if "downloads" in entry or "path" in entry or "natives" in entry:
        return entry
    origin = entry.get("url", "https://libraries.minecraft.net")
    forge = origin in ("https://maven.minecraftforge.net/", "https://maven.minecraftforge.net")
    if not forge and origin not in ("https://libraries.minecraft.net", "https://libraries.minecraft.net/"):
        return entry
    name = entry["name"]
    digest = (_FORGE_SHA1 if forge else _MOJANG_SHA1).get(name)
    if digest and ("checksums" in entry or entry.get("serverreq") is True):
        checksums = entry.get("checksums", [digest])
        if not isinstance(checksums, list) or digest not in checksums:
            return entry
        if "sha1" in entry and str(entry["sha1"]).lower() != digest:
            raise ValueError(f"Контрольная сумма {name} не совпадает с описанием Forge.")
        return {**entry, "sha1": digest}
    match = _UNIVERSAL_NAME.fullmatch(name) if forge else None
    if not match:
        return entry
    pin = match[1]
    artifact = {key: entry[key] for key in ("size", "sha1", "sha256") if key in entry}
    artifact["url"] = f"{forge_install.ORIGIN}{pin}/forge-{pin}-universal.jar"
    digest = _UNIVERSAL_SHA1.get(pin)
    if digest:
        if "sha1" in artifact and str(artifact["sha1"]).lower() != digest:
            raise ValueError(f"Контрольная сумма Forge {pin} не совпадает с официальной.")
        artifact["sha1"] = digest
    return artifact


# Forge 7.8.1.738's fmlversion.properties pins the SHA-1. Its original
# fmllibs endpoint is gone. Both mirrors serve the identical joined.srg ZIP.
_MAPPING = "deobfuscation_data_1.5.2.zip"
_MAPPING_SIZE = 201404
_MAPPING_SHA1 = "446e55cd986582c70fcf12cb27bc00114c5adfd9"
_MAPPING_SHA256 = "538fcf0fa9c033f0ed81db06852a652de5cac42acc58c6c5aa221ba1f866d1ec"


def prepare_mappings(instance, version, loader, status):
    """Supply the one external mapping required by FML's legacy library fixer."""
    if loader != "forge" or version != "1.5.2" or not product.game_features_enabled():
        return

    def valid(path):
        return (path.is_file() and path.stat().st_size == _MAPPING_SIZE
                and preparation._valid(path, _MAPPING_SHA1, sha256=_MAPPING_SHA256))

    relative = "lib/" + _MAPPING
    target = legacy_assets._contained(instance, relative)
    conflict = f"Файл {relative} отличается от оригинала Forge. Перемести его и повтори запуск."
    if target.exists():
        if not valid(target):
            raise ValueError(conflict)
        return

    status("Подготовка файлов Forge 1.5.2…")
    instance.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=instance, prefix=".bh-forge-") as scratch:
        stage = Path(scratch) / _MAPPING
        for host in ("files.prismlauncher.org", "files.multimc.org"):
            with stage.open("wb") as output:
                try:
                    preparation._receive(f"https://{host}/fmllibs/{_MAPPING}", output,
                                         _MAPPING_SIZE, quick_catalog=True)
                except (OSError, HTTPException, preparation._Incomplete):
                    continue
            if valid(stage):
                break
        else:
            raise preparation.DownloadError("Не удалось загрузить проверенные файлы Forge 1.5.2.")
        with lifecycle.guard():
            legacy_assets._contained(instance, relative).parent.mkdir(exist_ok=True)
            target = legacy_assets._contained(instance, relative)
            try:
                modfiles.publish_new(stage, target)
            except FileExistsError:
                if not valid(target):
                    raise ValueError(conflict) from None


def client_jar(cache, version, installed):
    """Forge's installer strips META-INF from a private copy of the signed base JAR."""
    source = cache / "versions" / version / (version + ".jar")
    jar_id = installed + "-client"
    dest = cache / "versions" / jar_id / (jar_id + ".jar")
    if dest.is_file() and zipfile.is_zipfile(dest):
        return jar_id
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
        temp = Path(scratch) / "client.jar"
        with zipfile.ZipFile(source) as original, zipfile.ZipFile(temp, "w") as out:
            for member in original.infolist():
                lifecycle.check()
                if not member.filename.upper().startswith("META-INF/"):
                    out.writestr(member, original.read(member))
        with lifecycle.guard():
            os.replace(temp, dest)
    return jar_id


def profile(cache, installed, coordinate, metadata, status):
    from minecraft_launcher_lib.command import get_library_path

    progress = status if isinstance(status, preparation.Progress) else preparation.Progress(status)
    root = f"https://maven.minecraftforge.net/net/minecraftforge/forge/{coordinate}/forge-{coordinate}"
    version, _, build = coordinate.partition("-")
    expected = INSTALLERS.get(coordinate)
    with tempfile.TemporaryDirectory() as scratch:
        archive = Path(scratch) / "installer.jar"
        preparation.Download(progress)(root + "-installer.jar", archive, sha1=expected)
        with zipfile.ZipFile(archive) as src:
            info = json.loads(src.read("install_profile.json"))
            install, client = info["install"], info["versionInfo"]
            name = install.get("path")
            if version not in VERSIONS or install.get("minecraft") != version or name not in {
                "net.minecraftforge:minecraftforge:" + build, "net.minecraftforge:forge:" + coordinate,
            }:
                raise ValueError("Профиль архивного Forge не совпал с выбранной версией.")
            member = src.getinfo(install["filePath"])
            if not 0 < member.file_size < 32 * 1024**2:
                raise ValueError("Некорректный размер библиотеки архивного Forge.")
            payload = src.read(member)
    jar = Path(get_library_path(name, str(cache)))
    extension = ".zip" if version == "1.5.2" else ".jar"
    artifact = {
        "url": root + "-universal" + extension,
        "path": jar.relative_to(cache / "libraries").as_posix(),
        "size": len(payload),
        # launcher-lib's artifact schema requires SHA-1; this derived field
        # describes the checked installer payload, not a new trust authority.
        "sha1": hashlib.sha1(payload, usedforsecurity=False).hexdigest(),
    }
    if coordinate == "1.6.1-8.9.0.775":
        # Same entries and CRCs, but Forge recompressed the standalone JAR.
        # Record the published file so the normal repair path can restore it.
        artifact.update(size=1853061, sha1="8f01b4612dc486524a2d4192a229a885b8bf76f7")
    jar.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=jar.parent) as scratch:
        temp = Path(scratch) / "forge.jar"
        temp.write_bytes(payload)
        if not zipfile.is_zipfile(temp):
            raise ValueError("Повреждён архив Forge внутри установщика.")
        with lifecycle.guard():
            os.replace(temp, jar)
    # Let Mojang supply its original libraries and native classifier metadata.
    # The legacy Forge versionInfo repeats them without download descriptors.
    inherited = {entry["name"] for entry in metadata["libraries"]}
    libraries = [{"name": name, "downloads": {"artifact": artifact}}]
    libraries.extend(lib for lib in client["libraries"] if lib["name"] != name and lib["name"] not in inherited)
    return {
        "id": installed, "inheritsFrom": version,
        "jar": client_jar(cache, version, installed) if install.get("stripMeta") else version,
        "mainClass": client["mainClass"], "minecraftArguments": client["minecraftArguments"],
        "libraries": libraries,
    }
