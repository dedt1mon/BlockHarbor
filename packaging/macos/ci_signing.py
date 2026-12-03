"""Import publisher-provided signing material into a disposable CI keychain.

No key or password is written to the build artifact or printed. This script never
creates a Developer ID certificate and cannot turn an internal build public.
"""

import base64
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path


def paths():
    if sys.platform != "darwin" or not os.environ.get("RUNNER_TEMP"):
        raise RuntimeError("Use the temporary macOS CI runner keychain.")
    folder = Path(os.environ["RUNNER_TEMP"]).resolve() / "blockharbor-macos-signing"
    return folder, folder / "publisher.keychain-db"


def command(*args):
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def prepare():
    names = ("BLOCKHARBOR_MACOS_CERTIFICATE_BASE64", "BLOCKHARBOR_MACOS_CERTIFICATE_PASSWORD",
             "BLOCKHARBOR_MACOS_NOTARY_KEY_BASE64", "BLOCKHARBOR_MACOS_NOTARY_KEY_ID",
             "BLOCKHARBOR_MACOS_NOTARY_ISSUER_ID")
    if any(not os.environ.get(name) for name in names):
        raise RuntimeError("Signed candidate requires all publisher certificate and notarization secrets.")
    folder, keychain = paths()
    folder.mkdir(mode=0o700, exist_ok=False)
    certificate = folder / "publisher.p12"
    notary_key = folder / "notary.p8"
    for destination, name in ((certificate, names[0]), (notary_key, names[2])):
        destination.write_bytes(base64.b64decode(os.environ[name], validate=True))
        destination.chmod(0o600)
    password = secrets.token_urlsafe(40)
    command("security", "create-keychain", "-p", password, str(keychain))
    command("security", "set-keychain-settings", "-lut", "3600", str(keychain))
    command("security", "unlock-keychain", "-p", password, str(keychain))
    command("security", "import", str(certificate), "-k", str(keychain),
            "-P", os.environ[names[1]], "-T", "/usr/bin/codesign", "-T", "/usr/bin/security")
    command("security", "set-key-partition-list", "-S", "apple-tool:,apple:,codesign:",
            "-s", "-k", password, str(keychain))
    command("security", "list-keychains", "-d", "user", "-s", str(keychain),
            str(Path.home() / "Library" / "Keychains" / "login.keychain-db"))
    command("xcrun", "notarytool", "store-credentials", "BlockHarborCI", "--keychain", str(keychain),
            "--key", str(notary_key), "--key-id", os.environ[names[3]], "--issuer", os.environ[names[4]])
    certificate.unlink()
    notary_key.unlink()
    with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as stream:
        stream.write("BLOCKHARBOR_MACOS_KEYCHAIN=" + str(keychain) + "\n")


def cleanup():
    folder, keychain = paths()
    if keychain.exists():
        command("security", "delete-keychain", str(keychain))
    if folder.exists():
        shutil.rmtree(folder)


if __name__ == "__main__":
    try:
        {"prepare": prepare, "cleanup": cleanup}[sys.argv[1]]()
    except Exception:
        # Command arguments may contain credentials: never expose an exception's
        # subprocess command or the decoded material in a public workflow log.
        raise SystemExit("macOS CI signing setup failed; check the configured publisher secrets privately.")
