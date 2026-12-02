from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .safety import normalize_project_path
from .settings import SettingsStore


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class ProjectLibrary:
    def __init__(self, store: SettingsStore, *, max_recent: int = 40):
        self.store = store
        self.max_recent = max(1, int(max_recent))

    def _all(self) -> list[dict[str, Any]]:
        """Every stored project, cleaned and ordered, with nothing dropped.

        This is the full set. `list()` is a capped *view* of it for the UI, and
        the two must not be the same thing: the mutators used to read the capped
        list, edit it and write it back, so opening a project silently deleted
        every project past the cap from disk. Adding a 6th project with a cap of
        5 lost the oldest one, permanently, with no error anywhere.
        """
        data = self.store.load()
        rows = data.get("projects", [])
        if not isinstance(rows, list):
            return []
        cleaned: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("path"), str):
                continue
            path = str(Path(row["path"]).expanduser().resolve())
            if path in seen:
                continue
            seen.add(path)
            cleaned.append({
                "path": path,
                "favorite": bool(row.get("favorite", False)),
                "last_opened": str(row.get("last_opened") or ""),
            })
        cleaned.sort(key=lambda x: (not x["favorite"], x["last_opened"]), reverse=False)
        favorites = [x for x in cleaned if x["favorite"]]
        recent = sorted((x for x in cleaned if not x["favorite"]), key=lambda x: x["last_opened"], reverse=True)
        return favorites + recent

    def list(self) -> list[dict[str, Any]]:
        rows = self._all()
        favorites = [x for x in rows if x["favorite"]]
        recent = [x for x in rows if not x["favorite"]]
        return favorites + recent[: self.max_recent]

    def add(self, raw_path: str, *, favorite: bool = False) -> list[dict[str, Any]]:
        path = str(normalize_project_path(raw_path))
        rows = self._all()
        existing = next((r for r in rows if r["path"] == path), None)
        if existing:
            existing["favorite"] = bool(favorite or existing["favorite"])
            existing["last_opened"] = _now()
        else:
            rows.append({"path": path, "favorite": bool(favorite), "last_opened": _now()})
        self._save(rows)
        return self.list()

    def set_favorite(self, raw_path: str, favorite: bool) -> list[dict[str, Any]]:
        path = str(normalize_project_path(raw_path))
        rows = self._all()
        found = False
        for row in rows:
            if row["path"] == path:
                row["favorite"] = bool(favorite)
                found = True
                break
        if not found:
            rows.append({"path": path, "favorite": bool(favorite), "last_opened": _now()})
        self._save(rows)
        return self.list()

    def forget(self, raw_path: str) -> list[dict[str, Any]]:
        path = str(Path(raw_path).expanduser().resolve())
        rows = [r for r in self._all() if r["path"] != path]
        self._save(rows)
        return self.list()

    def _save(self, rows: list[dict[str, Any]]) -> None:
        data = self.store.load()
        data["projects"] = rows
        self.store.save(data)
