"""Deterministic JSON canonicalization and SHA-256 fingerprinting. Standard library only."""
from hashlib import sha256
import json


def encode(data) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(data) -> str:
    return sha256(encode(data).encode()).hexdigest()
