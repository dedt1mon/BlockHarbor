"""Owned Windows handoff fixture; no Minecraft or network access."""

import json
import os
from pathlib import Path
import sys
import time


control = Path(sys.argv[1])
value = {
    "arguments": sys.argv[2:],
    "cwd": str(Path.cwd()),
    "environment": os.environ.get("BH_HANDOFF_UNICODE"),
    "stdin": sys.stdin.read(),
}
os.write(1, b"owned stdout must go to DEVNULL\n")
os.write(2, "owned stderr: проверка\n".encode("utf-8"))
temporary = control / "probe.json.tmp"
temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
temporary.replace(control / "probe.json")
deadline = time.monotonic() + 90
while not (control / "exit.gate").is_file():
    if time.monotonic() >= deadline:
        raise TimeoutError("Owned probe exit gate timed out")
    time.sleep(0.02)
sys.exit(259)
