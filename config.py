"""Local preferences and persistent browser-profile paths."""

import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

APP_NAME = "占南弦创作的奶蛙普法小助手"
APP_DATA_DIR = "NaiwaAssistant"
SOURCE_VERSION = "1.1.0"
ASSETS = Path(__file__).resolve().parent / "assets"
MASCOT = ASSETS / "support_mascot.png"
SITE_URL = "https://gxpf.sft.gxzf.gov.cn/portal/exam/login"
TEST_TRIGGER = "114514"
SETTING_LIMITS = {"delay": (1, 100, 10), "skip_delay": (1, 100, 10),
                  "submit_minutes": (1, 150, 1)}


def committed_setting(name: str, text: str, current: float | int) -> tuple[float | int, bool]:
    text = text.strip()
    if name == "delay" and text == TEST_TRIGGER:
        return current, True
    minimum, maximum, scale = SETTING_LIMITS[name]
    try:
        value = Decimal(text)
        if not value.is_finite():
            return current, False
    except InvalidOperation:
        return current, False
    value = min(Decimal(maximum) / scale, max(Decimal(minimum) / scale, value))
    ticks = int((value * scale).to_integral_value(rounding=ROUND_HALF_UP))
    return (ticks if scale == 1 else ticks / scale), False


def build_version() -> str:
    if os.getenv("GITHUB_REF_TYPE") == "tag":
        tag = os.getenv("GITHUB_REF_NAME", "")
        if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?", tag):
            return tag[1:]
        raise ValueError("Build tags must use vMAJOR.MINOR.PATCH[-PRERELEASE].")
    return SOURCE_VERSION


def installed_version() -> str:
    try:
        return (ASSETS / "app-version.txt").read_text(encoding="ascii").strip() or SOURCE_VERSION
    except (OSError, ValueError):
        return SOURCE_VERSION


APP_VERSION = installed_version()


def prepare_icon() -> None:
    if not MASCOT.is_file():
        return
    from PIL import Image, ImageOps

    with Image.open(MASCOT) as source:
        icon = ImageOps.pad(source.convert("RGBA"), (256, 256), Image.Resampling.LANCZOS)
        sizes = [(side, side) for side in (16, 32, 48, 64, 128, 256)]
        icon.save(ASSETS / "app.ico", sizes=sizes)


def compile_windows(arguments: list[str]) -> int:
    version = build_version()
    numeric = version.split("-", 1)[0]
    version_path = ASSETS / "app-version.txt"
    previous = version_path.read_bytes() if version_path.is_file() else None
    version_path.write_text(version, encoding="ascii")
    try:
        return subprocess.call([sys.executable, "-m", "nuitka", "--product-name=" + APP_NAME,
                                "--file-description=" + APP_NAME,
                                "--product-version=" + numeric, "--file-version=" + numeric,
                                *arguments])
    finally:
        if previous is None:
            version_path.unlink(missing_ok=True)
        else:
            version_path.write_bytes(previous)


def app_dir() -> Path:
    if os.name == "nt" and os.getenv("APPDATA"):
        return Path(os.environ["APPDATA"]) / APP_DATA_DIR
    suffix = str(os.getuid()) if hasattr(os, "getuid") else "local"
    return Path(tempfile.gettempdir()) / f"{APP_DATA_DIR}-{suffix}"


@dataclass
class Config:
    license_key: str = ""
    api_base_url: str = ""
    delay: float = 0.8
    skip_delay: float = 3.0
    submit_minutes: int = 3
    auto_next: bool = True
    bing_fallback: bool = True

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
                normalized, _ = committed_setting(name, str(value), getattr(defaults, name))
                setattr(defaults, name, normalized)
        minutes = data.get("submit_minutes")
        if type(minutes) is int and 1 <= minutes <= 150:
            defaults.submit_minutes = minutes
        for name in ("auto_next", "bing_fallback"):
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



if __name__ == "__main__":
    command = sys.argv[1]
    if command == "icon":
        prepare_icon()
    elif command == "version":
        print(build_version())
    elif command == "compile":
        sys.exit(compile_windows(sys.argv[2:]))
    else:
        raise SystemExit(f"Unknown build command: {command}")
