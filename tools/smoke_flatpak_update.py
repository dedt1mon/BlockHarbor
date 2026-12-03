#!/usr/bin/env python3
"""Exercise two signed builds through one loopback HTTP Flatpak repository.

This tests package delivery, sandbox data paths and preservation of fixture bytes.
It does not test Microsoft login, an actual Minecraft world, a GPU or Steam Deck.
An ephemeral key created here is confined to this isolated verification channel.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import uuid

from build_flatpak import APP_ID, PROJECT, run, output


PROBE = r'''
import hashlib,json,os,sys
from pathlib import Path
sys.path[:0]=['/app/share/blockharbor','/app/lib/python3.13/site-packages']
import requests,PIL,gi
gi.require_version('Gtk','3.0'); gi.require_version('WebKit2','4.1')
from gi.repository import Gtk,WebKit2
from main import default_root
info=json.loads(Path('/app/share/blockharbor/package-info.json').read_text())
root=default_root()
expected=Path(os.environ['XDG_DATA_HOME'])/'BlockHarbor'
assert root==expected,(str(root),str(expected))
assert not (Path.home()/sys.argv[2]).exists(),'Host home file leaked into sandbox'
probe=root/'.flatpak-update-fixtures'
marker=probe/'owned-test-root.json'
fixtures={'settings.json':b'{"memoryMb":3072,"selected":"test-A"}\n',
          'instances/test-A/instance.json':b'{"version":"1.21.1"}\n',
          'instances/test-A/saves/test-world/region/r.0.0.fixture':bytes(range(256))*7}
if sys.argv[1]=='before':
    assert not probe.exists(),'Use a clean marked test root'
    probe.mkdir(parents=True)
    marker.write_text(json.dumps({'kind':'flatpak-update-fixture','nonce':sys.argv[3]}))
    for name,data in fixtures.items():
        path=probe/name; path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)
else:
    assert json.loads(marker.read_text())['nonce']==sys.argv[3]
assert all((probe/name).read_bytes()==data for name,data in fixtures.items()),'Data changed across package update'
print(json.dumps({'phase':sys.argv[1],'package':info,'dataRoot':str(root),
                  'python':sys.version.split()[0],'webkit':'.'.join(map(str,(WebKit2.get_major_version(),WebKit2.get_minor_version(),WebKit2.get_micro_version()))),
                  'hostHomeDenied':True,'fixtureHashes':{name:hashlib.sha256((probe/name).read_bytes()).hexdigest() for name in fixtures}},sort_keys=True))
'''


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-dirty", action="store_true")
    args = parser.parse_args(argv)
    root = args.output.resolve()
    if root.exists() and any(root.iterdir()):
        parser.error("Use a new output directory; this probe will not modify an existing installation")
    root.mkdir(parents=True, exist_ok=True)
    # Run on a disposable CI/user account. Flatpak's normal XDG data path is
    # intentionally retained so the test covers exactly the installed app path.
    if (Path.home() / ".var" / "app" / APP_ID).exists():
        parser.error("The account already has BlockHarbor data; use a fresh test account")
    if subprocess.run(["flatpak", "info", "--user", APP_ID], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        parser.error("BlockHarbor is already installed for this account; use a fresh test account")
    key_home = Path(tempfile.mkdtemp(prefix="blockharbor-local-key-"))
    key_home.chmod(0o700)
    deny_name = "BlockHarbor-flatpak-denied-" + uuid.uuid4().hex + ".txt"
    denied_file = Path.home() / deny_name
    denied_file.write_text("This host-only test file must not be visible in Flatpak.\n")
    repository = root / "repository"
    repository.mkdir()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(repository)))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:" + str(server.server_port) + "/"
    report = {"schema": 1, "kind": "local-signed-flatpak-update", "publicChannel": False,
              "status": "RUNNING", "unverified": ["Microsoft login", "Minecraft dependencies and world",
                  "Ubuntu desktop", "Fedora KDE", "physical GPU", "Steam Deck Desktop Mode", "Steam Deck Gaming Mode", "friends on two devices"]}
    try:
        run(["gpg", "--batch", "--homedir", key_home, "--pinentry-mode", "loopback", "--passphrase", "",
             "--quick-generate-key", "BlockHarbor local verification <local-test@invalid.example>", "ed25519", "sign", "0"])
        details = output(["gpg", "--batch", "--homedir", key_home, "--with-colons", "--list-secret-keys"])
        fingerprint = next(line.split(":")[9] for line in details.splitlines() if line.startswith("fpr:"))
        common = [sys.executable, PROJECT / "tools" / "build_flatpak.py", "--repo", repository, "--repo-url", url,
                  "--gpg-key-id", fingerprint, "--gpg-homedir", key_home, "--local-test"]
        if args.allow_dirty:
            common.append("--allow-dirty")
        run([*common, "--output", root / "before", "--build-label", "update-probe-before"])
        run(["flatpak", "install", "--user", "--noninteractive", "--assumeyes", root / "before" / (APP_ID + ".flatpakref")])
        nonce = uuid.uuid4().hex
        before = json.loads(output(["flatpak", "run", "--user", "--command=python3", APP_ID, "-c", PROBE, "before", deny_name, nonce]))
        old_commit = output(["flatpak", "info", "--user", "--show-commit", APP_ID])
        origin = output(["flatpak", "info", "--user", "--show-origin", APP_ID])
        run([*common, "--output", root / "after", "--build-label", "update-probe-after"])
        run(["flatpak", "update", "--user", "--noninteractive", "--assumeyes", APP_ID])
        after = json.loads(output(["flatpak", "run", "--user", "--command=python3", APP_ID, "-c", PROBE, "after", deny_name, nonce]))
        new_commit = output(["flatpak", "info", "--user", "--show-commit", APP_ID])
        new_origin = output(["flatpak", "info", "--user", "--show-origin", APP_ID])
        built = json.loads((root / "after" / "flatpak-build.json").read_text())
        if not (old_commit != new_commit == built["ostreeCommit"] and built["previousCommit"] == old_commit):
            raise RuntimeError("The installed commit did not advance to the same repository's second build")
        if origin != new_origin or before["fixtureHashes"] != after["fixtureHashes"]:
            raise RuntimeError("Origin or fixture bytes changed during the update")
        if before["package"]["buildLabel"] != "update-probe-before" or after["package"]["buildLabel"] != "update-probe-after":
            raise RuntimeError("The application process did not observe the updated package")
        report.update(status="PASS", appId=APP_ID, origin=origin, oldCommit=old_commit, newCommit=new_commit,
                      repositoryUrl=url, gpgFingerprint=fingerprint, before=before, after=after)
    except BaseException as exc:
        report.update(status="FAILED", error=str(exc))
        raise
    finally:
        (root / "flatpak-update-smoke.json").write_text(json.dumps(report, indent=2) + "\n")
        server.shutdown()
        server.server_close()
        denied_file.unlink(missing_ok=True)
        subprocess.run(["gpgconf", "--homedir", str(key_home), "--kill", "gpg-agent"], check=False)
        import shutil
        shutil.rmtree(key_home)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
