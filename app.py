#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
import threading
import webbrowser

from backend.core.runtime import (
    APP_NAME,
    MB_ICONWARNING,
    MB_OK,
    SingleInstance,
    activate_window,
    ask_yes_no,
    find_app_window,
    install_crash_handler,
    is_frozen,
    message_box,
    safe_print,
    state_dir,
    writable_state_dir,
)
from backend.desktop import (
    WEBVIEW2_DOWNLOAD_URL,
    launch_app_window,
    launch_desktop,
    runtime_mode,
)
from backend.web import Application, start_server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="GitRepoWorkbench: repository intelligence + Git/GitHub workstation")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--desktop", action="store_true", help="use the native desktop window (the default everywhere)")
    mode.add_argument("--browser", action="store_true", help="run the local web UI in the default browser instead of the app window")
    parser.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1", "localhost", "::1"])
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--no-open", action="store_true", help="do not open a browser automatically")
    parser.add_argument("--no-single-instance", action="store_true", help="allow a second copy to run alongside the first")
    parser.add_argument("--self-test", action="store_true", help="print local capability status as JSON and exit")
    parser.add_argument("--mcp", action="store_true",
                        help="run as a Model Context Protocol server on stdio instead of opening the GUI")
    parser.add_argument("--pick-folder", nargs="?", const="", default=None, metavar="START_DIR",
                        help="open the native folder picker, print the choice and exit (used internally by the UI)")
    return parser


def browser_mode(app: Application, *, host: str, port: int, open_browser: bool) -> int:
    """Run the loopback web UI. Opens the default browser unless told not to."""
    server = start_server(app, host=host, port=port)
    actual_port = int(server.server_address[1])
    display_host = "127.0.0.1" if host == "::1" else host
    url = f"http://{display_host}:{actual_port}/"
    if open_browser:
        threading.Timer(0.2, lambda: webbrowser.open(url)).start()
    safe_print(f"{APP_NAME} {app.system_status()['version']} running at {url}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


def _offer_browser_fallback() -> bool:
    """The app window could not open. Ask before dropping the user into a browser.

    Only the packaged build asks: a source run has a console, where the reason
    was already printed. The point is that "desktop app" is a promise — if it
    cannot be kept, the user decides what happens next rather than finding
    their work in a browser tab they never asked for.
    """
    if not is_frozen():
        return True
    wants_browser = ask_yes_no(
        f"{APP_NAME} could not open its app window, because the Microsoft Edge WebView2 "
        "Runtime is not installed on this PC.\n\n"
        "Yes Run this session in your web browser instead.\n"
        "No Close, so you can install the runtime first:\n"
        "     winget install Microsoft.EdgeWebView2Runtime",
        title=f"{APP_NAME} — app window unavailable",
    )
    if not wants_browser:
        webbrowser.open(WEBVIEW2_DOWNLOAD_URL)
    return wants_browser


def _warn_read_only_install() -> None:
    """A folder we cannot write to means no settings, no logs, no BrowserCode."""
    text = (
        f"{APP_NAME} keeps all of its data in the folder it runs from, and that folder is "
        f"not writable:\n\n{state_dir().parent}\n\n"
        "Move the app somewhere like your Desktop or Documents folder. Until then, settings, "
        "logs and recent projects cannot be saved."
    )
    safe_print(text)
    if is_frozen():
        message_box(text, title=f"{APP_NAME} — folder is read-only", style=MB_OK | MB_ICONWARNING)


def desktop_mode(app: Application, args: argparse.Namespace) -> int:
    """Open the native app window, and only leave it on the user's say-so.

    A real application window owned by this process: its own taskbar entry and
    this app's icon, no browser anywhere in sight. It used to hang on startup —
    that was our own JS bridge sending pywebview's introspection into an
    endless walk (see DesktopBridge); with that fixed the WebView2 window comes
    up responsive.
    """
    code = -1
    try:
        code = launch_desktop(app)
    except RuntimeError as exc:
        # pywebview itself is missing - degrade quietly, no traceback.
        safe_print(f"Native window unavailable: {exc}")
    if code == -1:
        # No pywebview, or WebView2 Runtime missing (a legacy-engine window is
        # refused on purpose). Next best thing that is still a window and not a
        # browser tab: a chromeless Edge app window.
        code = launch_app_window(app)
    if code in (-1, -2):
        if not _offer_browser_fallback():
            return 3
        safe_print("Continuing in browser mode.")
        return browser_mode(app, host=args.host, port=args.port, open_browser=not args.no_open)
    return code


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.pick_folder is not None:
        # Dialog-only mode: no server, no window, and no single-instance guard —
        # this *is* a child of a running instance. The UI shells out to it so
        # the folder picker runs on a real main thread of its own.
        from backend.dialogs import PICK_SENTINEL, pick_folder_dialog
        chosen = pick_folder_dialog(args.pick_folder or "")
        safe_print(PICK_SENTINEL + chosen)
        return 0
    install_crash_handler()
    app = Application()
    if args.self_test:
        status = app.system_status()
        safe_print(json.dumps(status, ensure_ascii=False, sort_keys=True))
        return 0 if status.get("python_ok") and status.get("git", {}).get("available") else 2
    if args.mcp:
        # MCP over stdio: no window, no server, no single-instance guard. The
        # client that spawned us owns the lifecycle.
        from backend.mcp_server import main as mcp_main
        return mcp_main()
    if not writable_state_dir():
        _warn_read_only_install()
    guard = SingleInstance()
    if not args.no_single_instance and not guard.acquire():
        # Already running: raise that window instead of starting a second
        # server on a second port with a second copy of the settings file.
        safe_print(f"{APP_NAME} is already running.")
        if not activate_window(find_app_window()):
            message_box(f"{APP_NAME} is already running.", title=APP_NAME)
        return 0
    try:
        if runtime_mode(args) == "desktop":
            return desktop_mode(app, args)
        return browser_mode(app, host=args.host, port=args.port, open_browser=not args.no_open)
    finally:
        guard.release()


if __name__ == "__main__":
    raise SystemExit(main())
