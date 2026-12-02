#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path
import zipfile

# Build output and caches, private local state, editor/agent scratch, and the
# vendored BrowserCode runtime (~200 MB, and install_bcode() fetches it on
# demand) all stay out of a source release.
SKIP_PARTS = {
    ".git", ".pytest_cache", "__pycache__", "dist", "build", "release", ".worktrees",
    "venv", ".venv", "node_modules",
    ".grw",                      # runtime state: settings, model cache, activity logs
    "BCODE", ".bcode", ".uv",    # vendored BrowserCode/uv runtime, downloaded on demand
    ".freebuff", ".serena", ".idea", ".vscode",
}
SKIP_SUFFIXES = {".pyc", ".pyo"}
SKIP_NAMES = {".DS_Store"}


def source_files(root: Path, output: Path | None = None):
    root = root.resolve()
    output = output.resolve() if output else None
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in SKIP_PARTS for part in rel.parts):
            continue
        if path.is_symlink():
            raise ValueError(f"refusing source symlink: {rel.as_posix()}")
        if not path.is_file() or path.suffix in SKIP_SUFFIXES or path.name in SKIP_NAMES:
            continue
        if output and path.resolve() == output:
            continue
        if path.suffix.lower() in {".zip"} or path.name.endswith(".sha256"):
            continue
        yield path, rel.as_posix()


def build_zip(root: Path, output: Path) -> Path:
    root = Path(root).resolve(); output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path, rel in source_files(root, output):
            info = zipfile.ZipInfo(rel, date_time=(2026, 9, 8, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o755 if path.name in {"start.sh", "package_source.py"} else 0o644) << 16
            zf.writestr(info, path.read_bytes())
    return output


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    path = build_zip(args.root, args.output)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
