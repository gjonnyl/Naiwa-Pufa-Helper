"""Local preferences and persistent browser-profile paths."""

import json
import os
import tempfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path

APP_NAME = "NaiwaAssistant"
SITE_URL = "https://gxpf.sft.gxzf.gov.cn/"


def app_dir() -> Path:
    if os.name == "nt" and os.getenv("APPDATA"):
        return Path(os.environ["APPDATA"]) / APP_NAME
    suffix = str(os.getuid()) if hasattr(os, "getuid") else "local"
    return Path(tempfile.gettempdir()) / f"{APP_NAME}-{suffix}"


@dataclass
class Config:
    license_key: str = ""
    api_base_url: str = ""
    delay: float = 1.0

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
        for field in fields(defaults):
            value = data.get(field.name)
            if field.name == "delay":
                if type(value) in (int, float) and 0.5 <= value <= 5.0:
                    defaults.delay = float(value)
            elif isinstance(value, str):
                setattr(defaults, field.name, value)
        return defaults

    def save(self, path: Path | None = None) -> None:
        path = path or app_dir() / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as stream:
                temporary = Path(stream.name)
                json.dump(asdict(self), stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
