"""Paths, fixed lists and app settings.

App settings (demo mode, model name) live in a small JSON file rather than in the
database, because they decide *which* database is opened.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from urllib.parse import urlparse

PROJECT_DIR = Path(__file__).resolve().parent.parent

THEMES = [
    "service speed",
    "staff behaviour",
    "coffee/beverage quality",
    "food quality",
    "pricing/value",
    "cleanliness",
    "ambience/seating",
    "order accuracy",
    "delivery/packaging",
    "other",
]
SENTIMENTS = ["positive", "neutral", "negative"]
WASTE_REASONS = ["expired", "unsold at closing", "damaged", "prep error", "other"]
REVIEW_SOURCES = ["Google", "Zomato", "Swiggy", "Other"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def data_dir() -> Path:
    """Folder holding the databases. Tests point this elsewhere with an env variable."""
    path = Path(os.environ.get("OUTLET_INSIGHTS_DATA", PROJECT_DIR / "data"))
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class Settings:
    demo_mode: bool = True
    model: str = "qwen3:8b"
    ollama_url: str = "http://127.0.0.1:11434"
    timeout_seconds: int = 120

    @property
    def db_path(self) -> Path:
        return data_dir() / ("demo.db" if self.demo_mode else "outlet_insights.db")


def is_local_url(url: str) -> bool:
    """True only for an http(s) address on this machine, so data cannot leave the laptop."""
    try:
        parsed = urlparse(url)
        return parsed.scheme in {"http", "https"} and parsed.hostname in LOCAL_HOSTS
    except ValueError:
        return False


def _settings_file() -> Path:
    return data_dir() / "settings.json"


def load_settings() -> Settings:
    try:
        raw = json.loads(_settings_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Settings()
    if not isinstance(raw, dict):
        return Settings()
    defaults = Settings()
    values = {}
    for f in fields(Settings):
        default = getattr(defaults, f.name)
        value = raw.get(f.name, default)
        values[f.name] = value if type(value) is type(default) else default
    settings = Settings(**values)
    if not is_local_url(settings.ollama_url):
        settings.ollama_url = defaults.ollama_url
    return settings


def save_settings(settings: Settings) -> None:
    if not is_local_url(settings.ollama_url):
        raise ValueError("The Ollama address must be on this laptop (localhost or 127.0.0.1).")
    target = _settings_file()
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
    temp.replace(target)
