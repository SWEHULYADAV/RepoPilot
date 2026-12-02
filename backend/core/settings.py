from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SECRET_KEY_FRAGMENTS = ("token", "password", "secret", "cookie", "credential")


class SettingsStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}

    def save(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            raise ValueError("settings must be an object")
        cleaned = {
            str(k): v
            for k, v in data.items()
            if not any(fragment in str(k).lower() for fragment in SECRET_KEY_FRAGMENTS)
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(cleaned, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.path)
