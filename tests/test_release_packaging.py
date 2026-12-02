from __future__ import annotations

from pathlib import Path
import json
import re
import tempfile
import unittest
import zipfile

from scripts.package_source import build_zip

ROOT = Path(__file__).resolve().parents[1]


class ReleasePackagingTests(unittest.TestCase):
    def test_release_files_and_desktop_dependencies_exist(self):
        required = ["README.md", "requirements.txt", "GitRepoWorkbench.spec"]
        for rel in required:
            self.assertTrue((ROOT / rel).is_file(), rel)
        deps = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
        self.assertIn("pywebview", deps)
        self.assertIn("pyinstaller", deps)

    def test_app_icon_is_multi_resolution_and_wired_everywhere(self):
        """The brand icon must exist, carry every UI size, and be referenced
        by the EXE build, the web UI, and the desktop shell launcher."""
        from PIL import Image

        icon = ROOT / "assets" / "icon.ico"
        self.assertTrue(icon.is_file(), "assets/icon.ico")
        with Image.open(icon) as img:
            sizes = {w for w, _h in img.info.get("sizes", set())}
        self.assertIn(16, sizes)
        self.assertIn(32, sizes)
        self.assertIn(256, sizes)
        spec = (ROOT / "GitRepoWorkbench.spec").read_text(encoding="utf-8")
        self.assertIn('icon="assets/icon.ico"', spec)
        self.assertIn('("assets", "assets")', spec)
        html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        self.assertIn('/assets/icon-32.png', html)
        self.assertIn('brand-mark', html)
        desktop = (ROOT / "backend" / "desktop.py").read_text(encoding="utf-8")
        self.assertIn("_icon_path", desktop)

    def test_every_asset_the_ui_references_actually_exists(self):
        """A missing icon 404s silently and nobody notices until it ships."""
        html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
        refs = sorted(set(re.findall(r'href="(/assets/[^"]+)"', html)))
        self.assertGreaterEqual(len(refs), 6, "expected the full favicon set to be declared")
        missing = [ref for ref in refs if not (ROOT / ref.lstrip("/")).is_file()]
        self.assertEqual(missing, [], "index.html references assets that are not on disk")

    def test_manifest_icons_exist_and_are_declared_standalone(self):
        manifest = json.loads((ROOT / "assets" / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(manifest["display"], "standalone")
        for icon in manifest["icons"]:
            self.assertTrue((ROOT / icon["src"].lstrip("/")).is_file(), icon["src"])

    def test_source_tree_has_no_docker_deployment_artifacts(self):
        forbidden = {"Dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"}
        found = {p.name for p in ROOT.rglob("*") if p.is_file() and p.name in forbidden}
        self.assertEqual(found, set())

    def test_source_zip_is_flat_clean_and_complete(self):
        with tempfile.TemporaryDirectory() as td:
            output = Path(td) / "GitRepoWorkbench_v0.1.zip"
            build_zip(ROOT, output)
            self.assertTrue(output.is_file())
            with zipfile.ZipFile(output) as zf:
                names = zf.namelist()
                self.assertIn("app.py", names)
                self.assertIn("frontend/index.html", names)
                self.assertIn("backend/web.py", names)
                self.assertIn("tests/test_git_service.py", names)
                self.assertIn("README.md", names)
                self.assertFalse(any(name.startswith("GitRepoWorkbench/") for name in names))
                self.assertFalse(any("/.git/" in f"/{name}" or "__pycache__" in name or name.endswith((".pyc", ".pyo")) for name in names))
                self.assertFalse(any(name.startswith(("dist/", "build/", ".pytest_cache/")) for name in names))
                self.assertEqual(len(names), len(set(names)))
                # Newer additions must actually ship.
                for required in ("LICENSE", "CHANGELOG.md", "pyproject.toml",
                                 "assets/icon.ico", "assets/manifest.webmanifest",
                                 "scripts/make_icon.py", ".github/workflows/ci.yml"):
                    self.assertIn(required, names)
                # Private local state and the vendored runtime must not.
                self.assertFalse(any(name.startswith((".grw/", "BCODE/", ".bcode/",
                                                      ".serena/", ".freebuff/")) for name in names),
                                 "source release must not carry local state or vendored binaries")


if __name__ == "__main__":
    unittest.main()
