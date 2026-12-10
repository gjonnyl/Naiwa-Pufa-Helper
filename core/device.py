"""Cross-platform device identification."""

import hashlib
import sys
import uuid


def _machine_guid() -> str:
    import winreg

    for view in (winreg.KEY_WOW64_64KEY, 0):
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                access=winreg.KEY_READ | view,
            ) as key:
                return str(winreg.QueryValueEx(key, "MachineGuid")[0]).strip().lower()
        except OSError:
            continue
    return ""


def device_id() -> str:
    if sys.platform == "win32":
        node = f"{uuid.getnode():012x}"
        seed = f"{_machine_guid()}:{node}"
    else:
        seed = "NaiwaAssistant:stable-test-device:v1"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]
