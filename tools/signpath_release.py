"""Validate the trusted CI configuration and adopt SignPath's signed EXEs.

Signing requests are submitted only by the pinned official GitHub action. This
module never handles a private key or sends a locally built file to SignPath.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile
import uuid

try:
    from .windows_signing import Signer, _has_embedded_signature, _required
except ImportError:
    from windows_signing import Signer, _has_embedded_signature, _required


PROJECT = Path(__file__).resolve().parents[1]
MAX_SIGNATURE = 16 * 1024 * 1024
CHUNK = 1024 * 1024


def check_configuration(environment=None, project=PROJECT):
    environment = os.environ if environment is None else environment
    if environment.get("BLOCKHARBOR_SIGN_MODE") != "signpath":
        raise ValueError("SignPath configuration requires BLOCKHARBOR_SIGN_MODE=signpath")
    if (environment.get("GITHUB_ACTIONS") != "true"
            or environment.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or environment.get("GITHUB_REPOSITORY") != "dedt1mon/BlockHarbor"
            or environment.get("GITHUB_REF") != "refs/heads/main"
            or environment.get("GITHUB_EVENT_NAME") not in {"push", "workflow_dispatch"}
            or not re.fullmatch(r"[0-9a-f]{40}", environment.get("GITHUB_SHA", ""))):
        raise ValueError("Production SignPath requests require GitHub-hosted main builds of dedt1mon/BlockHarbor")
    organization = _required(environment, "SIGNPATH_ORGANIZATION_ID")
    try:
        parsed = uuid.UUID(organization)
    except (ValueError, AttributeError):
        raise ValueError("SIGNPATH_ORGANIZATION_ID must be the organization UUID assigned by SignPath") from None
    if str(parsed) != organization.lower() or parsed.int == 0:
        raise ValueError("SIGNPATH_ORGANIZATION_ID must be the organization UUID assigned by SignPath")
    for name in ("SIGNPATH_PROJECT_SLUG", "SIGNPATH_SIGNING_POLICY_SLUG"):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", _required(environment, name)):
            raise ValueError(name + " must be a configured SignPath slug")
    _required(environment, "SIGNPATH_API_TOKEN")
    _required(environment, "BLOCKHARBOR_SIGN_SUBJECT")
    if not (Path(project) / "LICENSE").is_file():
        raise ValueError("Publish the author's approved open-source LICENSE before enabling SignPath")


def _signature_fields(path):
    """Read the two PE header fields Authenticode is allowed to change."""
    with Path(path).open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            raise ValueError("Expected a Windows PE executable")
        pe = struct.unpack_from("<I", header, 60)[0]
        if not 64 <= pe <= 1024 * 1024:
            raise ValueError("Unexpected PE header position")
        stream.seek(pe)
        coff = stream.read(24)
        if len(coff) != 24 or coff[:4] != b"PE\0\0":
            raise ValueError("Expected a Windows PE executable")
        optional_size = struct.unpack_from("<H", coff, 20)[0]
        optional = stream.read(optional_size)
        if len(optional) != optional_size or optional_size < 2:
            raise ValueError("Incomplete PE optional header")
        directory = {0x10B: 96, 0x20B: 112}.get(struct.unpack_from("<H", optional)[0])
        if directory is None or len(optional) < directory + 40:
            raise ValueError("Missing PE signature directory")
        offset, length = struct.unpack_from("<II", optional, directory + 32)
        return pe + 24 + 64, pe + 24 + directory + 32, offset, length


def verify_signed_payload(original, signed):
    """Reject every change except the PE checksum and appended signature.

    In particular the self-extracting launcher's overlay must stay byte-for-byte
    identical. A valid signature for another build is not sufficient.
    """
    original, signed = Path(original), Path(signed)
    if original.is_symlink() or signed.is_symlink() or not original.is_file() or not signed.is_file():
        raise ValueError("Expected regular unsigned and signed release files")
    if original.name != signed.name:
        raise ValueError("The signed release filename does not match its input")
    if _has_embedded_signature(original):
        raise ValueError("The uploaded SignPath input must be unsigned")
    if not _has_embedded_signature(signed):
        raise ValueError("SignPath returned an unsigned file")
    check, directory, before_offset, before_size = _signature_fields(original)
    signed_check, signed_directory, offset, size = _signature_fields(signed)
    length = original.stat().st_size
    if (before_offset or before_size or (check, directory) != (signed_check, signed_directory)
            or not length <= offset <= length + 7 or not 8 <= size <= MAX_SIGNATURE
            or signed.stat().st_size != offset + size):
        raise ValueError("The signed artifact has an unexpected PE or signature layout")
    with original.open("rb") as before, signed.open("rb") as after:
        position = 0
        while position < length:
            count = min(CHUNK, length - position)
            left, right = bytearray(before.read(count)), bytearray(after.read(count))
            if len(left) != count or len(right) != count:
                raise ValueError("Incomplete release artifact")
            for start, end in ((check, check + 4), (directory, directory + 8)):
                lower, upper = max(position, start), min(position + count, end)
                if lower < upper:
                    left[lower - position:upper - position] = bytes(upper - lower)
                    right[lower - position:upper - position] = bytes(upper - lower)
            if left != right:
                raise ValueError("The signed artifact changed executable or bundled payload bytes")
            position += count
        if any(after.read(offset - length)):
            raise ValueError("Unexpected bytes before the Authenticode certificate")


def adopt_signed_file(original, directory, signer):
    if signer.mode != "signpath":
        raise ValueError("Only SignPath output may be adopted by this command")
    original, directory = Path(original), Path(directory)
    if original.is_symlink():
        raise ValueError("Expected a regular unsigned release file")
    original = original.resolve(strict=True)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Missing signed artifact directory")
    entries = list(directory.iterdir())
    if len(entries) != 1 or entries[0].name != original.name:
        raise ValueError("The signed artifact must contain exactly the requested EXE")
    signed = entries[0]
    verify_signed_payload(original, signed)
    # Keep the original intact on every validation error and retain the signed
    # download for audit. Replace only after the local Windows trust checks.
    with tempfile.TemporaryDirectory(dir=original.parent, prefix=".signpath-") as temporary:
        staged = Path(temporary) / original.name
        shutil.copyfile(signed, staged)
        verify_signed_payload(original, staged)
        signer.verify(staged)
        os.replace(staged, original)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("check")
    adopt = commands.add_parser("adopt")
    adopt.add_argument("--original", required=True, type=Path)
    adopt.add_argument("--signed-directory", required=True, type=Path)
    args = parser.parse_args()
    if args.action == "check":
        check_configuration()
        print("SignPath configuration present; Foundation approval and signing policy remain enforced by SignPath.")
    else:
        adopt_signed_file(args.original, args.signed_directory, Signer.from_environment())
        print("Adopted the verified SignPath signature without changing the build payload.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc))
        raise SystemExit(1)
