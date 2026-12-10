import hashlib
import re

from core import device


def test_linux_fingerprint_is_stable(monkeypatch):
    monkeypatch.setattr(device.sys, "platform", "linux")
    monkeypatch.setattr(device.uuid, "getnode", lambda: 123)
    first = device.device_id()
    monkeypatch.setattr(device.uuid, "getnode", lambda: 456)
    assert device.device_id() == first
    assert re.fullmatch("[a-f0-9]{32}", first)


def test_windows_uses_machine_guid_and_mac(monkeypatch):
    monkeypatch.setattr(device.sys, "platform", "win32")
    monkeypatch.setattr(device, "_machine_guid", lambda: "machine-guid")
    monkeypatch.setattr(device.uuid, "getnode", lambda: 0xAA1122334455)
    expected = hashlib.sha256(b"machine-guid:aa1122334455").hexdigest()[:32]
    assert device.device_id() == expected
