"""In-memory data for the disposable Windows upgrade checks."""
import hashlib
import io
import json
import struct
import zipfile
import zlib


def png(height):
    # The same lossless RGBA form emitted by 4.1.0, including filter bytes.
    def chunk(tag, body):
        return struct.pack('>I', len(body)) + tag + body + struct.pack('>I', zlib.crc32(tag + body))

    pixels = b''.join(b'\0' + bytes([61, y*3, 212, 255])*64 for y in range(height))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 64, height, 8, 6, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(pixels, 0)) + chunk(b'IEND', b''))


def archived(name, value):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as archive:
        archive.writestr(name, json.dumps(value).encode())
    return out.getvalue()


def wardrobe():
    # Offline player Harbor_408 and synthetic skin/cape. The account ID and
    # canonical bytes were independently checked with the 4.1.0 core IPC.
    account = '776ae19f36fa3398c2423fd3d6d02f01195cfc0814c553de2fe2f467b2c90c01'
    ident = 'f92632f06f444d41b20755eec2a5ed49'
    skin = png(64)
    digest = hashlib.sha256(skin).hexdigest()
    assert digest == 'dc8272c657cf11ebae8a8348ff5e0bb0c47e80d8eca545b54dd3276e2885a247'
    index = dict(active=ident, consent=False, send=False, receive=False, items=[
        dict(id=ident, name="Море", hash=digest, model="slim", created=1798852736443)])
    return {f"skins/{account}/{ident}.png": skin,
            f"skins/{account}/cape-v1.png": png(32),
            f"skins/{account}/index-v1.json": json.dumps(index, ensure_ascii=False).encode()}


def additions():
    return {
        "mods/fixture.jar": archived("fabric.mod.json", dict(schemaVersion=1, id="fixture", version="1.0.0")),
        "shaderpacks/example.zip": archived("shaders/lang/en_US.lang", {}),
        "resourcepacks/pack.zip": archived("pack.mcmeta", {"pack": {"pack_format": 34, "description": "local"}}),
        "saves/Остров/datapacks/data.zip": archived("pack.mcmeta", {"pack": {"pack_format": 48, "description": "local"}}),
        "saves/Остров/playerdata/fixture.dat": b"isolated test player",
        "saves/Остров/data/map_0.dat": b"isolated test map",
        "backups/probe.zip": archived("fixture.json", dict(world="Island")),
    }

