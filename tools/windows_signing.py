"""Optional production Authenticode signing; see docs/windows-signing.md.

No certificate or private key is created, imported, exported, or trusted here.
The default is an unsigned build. An explicitly enabled signer fails closed.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

PE_SUFFIXES = {".exe", ".dll", ".pyd"}
_METADATA_KEYS = {"Endpoint", "CodeSigningAccountName", "CertificateProfileName", "CorrelationId", "ExcludeCredentials"}


def _required(environment, name):
    value = environment.get(name, "").strip()
    if not value or any(char in value for char in "\r\n\0"):
        raise ValueError(f"Set {name} to the publisher-provided signing value")
    return value


def _existing_file(value, name):
    path = Path(value).resolve()
    if not path.is_file():
        raise ValueError(f"{name} does not identify an installed file")
    return path


def _timestamp(value):
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or any(char in value for char in "\r\n\0")):
        raise ValueError("The RFC 3161 timestamp URL must be a public HTTP(S) endpoint without credentials")
    return value


def find_signtool(environment):
    explicit = environment.get("BLOCKHARBOR_SIGNTOOL", "").strip()
    if explicit:
        return _existing_file(explicit, "BLOCKHARBOR_SIGNTOOL")
    sdk = Path(environment.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits" / "10" / "bin"
    candidates = list(sdk.glob("*/x64/signtool.exe"))
    if candidates:
        return max(candidates, key=lambda p: tuple(int(n) for n in re.findall(r"\d+", p.parent.parent.name)))
    located = shutil.which("signtool.exe")
    if located:
        return Path(located).resolve()
    raise ValueError("Install the Windows SDK x64 SignTool or set BLOCKHARBOR_SIGNTOOL")


def _run(command, *, environment=None, input=None):
    if sys.platform != "win32":
        raise RuntimeError("Production Authenticode signing and trust verification require Windows")
    # Do not print command output: provider diagnostics can include credential
    # discovery details. Commands use argv, never a publisher-supplied shell.
    try:
        return subprocess.run([str(item) for item in command], env=environment, input=input,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Windows signature verification or the signing provider timed out") from None


def _has_embedded_signature(path):
    """Inspect only a bounded PE certificate directory, never the host catalog."""
    with Path(path).open("rb") as stream:
        length = os.fstat(stream.fileno()).st_size

        def read(offset, size):
            if offset < 0 or size < 0 or offset > length - size:
                raise ValueError("Invalid PE signature bounds")
            stream.seek(offset)
            data = stream.read(size)
            if len(data) != size:
                raise ValueError("Incomplete PE signature data")
            return data

        dos = read(0, 64)
        pe = struct.unpack_from("<I", dos, 0x3C)[0]
        if dos[:2] != b"MZ" or pe < 64:
            raise ValueError("Expected a Windows PE file for signature inspection")
        coff = read(pe, 24)
        if coff[:4] != b"PE\0\0":
            raise ValueError("Expected a Windows PE file for signature inspection")
        sections, optional_size = struct.unpack_from("<H", coff, 6)[0], struct.unpack_from("<H", coff, 20)[0]
        optional = read(pe + 24, optional_size)
        if len(optional) < 2:
            raise ValueError("Incomplete PE optional header")
        magic = struct.unpack_from("<H", optional)[0]
        directory = {0x10B: 96, 0x20B: 112}.get(magic)
        if directory is None or len(optional) < directory:
            raise ValueError("Invalid PE optional header")
        count = struct.unpack_from("<I", optional, directory - 4)[0]
        if count > (len(optional) - directory) // 8:
            raise ValueError("Invalid PE data directories")
        section_table = pe + 24 + optional_size
        headers_end = section_table + sections * 40
        image_end = max(headers_end, struct.unpack_from("<I", optional, 60)[0])
        for index in range(sections):
            size, start = struct.unpack_from("<II", read(section_table + index * 40, 40), 16)
            if size:
                if start < headers_end or start > length - size:
                    raise ValueError("Invalid PE section bounds")
                image_end = max(image_end, start + size)
        if image_end > length:
            raise ValueError("Invalid PE image bounds")
        offset, size = (0, 0) if count < 5 else struct.unpack_from("<II", optional, directory + 32)
        if offset == 0 and size == 0:
            return False
        if offset < image_end or offset % 8 or not 8 <= size <= 16 * 1024 * 1024 or offset > length - size:
            raise ValueError("Invalid embedded certificate table bounds")
        table = read(offset, size)
        cursor, entries = 0, 0
        while cursor < size:
            if entries >= 1024 or cursor > size - 8:
                raise ValueError("Incomplete embedded certificate entry")
            entry_size, revision, kind = struct.unpack_from("<IHH", table, cursor)
            padded = (entry_size + 7) & ~7
            if entry_size < 8 or padded > size - cursor or revision not in (0x100, 0x200) or kind != 2:
                raise ValueError("Invalid embedded certificate entry")
            if any(table[cursor + entry_size:cursor + padded]):
                raise ValueError("Invalid embedded certificate padding")
            cursor += padded
            entries += 1
        return True


class _WintrustFile(ctypes.Structure):
    _fields_ = [("cbStruct", ctypes.c_uint32), ("path", ctypes.c_wchar_p),
                ("hFile", ctypes.c_void_p), ("subject", ctypes.c_void_p)]


class _WintrustData(ctypes.Structure):
    _fields_ = [("cbStruct", ctypes.c_uint32), ("policy", ctypes.c_void_p), ("sip", ctypes.c_void_p),
                ("ui", ctypes.c_uint32), ("revocation", ctypes.c_uint32), ("choice", ctypes.c_uint32),
                ("file", ctypes.POINTER(_WintrustFile)), ("action", ctypes.c_uint32),
                ("state", ctypes.c_void_p), ("url", ctypes.c_wchar_p), ("flags", ctypes.c_uint32),
                ("context", ctypes.c_uint32), ("signature_settings", ctypes.c_void_p)]


class _ProviderSigner(ctypes.Structure):
    _fields_ = [("cbStruct", ctypes.c_uint32), ("verified_at", ctypes.c_uint32 * 2),
                ("certificates", ctypes.c_uint32), ("chain", ctypes.c_void_p),
                ("signer_type", ctypes.c_uint32), ("signer", ctypes.c_void_p),
                ("error", ctypes.c_uint32), ("countersigners", ctypes.c_uint32),
                ("counter_chain", ctypes.c_void_p), ("chain_context", ctypes.c_void_p)]


class _CertificateContext(ctypes.Structure):
    _fields_ = [("encoding", ctypes.c_uint32), ("data", ctypes.c_void_p), ("size", ctypes.c_uint32),
                ("info", ctypes.c_void_p), ("store", ctypes.c_void_p)]


class _ProviderCertificate(ctypes.Structure):
    # Only the documented prefix is needed; the provider owns the complete struct.
    _fields_ = [("cbStruct", ctypes.c_uint32), ("certificate", ctypes.POINTER(_CertificateContext))]


def _embedded_trust(path):
    """Verify WTD_CHOICE_FILE and read its own signer while its state is alive."""
    if sys.platform != "win32":
        raise RuntimeError("Embedded Authenticode trust verification requires Windows")
    trust = ctypes.WinDLL("wintrust", use_last_error=True)
    trust.WinVerifyTrust.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_WintrustData)]
    trust.WinVerifyTrust.restype = ctypes.c_int32
    trust.WTHelperProvDataFromStateData.argtypes = [ctypes.c_void_p]
    trust.WTHelperProvDataFromStateData.restype = ctypes.c_void_p
    trust.WTHelperGetProvSignerFromChain.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int32, ctypes.c_uint32]
    trust.WTHelperGetProvSignerFromChain.restype = ctypes.POINTER(_ProviderSigner)
    trust.WTHelperGetProvCertFromChain.argtypes = [ctypes.POINTER(_ProviderSigner), ctypes.c_uint32]
    trust.WTHelperGetProvCertFromChain.restype = ctypes.POINTER(_ProviderCertificate)
    file = _WintrustFile(ctypes.sizeof(_WintrustFile), str(Path(path).resolve()), None, None)
    data = _WintrustData()
    data.cbStruct = ctypes.sizeof(data)
    data.ui, data.choice, data.action = 2, 1, 1  # No UI, embedded file, VERIFY.
    data.flags = 0x80  # Check revocation along the chain, excluding the root.
    data.file = ctypes.pointer(file)
    policy = ctypes.create_string_buffer(uuid.UUID("00aac56b-cd44-11d0-8cc2-00c04fc295ee").bytes_le)
    try:
        status = trust.WinVerifyTrust(None, policy, ctypes.byref(data)) & 0xFFFFFFFF
        provider = trust.WTHelperProvDataFromStateData(data.state) if data.state else None
        signer = trust.WTHelperGetProvSignerFromChain(provider, 0, False, 0) if provider else None
        certificate = trust.WTHelperGetProvCertFromChain(signer, 0) if signer else None
        raw = None
        if certificate and certificate.contents.certificate:
            context = certificate.contents.certificate.contents
            if not context.data or not 0 < context.size <= 1024 * 1024:
                raise RuntimeError("Windows returned an invalid embedded signer certificate")
            raw = ctypes.string_at(context.data, context.size)
        counter = trust.WTHelperGetProvSignerFromChain(provider, 0, True, 0) if signer else None
        timestamp = bool(counter and counter.contents.error == 0 and counter.contents.certificates)
        return status, raw, timestamp
    finally:
        data.action = 2  # CLOSE is required even after a failed verification.
        trust.WinVerifyTrust(None, policy, ctypes.byref(data))


def _certificate_info(raw):
    # Decode only the certificate returned by the embedded-file trust provider.
    # Get-AuthenticodeSignature prefers a host catalog and must not be used here.
    script = """$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$raw = [Convert]::FromBase64String([Console]::In.ReadToEnd())
$certificate = [System.Security.Cryptography.X509Certificates.X509Certificate2]::new($raw)
try {
[pscustomobject]@{
  subject = $certificate.Subject
  issuer = $certificate.Issuer
  thumbprint = $certificate.Thumbprint
} | ConvertTo-Json -Compress
} finally { $certificate.Dispose() }
"""
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = _run([powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                  input=base64.b64encode(raw).decode("ascii"))
    if result.returncode:
        raise RuntimeError("Cannot inspect the embedded signer certificate")
    try:
        info = json.loads(result.stdout.lstrip("\ufeff"))
        if (not isinstance(info, dict) or set(info) != {"subject", "issuer", "thumbprint"}
                or any(not isinstance(value, str) or not value for value in info.values())
                or not re.fullmatch(r"[0-9a-fA-F]{40}", info["thumbprint"])):
            raise ValueError()
        return info
    except (ValueError, TypeError) as exc:
        raise RuntimeError("Windows returned an invalid Authenticode inspection result") from exc


def signature_info(path):
    """Report the portable embedded signature, independent of host catalogs."""
    empty = {"subject": None, "issuer": None, "thumbprint": None, "timestamp": False, "type": None}
    if not _has_embedded_signature(path):
        return {"status": "NotSigned", **empty}
    status, raw, timestamp = _embedded_trust(path)
    if not raw:
        if status == 0:
            raise RuntimeError("Windows did not return the verified embedded signer")
        return {"status": f"Invalid:0x{status:08X}", **empty, "type": "Authenticode"}
    return {"status": "Valid" if status == 0 else f"Invalid:0x{status:08X}",
            **_certificate_info(raw), "timestamp": timestamp, "type": "Authenticode"}


@dataclass(frozen=True)
class Signer:
    mode: str = "none"
    signtool: Path | None = None
    subject: str = ""
    timestamp: str = ""
    dlib: Path | None = None
    metadata: Path | None = None
    thumbprint: str = ""
    store: str = "My"
    machine_store: bool = False

    @property
    def enabled(self):
        return self.mode != "none"

    @property
    def inline(self):
        """Only these providers can sign files during a local build phase.

        SignPath signs immutable GitHub artifacts between build phases. Its
        certificate must never be used to recursively re-sign upstream files.
        """
        return self.mode in {"artifact", "store"}

    @classmethod
    def from_environment(cls, environment=None):
        environment = os.environ if environment is None else environment
        mode = environment.get("BLOCKHARBOR_SIGN_MODE", "none").strip().lower() or "none"
        if mode == "none":
            return cls()
        if mode not in {"artifact", "store", "signpath"}:
            raise ValueError("BLOCKHARBOR_SIGN_MODE must be none, artifact, store, or signpath")
        tool = find_signtool(environment)
        subject = _required(environment, "BLOCKHARBOR_SIGN_SUBJECT")
        if mode == "signpath":
            return cls(mode, tool, subject)
        if mode == "artifact":
            dlib = _existing_file(_required(environment, "BLOCKHARBOR_SIGN_DLIB"), "BLOCKHARBOR_SIGN_DLIB")
            metadata = _existing_file(_required(environment, "BLOCKHARBOR_SIGN_METADATA"), "BLOCKHARBOR_SIGN_METADATA")
            content = json.loads(metadata.read_text(encoding="utf-8-sig"))
            if not isinstance(content, dict) or set(content) - _METADATA_KEYS:
                raise ValueError("Artifact Signing metadata has unsupported fields; credentials must stay outside the metadata")
            endpoint = urlsplit(str(content.get("Endpoint", "")))
            if (endpoint.scheme != "https" or not endpoint.hostname
                    or not endpoint.hostname.endswith(".codesigning.azure.net")
                    or endpoint.path not in {"", "/"} or endpoint.username or endpoint.password
                    or endpoint.port or endpoint.query or endpoint.fragment):
                raise ValueError("Use the official regional Artifact Signing HTTPS endpoint")
            for field in ("CodeSigningAccountName", "CertificateProfileName"):
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", str(content.get(field, ""))):
                    raise ValueError(f"Artifact Signing metadata requires {field}")
            return cls(mode, tool, subject,
                       _timestamp(environment.get("BLOCKHARBOR_SIGN_TIMESTAMP", "http://timestamp.acs.microsoft.com")),
                       dlib=dlib, metadata=metadata)
        thumbprint = _required(environment, "BLOCKHARBOR_SIGN_THUMBPRINT").replace(" ", "").upper()
        if not re.fullmatch(r"[0-9A-F]{40}", thumbprint):
            raise ValueError("BLOCKHARBOR_SIGN_THUMBPRINT must be the certificate's SHA-1 thumbprint")
        store = environment.get("BLOCKHARBOR_SIGN_STORE", "My").strip()
        location = environment.get("BLOCKHARBOR_SIGN_STORE_LOCATION", "CurrentUser").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", store) or location not in {"CurrentUser", "LocalMachine"}:
            raise ValueError("Use a named Windows certificate store in CurrentUser or LocalMachine")
        return cls(mode, tool, subject, _timestamp(_required(environment, "BLOCKHARBOR_SIGN_TIMESTAMP")),
                   thumbprint=thumbprint, store=store, machine_store=location == "LocalMachine")

    def command(self, path):
        if not self.enabled:
            raise ValueError("No publisher signer is configured")
        if self.mode == "signpath":
            raise ValueError("SignPath signing requires the trusted GitHub artifact workflow")
        command = [str(self.signtool), "sign", "/fd", "SHA256", "/tr", self.timestamp, "/td", "SHA256"]
        if self.mode == "artifact":
            command += ["/dlib", str(self.dlib), "/dmdf", str(self.metadata)]
        else:
            command += ["/sha1", self.thumbprint, "/s", self.store]
            if self.machine_store:
                command.append("/sm")
        return command + [str(Path(path).resolve())]

    def verify(self, path, *, publisher=True, timestamp=True):
        if not self.enabled:
            raise ValueError("No publisher signer is configured")
        command = [str(self.signtool), "verify", "/pa", "/all"]
        if timestamp:
            command.append("/tw")
        result = _run(command + [str(Path(path).resolve())])
        # Exit 2 is a warning (including missing timestamp), not a signed release.
        if result.returncode:
            raise RuntimeError(f"Authenticode verification failed for {Path(path).name} (exit {result.returncode})")
        info = signature_info(path)
        if info["status"] != "Valid" or not info.get("subject") or info.get("subject") == info.get("issuer"):
            raise RuntimeError(f"A publicly trusted signature is required for {Path(path).name}")
        if timestamp and not info.get("timestamp"):
            raise RuntimeError(f"A trusted timestamp is required for {Path(path).name}")
        if publisher and (info.get("subject") != self.subject or info.get("type") != "Authenticode"):
            raise RuntimeError(f"The signing publisher does not match BLOCKHARBOR_SIGN_SUBJECT for {Path(path).name}")
        if publisher and self.mode == "store" and info.get("thumbprint", "").upper() != self.thumbprint:
            raise RuntimeError(f"The signing certificate does not match the configured thumbprint for {Path(path).name}")
        return info

    def sign(self, path, *, preserve_vendor=False):
        if not self.enabled:
            return
        if self.mode == "signpath":
            raise ValueError("SignPath signing requires the trusted GitHub artifact workflow")
        path = Path(path).resolve(strict=True)
        if preserve_vendor:
            current = signature_info(path)
            if current["status"] == "Valid" and current.get("type") == "Authenticode":
                self.verify(path, publisher=False, timestamp=False)
                return
            # A host catalog cannot hide or authorize replacing an invalid
            # embedded signature. Only a genuinely absent table may be signed.
            if current["status"] != "NotSigned":
                raise RuntimeError(f"Refusing to replace an invalid vendor signature in {path.name}")
        result = _run(self.command(path))
        if result.returncode:
            raise RuntimeError(f"Signing failed for {path.name} (exit {result.returncode}); no unsigned fallback")
        self.verify(path)
        print(f"Signed and verified {path.name}")

    def sign_runtime(self, root):
        if not self.enabled:
            return
        if self.mode == "signpath":
            raise ValueError("SignPath must not re-sign upstream runtime binaries")
        for path in sorted(Path(root).rglob("*")):
            if path.is_file() and path.suffix.lower() in PE_SUFFIXES:
                self.sign(path, preserve_vendor=True)


def write_report(paths, output, signer):
    files = []
    for path in paths:
        path = Path(path).resolve(strict=True)
        info = signer.verify(path) if signer.enabled else signature_info(path)
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        files.append({"file": path.name, "size": path.stat().st_size, "sha256": digest, **info})
    report = {"schema": 1, "mode": signer.mode, "files": files,
              "note": "Authenticode is publisher verification; it does not guarantee SmartScreen reputation."}
    Path(output).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("check")
    for action in ("sign", "verify", "report"):
        command = sub.add_parser(action)
        command.add_argument("files", type=Path, nargs="+")
        if action == "report":
            command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    signer = Signer.from_environment()
    if args.action == "check":
        if signer.enabled and sys.platform != "win32":
            raise RuntimeError("Production signing requires the Windows signing host")
        print("Publisher signing configured: " + signer.mode if signer.enabled else "Unsigned build: publisher signing is not configured")
    elif args.action == "report":
        write_report(args.files, args.output, signer)
    else:
        if not signer.enabled:
            raise ValueError("Explicit signing/verification requires a configured publisher signer")
        for path in args.files:
            getattr(signer, args.action)(path)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as exc:
        # Do not emit provider output or tracebacks that might include secrets.
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
