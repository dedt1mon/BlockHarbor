"""Small owned image shape for managed-Java unit/integration tests only.

These bytes are not a JVM. Real native acceptance uses the complete publisher
image and unpatched production catalog, separately from this helper.
"""

import copy
import hashlib
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from launcher import execution_java as java


PAYLOADS = {
    "bin/java.exe": b"MZ-owned-java-fixture",
    "bin/server/jvm.dll": b"MZ-owned-jvm-fixture",
    "bin/zip.dll": b"MZ-owned-zip-fixture",
    "conf/security/java.security": b"owned-security-settings",
    "lib/modules": b"owned-module-image",
    "lib/security/cacerts": b"owned-trust-store",
    "lib/tzdb.dat": b"owned-time-zone-rules",
    "legal/java.base/LICENSE": b"owned-test-license",
    "release": b'JAVA_VERSION="21.0.13.1"\n',
}


def write_image(cache, *, version=java.VERSION):
    """Write a tiny ordinary managed tree and return its mocked catalog."""
    root = Path(cache) / java.ROOT
    files = []
    for relative, raw in sorted(PAYLOADS.items()):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        sha1 = hashlib.sha1(raw).hexdigest()
        files.append({"path": relative, "size": len(raw), "sha1": sha1,
                      "sha256": hashlib.sha256(raw).hexdigest(),
                      "url": "https://piston-data.mojang.com/v1/objects/" + sha1 + "/" + path.name,
                      "executable": relative.startswith("bin/")})
    marker = Path(cache) / java.MARKER
    marker.write_text(version, encoding="ascii")
    return {"format": java.FORMAT, "component": java.COMPONENT,
            "platform": java.PLATFORM, "version": java.VERSION,
            "root": java.ROOT, "executable": java.EXECUTABLE,
            "manifest": {"url": "https://piston-meta.mojang.com/v1/packages/24da0f69072f1c2a97918923d89e78ff75e0d6d6/manifest.json",
                         "size": 148566, "sha1": "24da0f69072f1c2a97918923d89e78ff75e0d6d6",
                         "sha256": java.PUBLISHER_SHA256},
            "directories": sorted(java._parents(PAYLOADS)), "files": files}


@contextmanager
def mock_image(spec):
    """Opt into the Windows adapter and tiny catalog, never global os.name."""
    with patch.object(java, "_HOST_SUPPORTED", True), patch.object(
            java, "catalog", side_effect=lambda: copy.deepcopy(spec)):
        yield
