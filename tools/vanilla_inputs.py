"""Verify offline catalog inputs against an independent, reviewed SHA-256 lock."""

import hashlib
import json
import re
from pathlib import Path


class Inputs:
    def __init__(self, directory, lock):
        self.directory = Path(directory).resolve(strict=True)
        if not lock or Path(lock).resolve().is_relative_to(self.directory):
            raise ValueError("Supply a reviewed --client-sha256 JSON file outside the client directory")
        self.pins = json.loads(Path(lock).read_bytes())
        if not isinstance(self.pins, dict):
            raise ValueError("Expected a map of client filenames to SHA-256 hashes")

    def read(self, filename):
        if not re.fullmatch(r"manifest\.json|[0-9]+(?:\.[0-9]+){1,3}\.(?:json|jar|txt)", filename):
            raise ValueError("Unexpected client input name")
        path = self.directory / filename
        if path.resolve() != path or not path.is_file():
            raise ValueError("Invalid client input path")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != self.pins.get(filename):
            raise ValueError("Unreviewed input or SHA-256 mismatch: " + filename)
        return raw
