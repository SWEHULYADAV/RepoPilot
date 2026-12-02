import json
from pathlib import Path
import pytest

from backend.core.safety import (
    ConfirmationError,
    credentialed_remote,
    ensure_confirmation,
    normalize_project_path,
    validate_ref,
)
from backend.core.settings import SettingsStore


def test_project_path_resolves_and_exists(tmp_path):
    p = tmp_path / "repo"
    p.mkdir()
    assert normalize_project_path(str(p)) == p.resolve()


def test_project_path_rejects_missing(tmp_path):
    with pytest.raises(ValueError):
        normalize_project_path(str(tmp_path / "missing"))


@pytest.mark.parametrize("url", [
    "https://user:token@github.com/owner/repo.git",
    "https://token@github.com/owner/repo.git",
])
def test_credentialed_remote_detected(url):
    assert credentialed_remote(url)


@pytest.mark.parametrize("url", [
    "https://github.com/owner/repo.git",
    "git@github.com:owner/repo.git",
    "ssh://git@github.com/owner/repo.git",
])
def test_normal_remote_not_credentialed(url):
    assert not credentialed_remote(url)


@pytest.mark.parametrize("ref", ["-main", "--help", "refs/heads/-oops", "bad..name", "bad~name", "bad name"])
def test_unsafe_refs_rejected(ref):
    with pytest.raises(ValueError):
        validate_ref(ref)


@pytest.mark.parametrize("ref", ["main", "feature/ui", "release/v4.1", "bugfix-123"])
def test_normal_refs_allowed(ref):
    assert validate_ref(ref) == ref


def test_confirmation_requires_exact_token():
    with pytest.raises(ConfirmationError):
        ensure_confirmation("delete-repo", None)
    with pytest.raises(ConfirmationError):
        ensure_confirmation("delete-repo", "DELETE")
    ensure_confirmation("delete-repo", "delete-repo")


def test_default_settings_stay_inside_the_app_folder(tmp_path):
    from backend.web import _settings_default_path

    app_root = Path(__file__).resolve().parents[1]
    path = _settings_default_path()
    assert path.is_relative_to(app_root), f"settings escaped the app folder: {path}"


def test_settings_round_trip_without_secrets(tmp_path):
    store = SettingsStore(tmp_path / "settings.json")
    store.save({"mode": "simple", "recent_projects": ["C:/code/x"], "GH_TOKEN": "secret", "password": "oops"})
    data = json.loads((tmp_path / "settings.json").read_text())
    assert data["mode"] == "simple"
    assert "GH_TOKEN" not in data
    assert "password" not in data
    assert store.load()["recent_projects"] == ["C:/code/x"]
