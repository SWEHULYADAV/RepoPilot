from __future__ import annotations

"""Desktop shell launch (pywebview) and runtime detection.

`launch_desktop` is the shell: a native window owned by this process, hosting
WebView2 through pywebview. Two fallbacks sit behind it, each a step further
from "a desktop app" and each used only when the one above is impossible — a
chromeless Edge app window (`launch_app_window`), then browser mode, which the
packaged build will not enter without asking (see `app._offer_browser_fallback`).

Why engine detection lives here: on Windows, pywebview falls back to the legacy
MSHTML (IE) engine when the WebView2 Runtime is missing. MSHTML renders this
app slowly and the single-threaded WinForms message pump makes the window go
"Not Responding" during startup — the classic report is `python app.py` feeling
frozen. `_webview2_runtime_present` therefore gates the window: a legacy-engine
shell is refused outright, with the one-line fix reported where the user can
actually see it, rather than opened in a state that looks like a hang.
"""

import importlib.util
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
import urllib.request

from backend.core.runtime import (
    APP_NAME,
    MB_ICONERROR,
    MB_ICONWARNING,
    MB_OK,
    data_dir,
    is_frozen,
    message_box,
    safe_print,
    set_app_user_model_id,
)
from backend.web import Application, start_server

WEBVIEW2_DOWNLOAD_URL = "https://developer.microsoft.com/microsoft-edge/webview2/"

# Some Windows machines have a UI Automation client (Narrator, remote-desktop tooling, etc.)
# that walks pywebview's WinForms/WebView2 native-bridge properties and trips a caught, logged,
# non-fatal exception per property (occasionally a RecursionError on the accessibility Bounds
# getter). It doesn't crash the window, but it floods stderr. Quiet it before pywebview logs
# anything; PYWEBVIEW_LOG must be set before `import webview` to take effect.
os.environ.setdefault("PYWEBVIEW_LOG", "critical")


def desktop_available() -> bool:
    return importlib.util.find_spec("webview") is not None


def runtime_mode(args: Any) -> str:
    """Decide which front-end mode should run for this invocation.

    Returns "desktop" or "browser". Never raises; any detection failure
    degrades toward the robust choice for the current install.

    Both the standalone EXE and a source run default to the app window: this
    is a desktop app, so it should open as one rather than as a tab in
    whatever browser happens to be running. `--browser` still forces a tab.
    """
    if getattr(args, "desktop", False):
        return "desktop"
    if getattr(args, "browser", False):
        return "browser"
    return "desktop"

def _server_port(server: Any) -> Any:
    try:
        return int(server.server_address[1])
    except Exception:
        return None


def _find_edge() -> str:
    """Locate msedge.exe (standard install paths, then PATH). Empty if absent."""
    pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
    pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
    lad = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(lad) / "Microsoft" / "Edge" / "Application" / "msedge.exe" if lad else None,
    ]
    for candidate in candidates:
        if candidate and candidate.is_file():
            return str(candidate)
    return shutil.which("msedge") or ""


def launch_app_window(app: Application | None = None) -> int:
    """Open the UI in a dedicated Edge 'app window' (no browser chrome).

    The fallback below `launch_desktop`, for machines where pywebview is absent
    (a source run without the desktop extra) or its engine is unusable. It
    renders with Edge's Chromium and skips the WinForms layer entirely, so it
    still looks and behaves like an application window rather than a browser
    tab — but it depends on an Edge install and cannot carry the app icon or
    the JS bridge, which is why it is second.

    Returns 0 after the window closes, or -2 when no suitable Edge install
    exists (the caller then asks the user before going to browser mode). A
    stable port is preferred so localStorage (theme) and logins survive
    restarts; a random port is used when it is taken.
    """
    if os.name != "nt":
        return -2
    edge = _find_edge()
    if not edge:
        return -2

    application = app or Application()
    try:
        server = start_server(application, host="127.0.0.1", port=8765)
    except OSError:
        server = start_server(application, host="127.0.0.1", port=0)
    port = _server_port(server)
    url = f"http://127.0.0.1:{port}/"
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="GitRepoWorkbenchHTTP")
    thread.start()
    _wait_until_ready(url)

    # Inside `.grw/`, not %TEMP%: nothing this app creates may live outside the
    # application folder. A stable path (rather than a per-launch random one)
    # also means the theme and any sign-in survive a restart.
    profile = data_dir("edge-profile")
    try:
        proc = subprocess.Popen(
            [
                edge,
                f"--app={url}",
                f"--user-data-dir={profile}",
                "--window-size=1380,900",
                "--no-first-run",
                "--no-default-browser-check",
            ],
        )
    except OSError:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        return -2
    try:
        # Edge relaunches itself during startup (a spawned first instance can
        # hand off to another process and exit), so `proc.wait()` alone can
        # return while the window is still open. Wait on window liveness: as
        # long as a visible "GitRepoWorkbench…" window exists, keep serving.
        time.sleep(2.0)  # give the first window a moment to appear
        while True:
            if proc.poll() is not None and not _app_window_visible():
                break
            time.sleep(1.0)
    except KeyboardInterrupt:
        proc.terminate()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
    return 0


def _wait_until_ready(url: str, *, timeout: float = 10.0) -> bool:
    """Poll a URL until it answers (best-effort)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0):
                return True
        except Exception:
            time.sleep(0.1)
    return False


def _app_window_visible() -> bool:
    """Is a visible window titled like the app open right now?

    The Edge app window carries the page title ("GitRepoWorkbench …"), so a
    cheap Win32 EnumWindows pass is enough. Used to keep the loopback server
    alive exactly as long as the standalone window is open — Edge re-executes
    itself on launch, so waiting on the spawned process alone is unreliable.
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found: list = []

        def _on_window(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if "GitRepoWorkbench" in buf.value:
                found.append(hwnd)
            return True

        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(
            _on_window
        )
        user32.EnumWindows(enum_proc, 0)
        return bool(found)
    except Exception:
        return True  # never shut the server down because detection failed


class DesktopBridge:
    """JS API exposed to the desktop window as `window.pywebview.api`.

    Every attribute here must be private (leading underscore) unless it is a
    method meant for the UI. pywebview builds the JS proxy by walking dir()
    of this object and RECURSING into any public non-callable attribute that
    has a __module__ (webview/util.py: get_functions). Holding the webview
    module and the Window object as public attributes therefore sent it
    walking the whole pywebview object graph: the generate_js_object thread
    never finished, the window never finished loading, and Windows painted it
    "(Not Responding)". Names starting with "_" are skipped, which is the fix.
    """

    def __init__(self, webview_module: Any):
        self._webview = webview_module
        self._window: Any = None


    def write_console(self, text: str) -> None:
        """Forward UI-side activity log lines to the host terminal.

        Called from the Activity Log so desktop users can see what the app is
        doing even when everything on screen looks quiet. Best-effort: any
        failure is swallowed (logging must never break the UI).
        """
        try:
            sys.stderr.write(str(text))
            sys.stderr.flush()
        except Exception:
            pass

    def choose_folder(self) -> str | None:
        if self._window is None:
            return None
        file_dialog = getattr(self._webview, "FileDialog", None)
        dialog_type = getattr(file_dialog, "FOLDER", None) if file_dialog is not None else None
        if dialog_type is None:
            dialog_type = getattr(self._webview, "FOLDER_DIALOG", None)  # ponytail: pre-6.x pywebview fallback, drop once min version bumped
        if dialog_type is None:
            return None
        result = self._window.create_file_dialog(dialog_type, allow_multiple=False)
        if not result:
            return None
        if isinstance(result, (list, tuple)):
            return str(result[0]) if result else None
        return str(result)

    def open_url(self, url: str | None) -> bool:
        """Open an http(s) URL in the OS browser (result links, release pages).

        The desktop WebView swallows target=_blank clicks, so the UI calls
        this bridge instead. Strictly http(s) with no embedded credentials;
        anything else is refused. Never raises — JS treats False as failure.
        """
        try:
            if not isinstance(url, str) or not url.strip():
                return False
            parts = urlsplit(url.strip())
            if parts.scheme.lower() not in {"http", "https"}:
                return False
            if not parts.hostname or parts.username or parts.password:
                return False
            return bool(webbrowser.open(url.strip()))
        except Exception:
            return False


def _webview2_runtime_present(module: Any) -> bool:
    """Is the WebView2 Runtime usable for EdgeChromium on this machine?

    Windows decision only. Modern Windows 10/11 ships the Runtime; stripped
    installs and old ISOs may not. Best-effort via a registry probe; anything
    inconclusive returns True so we try the good engine and let pywebview
    report its own error rather than blocking a working setup.
    """
    if os.name != "nt":
        return True
    try:
        import winreg
    except Exception:
        return True
    # pywebview checks these same keys (CoreWebView2RuntimeDirectory /
    # RuntimePath values under the WebView2 versions keys). Both the
    # WOW6432Node and the native view are checked: a per-machine install on
    # 64-bit Windows lands under the former, a per-user one under the latter,
    # and missing either reports a present runtime as absent.
    client = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for subkey in (rf"SOFTWARE\WOW6432Node\{client}", rf"SOFTWARE\{client}"):
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    value, _ = winreg.QueryValueEx(key, "pv")
                    if value and str(value).strip() not in {"", "0.0.0.0"}:
                        return True
            except OSError:
                continue
    return False


def _icon_path() -> str:
    """Locate the bundled .ico (source tree or PyInstaller bundle)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    for candidate in (base / "assets" / "icon.ico", base / "icon.ico"):
        if candidate.is_file():
            return str(candidate)
    return ""


DEFAULT_GEOMETRY = {"width": 1380, "height": 900}
MIN_WINDOW_SIZE = (960, 640)


def _load_geometry(application: Application) -> dict[str, int]:
    """Window size and position from the last session, sanity-checked.

    A window restored off-screen (monitor unplugged, resolution changed) is
    indistinguishable from an app that failed to start, so anything that does
    not look like a usable on-screen rectangle is discarded.
    """
    geometry = dict(DEFAULT_GEOMETRY)
    try:
        saved = application.settings.load().get("window")
    except Exception:
        return geometry
    if not isinstance(saved, dict):
        return geometry
    width, height = saved.get("width"), saved.get("height")
    if isinstance(width, int) and isinstance(height, int) and width >= MIN_WINDOW_SIZE[0] and height >= MIN_WINDOW_SIZE[1]:
        geometry["width"], geometry["height"] = min(width, 10000), min(height, 10000)
    x, y = saved.get("x"), saved.get("y")
    if isinstance(x, int) and isinstance(y, int) and -50 <= x <= 20000 and -50 <= y <= 20000:
        geometry["x"], geometry["y"] = x, y
    return geometry


def _save_geometry(application: Application, window: Any) -> None:
    """Persist the window rectangle. Never raises — this runs while closing."""
    try:
        data = application.settings.load()
        data["window"] = {
            "width": int(window.width), "height": int(window.height),
            "x": int(window.x), "y": int(window.y),
        }
        application.settings.save(data)
    except Exception:
        pass


def _report_missing_runtime() -> None:
    """Explain a missing WebView2 Runtime wherever the user can actually see it."""
    text = (
        "Microsoft Edge WebView2 Runtime is missing, so the app window cannot open.\n\n"
        "Install it once (it ships with Windows 11 and most Windows 10 machines):\n"
        "    winget install Microsoft.EdgeWebView2Runtime\n\n"
        f"or download it from {WEBVIEW2_DOWNLOAD_URL}"
    )
    safe_print(text)
    if is_frozen():
        # A packaged build has no console, so a printed hint reaches nobody.
        message_box(text, title=f"{APP_NAME} — WebView2 Runtime required", style=MB_OK | MB_ICONWARNING)


def launch_desktop(app: Application | None = None, *, webview_module: Any | None = None) -> int:
    """Open the native app window: a real window owned by this process.

    Returns -1 when the shell would run on the legacy MSHTML engine (WebView2
    Runtime missing on Windows); the caller is expected to fall back. Never
    starts a degraded window.
    """
    application = app or Application()
    if webview_module is None:
        try:
            import webview as webview_module  # type: ignore[no-redef]
        except ImportError as exc:
            raise RuntimeError("pywebview is not installed; use --browser or install requirements.txt") from exc
        logging.getLogger("pywebview").setLevel(logging.CRITICAL)  # belt-and-suspenders if PYWEBVIEW_LOG was ignored

    # Engine hardening: the legacy MSHTML (IE) fallback is why the window felt
    # slow and unresponsive. Refuse a degraded shell.
    if os.name == "nt" and not _webview2_runtime_present(webview_module):
        _report_missing_runtime()
        safe_print("Falling back to browser mode now.")
        return -1

    # Without an explicit AppUserModelID Windows groups the window under the
    # host interpreter and can show its icon in the taskbar instead of ours.
    set_app_user_model_id()

    server = start_server(application, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True, name="GitRepoWorkbenchHTTP")
    thread.start()
    bridge = DesktopBridge(webview_module)
    port = _server_port(server)
    try:
        geometry = _load_geometry(application)
        bridge._window = webview_module.create_window(
            APP_NAME,
            f"http://127.0.0.1:{port}/",
            js_api=bridge,
            min_size=MIN_WINDOW_SIZE,
            **geometry,
        )
        try:
            bridge._window.events.closing += lambda: _save_geometry(application, bridge._window)
        except Exception:
            pass  # geometry memory is a convenience, never a launch blocker
        # GRW_DEBUG=1 opens the desktop window with WebView2 devtools enabled.
        debug = os.environ.get("GRW_DEBUG", "").strip().lower() in {"1", "true", "yes"}
        # private_mode=False + a storage_path inside `.grw/` gives the web view
        # a persistent profile — the theme survives a restart — while keeping
        # WebView2's user-data folder inside the app folder instead of its
        # default spot under %LOCALAPPDATA%.
        options: dict[str, Any] = {
            "icon": _icon_path(), "debug": debug,
            "private_mode": False, "storage_path": str(data_dir("webview")),
        }
        opened = False
        for attempt in (options, {"icon": options["icon"], "debug": debug}, {"icon": options["icon"]}):
            try:
                webview_module.start(**attempt)
                opened = True
                break
            except TypeError:
                continue  # older pywebview: drop the newer keywords and retry
        if not opened:
            # Every signature was rejected, so no window was ever created.
            # Returning 0 here claimed success: app.py only falls back on -1/-2,
            # so the app would exit cleanly with nothing on screen and no
            # message. Raising RuntimeError is the path already wired to
            # "degrade to the Edge window, then the browser".
            raise RuntimeError(
                "pywebview rejected every supported start() signature; "
                "use --browser or install requirements.txt")
        return 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
