"""The desktop app's few saved choices (settings.json in the data folder)."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

QUALITIES = {"720p": (1280, 720), "1080p": (1920, 1080)}


@dataclass
class Settings:
    quality: str = "720p"
    mirror: bool = False
    check_updates: bool = True

    @classmethod
    def load(cls, folder: Path) -> "Settings":
        s = cls()
        try:
            raw = json.loads((folder / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return s
        if isinstance(raw, dict):
            if raw.get("quality") in QUALITIES:
                s.quality = raw["quality"]
            for key in ("mirror", "check_updates"):
                if isinstance(raw.get(key), bool):
                    setattr(s, key, raw[key])
        return s

    def save(self, folder: Path) -> None:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "settings.json").write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        except OSError:
            pass  # a read-only profile shouldn't stop the camera

    @property
    def size(self) -> tuple[int, int]:
        return QUALITIES[self.quality]
