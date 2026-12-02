from __future__ import annotations

"""Process-level runtime services for the packaged desktop app.

Everything here exists because a frozen, windowed Windows build is a harsher
environment than `python app.py`:

* there is no console, so `print()` can hit a `None` stream and raise
  (`safe_print`), and an uncaught exception dies silently with no traceback
  anywhere a user could find it (`install_crash_handler`);
* the EXE may sit in a read-only location such as `Program Files`, where the
  portable `.grw/` folder next to it cannot be created (`state_dir`);
* double-clicking an already-running app must raise the open window instead of
  starting a second server on a second port (`single_instance`);
* Windows groups taskbar buttons and picks the taskbar icon by Application
  User Model ID, which a Python process does not set on its own
  (`set_app_user_model_id`).

Stdlib only, and every function is non-fatal: on any unexpected failure they
degrade to the behavior the app had before, never raising into the caller.
"""

import ctypes
import os
import sys
import traceback
from pathlib import Path
from typing import Any

APP_NAME = "GitRepoWorkbench"
APP_ID = "GitRepoWorkbench.Desktop"
STATE_DIR_NAME = ".grw"
WINDOW_TITLE = APP_NAME

# Win32 MessageBox flags used by message_box().
MB_OK = 0x0
MB_YESNO = 0x4
MB_ICONERROR = 0x10
MB_ICONWARNING = 0x30
MB_ICONINFORMATION = 0x40
MB_SETFOREGROUND = 0x10000
IDYES = 6

_state_dir_cache: Path | None = None


def is_frozen() -> bool:
    """True inside a PyInstaller build (the packaged EXE)."""
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """Folder the application lives in: the EXE's folder, or the source root."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def bundle_dir() -> Path:
    """Folder holding bundled data files (`frontend/`, `assets/`).

    PyInstaller unpacks a one-file build into `sys._MEIPASS`; from source the
    data sits in the project root.
    """
    return Path(getattr(sys, "_MEIPASS", app_dir()))


def _is_writable(directory: Path) -> bool:
    """Can we actually create and write files in `directory`? Never raises."""
    probe = directory / ".grw-write-probe"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        return True
    except Exception:
        return False
    finally:
        try:
            probe.unlink()
        except Exception:
            pass


def state_dir(*, refresh: bool = False) -> Path:
    """Where settings, logs and caches are written: `.grw/` beside the app.

    Strictly portable, by explicit owner requirement: everything this app
    writes must live under its own folder, so deleting that folder removes
    every trace and nothing is left taking space somewhere else. There is no
    `%LOCALAPPDATA%` / XDG fallback — a read-only install location is reported
    to the user (see `writable_state_dir`) rather than silently redirected
    outside the folder they can see. `GRW_STATE_DIR` still overrides, for
    tests and for deliberately relocating the whole state directory.
    """
    global _state_dir_cache
    if _state_dir_cache is not None and not refresh:
        return _state_dir_cache
    override = (os.environ.get("GRW_STATE_DIR") or "").strip()
    _state_dir_cache = Path(override).expanduser() if override else app_dir() / STATE_DIR_NAME
    return _state_dir_cache


def writable_state_dir() -> bool:
    """Can the portable state folder actually be created and written to?"""
    return _is_writable(state_dir())


def data_dir(name: str) -> Path:
    """A named subfolder of the portable state directory, created on demand.

    Every cache a child process would otherwise scatter across the user
    profile (uv's download cache, WebView2's user data, temp downloads) is
    pointed at one of these.
    """
    path = state_dir() / name
    try:
        path.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return path


def portable_child_env(parent: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for a child process, with every cache aimed inside `.grw/`.

    `bcode` runs `uv`, which by default downloads Python runtimes and packages
    into `%LOCALAPPDATA%\\uv` and `~/.cache` — hundreds of megabytes outside
    this folder, shared with (and therefore able to disturb) other projects on
    the same machine using the same stack. Redirecting the documented cache
    variables keeps that footprint inside our own directory: delete the app
    folder and it is all gone, and nothing another project depends on is
    touched.
    """
    env = dict(parent if parent is not None else os.environ)
    tools = data_dir("tools")
    env.update({
        "UV_CACHE_DIR": str(tools / "uv-cache"),
        "UV_PYTHON_INSTALL_DIR": str(tools / "uv-python"),
        "UV_TOOL_DIR": str(tools / "uv-tools"),
        "UV_TOOL_BIN_DIR": str(tools / "uv-bin"),
        "XDG_CACHE_HOME": str(tools / "cache"),
        "XDG_DATA_HOME": str(tools / "data"),
        "XDG_STATE_HOME": str(tools / "state"),
        "XDG_CONFIG_HOME": str(tools / "config"),
        "TMPDIR": str(data_dir("tmp")),
        "TEMP": str(data_dir("tmp")),
        "TMP": str(data_dir("tmp")),
    })
    return env


def safe_print(*values: Any, stream: Any = None, **kwargs: Any) -> None:
    """`print()` that cannot raise.

    A windowed PyInstaller build has no console: `sys.stdout` can be `None`,
    and writing to it raises `AttributeError` — which is how a diagnostic
    message turns into a crash. Console output is a nicety; losing it must
    never take the app down.
    """
    target = stream if stream is not None else sys.stdout
    if target is None:
        return
    try:
        print(*values, file=target, **kwargs)
        target.flush()
    except Exception:
        pass


def message_box(text: str, *, title: str = APP_NAME, style: int = MB_OK | MB_ICONINFORMATION) -> int:
    """Show a native Windows message box. Returns the clicked button id, or 0.

    The only way a windowed build can talk to its user before the web view
    exists. A no-op (returns 0) off Windows or when user32 is unavailable.
    """
    if os.name != "nt":
        return 0
    try:
        return int(ctypes.windll.user32.MessageBoxW(None, str(text), str(title), style | MB_SETFOREGROUND))
    except Exception:
        return 0


def ask_yes_no(text: str, *, title: str = APP_NAME, icon: int = MB_ICONWARNING) -> bool:
    """Native Yes/No prompt. False when the user declines or no UI is available."""
    return message_box(text, title=title, style=MB_YESNO | icon) == IDYES


def set_app_user_model_id(app_id: str = APP_ID) -> None:
    """Give the process its own taskbar identity.

    Without this, Windows groups the window under the host interpreter and can
    show the interpreter's icon instead of ours in the taskbar and Alt-Tab.
    """
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(str(app_id))
    except Exception:
        pass


def find_app_window(title: str = WINDOW_TITLE) -> int:
    """HWND of a visible window whose title contains `title`, else 0."""
    if os.name != "nt":
        return 0
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found: list[int] = []

        def _on_window(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if title in buf.value:
                found.append(int(hwnd))
                return False
            return True

        callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(_on_window)
        user32.EnumWindows(callback, 0)
        return found[0] if found else 0
    except Exception:
        return 0


def activate_window(hwnd: int) -> bool:
    """Restore and focus a window. Best-effort — foreground rules can refuse."""
    if os.name != "nt" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


class SingleInstance:
    """Named-mutex guard so a second launch hands over to the running app.

    Held for the process lifetime; Windows releases the mutex when the process
    exits, including on a crash, so a stale lock cannot lock the user out.
    Off Windows (and on any failure) this always reports "first instance" —
    degrading to the previous behavior rather than refusing to start.
    """

    def __init__(self, name: str = f"Local\\{APP_NAME}-single-instance"):
        self.name = name
        self._handle: Any = None
        self.is_first: bool = True

    def acquire(self) -> bool:
        if os.name != "nt":
            return True
        try:
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.CreateMutexW(None, False, self.name)
            already_exists = kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS
            if not handle:
                return True
            self._handle = handle
            self.is_first = not already_exists
            return self.is_first
        except Exception:
            return True

    def release(self) -> None:
        if not self._handle:
            return
        try:
            ctypes.windll.kernel32.CloseHandle(self._handle)
        except Exception:
            pass
        finally:
            self._handle = None


def install_crash_handler(*, show_dialog: bool | None = None) -> None:
    """Route uncaught exceptions to the log file, and to a dialog when windowed.

    A windowed build has nowhere to print a traceback, so an unexpected error
    looks like the app vanishing. Every crash now lands in `.grw/logs/grw.log`
    (already redacted) and, in the packaged build, the user is told where to
    look instead of being left guessing.
    """
    if show_dialog is None:
        show_dialog = is_frozen()
    previous = sys.excepthook

    def _hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            previous(exc_type, exc_value, exc_tb)
            return
        detail = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        log_path = state_dir() / "logs" / "grw.log"
        try:
            from logging import getLogger

            getLogger("grw.crash").error("uncaught exception\n%s", detail)
        except Exception:
            pass
        safe_print(detail, stream=sys.stderr)
        if show_dialog:
            message_box(
                f"{APP_NAME} hit an unexpected error and has to close.\n\n"
                f"{exc_type.__name__}: {exc_value}\n\n"
                f"The full details were written to:\n{log_path}",
                title=f"{APP_NAME} — unexpected error",
                style=MB_OK | MB_ICONERROR,
            )

    sys.excepthook = _hook
