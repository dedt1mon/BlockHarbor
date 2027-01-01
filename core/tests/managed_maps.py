"""Exercise the real Rust IPC adapter. Run without arguments for local tests.

Build with cargo build --locked -p bh_core --example ui_test first. Supply
--origin http://127.0.0.1:<port> for an external *test* BlockHarbor API whose
CurseForge fixture serves --write-zip's output for the IDs below. No key is
required, read or forwarded by this script.
"""
import argparse
import base64
import contextlib
import gzip
import hashlib
import io
import json
import os
import subprocess
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROJECT, FILE, GAME = 1205928, 7258325, "1.12.2"
NAME = "BlockTest"
SEARCH = dict(query=NAME, category=0, offset=0, compatible=True, sort=1)
FILES = dict(project=PROJECT, offset=0, compatible=True)


def archive():
    # Deterministic named NBT compound inside a single-root test world.
    data = (b"\x0a\0\0\x0a\0\x04Data\x08\0\x09LevelName\0\x09BlockTest"
            b"\x0a\0\x07Version\x08\0\x04Name\0\x061.12.2\0\0\0")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(zipfile.ZipInfo("BlockTest/level.dat"), gzip.compress(data, mtime=0))
        z.writestr(zipfile.ZipInfo("BlockTest/region/r.0.0.mca"), b"test chunks")
        z.writestr(zipfile.ZipInfo("BlockTest/session.lock"), b"untrusted")
    return out.getvalue()


@contextlib.contextmanager
def adapter(origin):
    build = "release" if os.environ.get("BH_TEST_RELEASE") else "debug"
    binary = Path(os.environ.get("CARGO_TARGET_DIR", ROOT/"target"))/build/"examples/ui_test"
    with subprocess.Popen([str(binary)], env=dict(os.environ, BH_MAPS_ORIGIN=origin),
                          encoding="utf-8", stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
        try:
            data = Path(json.loads(p.stdout.readline()))
            assert data.name == "BlockHarbor-4"

            def call(name, **args):
                print(json.dumps(dict(command=name, args=args)), file=p.stdin, flush=True)
                return json.loads(p.stdout.readline())

            instance = call("apply", op=dict(action="create", name="Development",
                            loader="vanilla", version=GAME, loaderVersion=None))["Ok"]["active"]

            def maps(action, **fields):
                return call("worlds", id=instance, op=dict(action=action, **fields))

            yield maps, data/"instances"/instance/"saves"
        finally:
            p.stdin.close()


def verify(origin):
    with adapter(origin) as (maps, saves):
        status = maps("curseAccess")
        assert status == {"Ok": dict(configured=True, managed=True)}, status
        assert "Err" in maps("curseKey", key="invalid")
        page = maps("curseSearch", **SEARCH)
        assert "https://" not in json.dumps(page)
        assert "Ok" in page, page
        item = next(p for p in page["Ok"]["items"] if p["id"] == PROJECT)
        assert item["allowed"] and item["project"] == NAME
        assert item["author"] == "TestAuthor"
        files = maps("curseFiles", **FILES)
        assert "Ok" in files, files
        chosen = next(f for f in files["Ok"]["items"] if f["id"] == FILE)
        assert chosen["allowed"] and chosen["compatible"] and GAME in chosen["versions"]
        added = maps("installCurse", project=PROJECT, file=0)
        assert "Ok" in added, added
        path = saves/added["Ok"]["folder"]
        assert (path/"level.dat").is_file() and (path/"region/r.0.0.mca").is_file()
        assert not (path/"session.lock").exists()
        item = maps("installedWorlds")["Ok"]["worlds"][0]
        assert item["curseProject"] == PROJECT and item["curseFile"] == FILE
        assert item["mapKey"] == hashlib.sha512(archive()).hexdigest()
        for ident in (FILE, 0):
            result = maps("installCurse", project=PROJECT, file=ident)
            assert result == {"Err": "Эта версия карты уже установлена."}, result
        assert {path} == set(saves.iterdir())
        assert "catalog" in maps("maps")["Ok"]
    print("PASS managed readiness, search, releases, exact file identity, blocked repeat ZIP, bundled maps")


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, payload, status=200, **headers):
        if isinstance(payload, dict):
            payload = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        assert self.path == "/healthz" and not self.headers.get("x-api-key")
        self.send(dict(service="blockharbor-maps", ready=True, version=1))

    def do_POST(self):
        assert not self.headers.get("x-api-key") and not self.headers.get("Authorization")
        assert self.headers.get_content_type() == "application/json"
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert data.pop("game") == GAME
        page = dict(offset=0, total=1, more=False, limited=False, pageSize=20)
        if self.path == "/v1/maps/search":
            assert data == SEARCH
            self.send(dict(page, categories=[], items=[dict(id=PROJECT, project=NAME,
                      author="TestAuthor", summary="test", downloads=1, slug="blocktest",
                      allowed=True, thumbnailUrl="https://example.org/untrusted.png")]))
        elif self.path == "/v1/maps/files":
            assert data == FILES
            self.send(dict(page, items=[dict(id=FILE, name="World one.zip", release=1,
                      size=len(archive()), versions=[GAME], compatible=True, allowed=True,
                      reason=None)]))
        else:
            assert self.path == "/v1/maps/download"
            assert data.pop("project") == PROJECT
            self.server.downloads += 1
            fid = data["file"]
            if fid == FILE+1:
                self.send({"error": "CURSE_RESTRICTED"}, 403)
            elif fid == FILE+2:
                self.send({}, 302, Location="/forbidden")
            elif fid == FILE+3:
                self.send({"error": "private-server-details"}, 500)
            else:
                z = archive()
                self.send(z, **{"Content-Type": "application/zip",
                          "X-BH-Project": PROJECT, "X-BH-File": FILE,
                          "X-BH-Name": base64.b64encode(NAME.encode()).decode(),
                          "X-BH-Sha1": "00"*20 if self.server.mismatch else hashlib.sha1(z).hexdigest()})


def self_test():
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        server.downloads = 0
        server.mismatch = False
        origin = f"http://127.0.0.1:{server.server_port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            verify(origin)
            assert server.downloads == 1, server.downloads
            server.mismatch = True
            with adapter(origin) as (maps, saves):
                for ident, error in [(FILE, "CURSE_INTEGRITY"), (FILE+1, "CURSE_RESTRICTED"),
                        (FILE+2, "CURSE_UNAVAILABLE"), (FILE+3, "CURSE_UNAVAILABLE"),
                        (FILE+4, "CURSE_INTEGRITY")]:
                    result = maps("installCurse", project=PROJECT, file=ident)
                    assert result == {"Err": error}, result
                assert not saves.exists() or not list(saves.iterdir())
        finally:
            server.shutdown()
    with adapter(origin) as (maps, _):
        assert maps("curseAccess") == {"Ok": dict(configured=False, managed=True)}
        assert "catalog" in maps("maps")["Ok"]
    print("PASS invalid hash, incorrect ID, restriction, redirect, hidden details, offline fallback")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    arg = parser.add_mutually_exclusive_group()
    arg.add_argument("--origin")
    arg.add_argument("--write-zip", type=Path)
    options = parser.parse_args()
    if options.write_zip:
        options.write_zip.write_bytes(archive())
    elif options.origin:
        verify(options.origin)
    else:
        self_test()
