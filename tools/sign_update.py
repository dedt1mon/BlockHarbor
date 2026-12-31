"""Sign a Windows portable release using an installed Tauri CLI 2.13.1 or later.
No signing key is read from the archive and no credential is printed.
"""
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import tempfile
import zipfile


FILES = ['BlockHarbor.exe', 'BlockHarbor-Steam.exe',
         'WebView2Loader.dll', 'steam_api64.dll', 'steam_appid.txt']


def sign(path, version):
    exe = os.environ.get('BH_TAURI_CLI', 'tauri')
    subprocess.run([exe, 'signer', 'sign', '--app-version', version, path.name],
                   cwd=path.parent, check=True, stdout=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    return Path(str(path) + '.sig').read_bytes().strip()


def package(folder, dest, version, channel, notes):
    if not (os.environ.get('TAURI_SIGNING_PRIVATE_KEY') or os.environ.get('TAURI_SIGNING_PRIVATE_KEY_PATH')):
        raise SystemExit('A Tauri signing key is required.')
    files = {f: (folder/f).read_bytes() for f in FILES}
    if files['steam_appid.txt'] != b'480':
        raise ValueError('Expected the Development test App ID')
    if version.encode() not in files[FILES[0]]:
        raise ValueError('Launcher and requested version differ')
    base = r"4\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    suffix = r"-beta\.(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*))*" if channel == "beta" else ""
    if not re.fullmatch(base + suffix, version):
        raise ValueError('Wrong release channel')
    manifest = dict(format='blockharbor.portable/1', target='windows-x86_64',
                    channel=channel, version=version, notes=notes, files=[
                        dict(name=name, size=len(data), sha256=hashlib.sha256(data).hexdigest())
                        for name, data in files.items()])
    body = json.dumps(manifest, separators=(',', ':'), ensure_ascii=False).encode()
    if not (0 < len(notes) <= 1200) or any(ord(c) < 32 and c != '\n' for c in notes):
        raise ValueError('Release notes must contain 1 to 1200 printable characters')
    if dest.exists():
        raise FileExistsError(dest)
    with tempfile.TemporaryDirectory() as work:
        meta = Path(work)/'release.json'
        meta.write_bytes(body)
        sig = sign(meta, version)
        payload = Path(work)/'payload.zip'
        with zipfile.ZipFile(payload, 'w', compression=zipfile.ZIP_DEFLATED,
                             compresslevel=8, allowZip64=False) as archive:
            archive.writestr('release.json', body)
            archive.writestr('release.json.sig', sig)
            for name, data in files.items():
                archive.writestr(name, data)
        signature = sign(payload, version)
        with dest.open('xb') as f:
            f.write(b'BHUPD1\r\n' + struct.pack('>I', len(signature)) + signature + payload.read_bytes())
        (folder/'release.json').write_bytes(body)
        (folder/'release.json.sig').write_bytes(sig)
    print(dest.name, hashlib.sha256(dest.read_bytes()).hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('dest', type=Path)
    parser.add_argument('--channel', choices=['development','beta'], default='development')
    parser.add_argument('--version', required=True)
    parser.add_argument('--notes', required=True)
    args = parser.parse_args()
    package(args.folder, args.dest, args.version, args.channel, args.notes)
