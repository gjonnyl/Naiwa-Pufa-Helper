"""Local preferences and persistent browser-profile paths."""

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

APP_NAME = "NaiwaAssistant"
SITE_URL = "https://gxpf.sft.gxzf.gov.cn/portal/exam/login"
TEST_LICENSE = "TEST-LOCAL-MODE"


def app_dir() -> Path:
    if os.name == "nt" and os.getenv("APPDATA"):
        return Path(os.environ["APPDATA"]) / APP_NAME
    suffix = str(os.getuid()) if hasattr(os, "getuid") else "local"
    return Path(tempfile.gettempdir()) / f"{APP_NAME}-{suffix}"


@dataclass
class Config:
    license_key: str = ""
    api_base_url: str = ""
    delay: float = 0.8
    skip_delay: float = 3.0
    submit_minutes: int = 3
    auto_next: bool = True
    bing_fallback: bool = True
    test_mode: bool = False

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        path = path or app_dir() / "config.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        defaults = cls(api_base_url=os.getenv("NAIWA_API_BASE_URL", ""))
        if not isinstance(data, dict):
            return defaults
        for name in ("license_key", "api_base_url"):
            if isinstance(data.get(name), str):
                setattr(defaults, name, data[name])
        for name in ("delay", "skip_delay"):
            value = data.get(name)
            if type(value) in (int, float) and 0.1 <= value <= 10.0:
                setattr(defaults, name, float(value))
        minutes = data.get("submit_minutes")
        if type(minutes) is int and 1 <= minutes <= 150:
            defaults.submit_minutes = minutes
        for name in ("auto_next", "bing_fallback", "test_mode"):
            if type(data.get(name)) is bool:
                setattr(defaults, name, data[name])
        return defaults

    def save(self, path: Path | None = None) -> None:
        path = path or app_dir() / "config.json"
        write_json(path, asdict(self))


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
