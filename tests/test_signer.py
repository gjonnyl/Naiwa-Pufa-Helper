import hashlib
import hmac

import pytest

from core import signer


def test_signature_matches_known_hmac_vector():
    message = "what do ya want for nothing?"
    assert signer.sign(message[:8], message[8:17], message[17:], b"Jefe") == (
        "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"
    )


def test_signer_uses_utf8_and_exact_field_order():
    expected = hmac.new(b"secret", "1700000000device卡".encode(), hashlib.sha256).hexdigest()
    assert signer.sign("1700000000", "device", "卡", b"secret") == expected


def test_embedded_key_and_environment_override(monkeypatch):
    monkeypatch.delenv("NAIWA_SIGNING_KEY", raising=False)
    monkeypatch.setattr(signer, "MASK", b"\x01")
    monkeypatch.setattr(signer, "PARTS", (b"`c", b"b"))
    assert signer.signing_key() == b"abc"
    monkeypatch.setenv("NAIWA_SIGNING_KEY", "different")
    assert signer.signing_key() == b"different"


def test_missing_key_fails_explicitly(monkeypatch):
    monkeypatch.delenv("NAIWA_SIGNING_KEY", raising=False)
    monkeypatch.setattr(signer, "PARTS", ())
    with pytest.raises(ValueError, match="NAIWA_SIGNING_KEY"):
        signer.signing_key()
