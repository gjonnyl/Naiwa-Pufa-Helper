"""Generate an optional obfuscated signing key for a release build."""

import os
import secrets
from pathlib import Path

destination = Path(__file__).resolve().parents[1] / "core" / "_build_signing.py"
key = os.environ.get("NAIWA_SIGNING_KEY", "").encode("utf-8")
if key:
    mask = secrets.token_bytes(16)
    encoded = bytes(byte ^ mask[index % len(mask)] for index, byte in enumerate(key))
    parts = tuple(encoded[index:index + 8] for index in range(0, len(encoded), 8))
    destination.write_text(f"MASK = {mask!r}\nPARTS = {parts!r}\n", encoding="utf-8")
else:
    destination.unlink(missing_ok=True)
