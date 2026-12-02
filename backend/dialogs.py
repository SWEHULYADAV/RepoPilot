from __future__ import annotations

"""Native OS folder picker.

Kept in its own stdlib-only module so both the web layer and app.py can use
it: backend.desktop already imports backend.web, so the picker cannot live
there without a cycle.

Two implementations, tried in this order by `pick_folder`:

1. `pick_folder_native` — the Windows shell dialog (`IFileOpenDialog` with
   `FOS_PICKFOLDERS`), driven in-process over COM. This is the folder picker
   the rest of Windows uses, and it costs nothing to open. It matters most in
   the packaged build: the one-file EXE unpacks itself on every launch, so the
   fallback below re-extracted ~20 MB each time the user clicked "Choose…".
2. `pick_folder_via_subprocess` — the portable Tk dialog, run in a short-lived
   child process. A dialog owns a UI event loop, so it cannot run on an HTTP
   worker thread; a child process keeps the server responsive and cannot
   destabilise it if the toolkit misbehaves.

Everything degrades to "" (treated as "cancelled"), never to an exception.
"""

import ctypes
import os
import subprocess
import sys
from ctypes import POINTER, byref, c_void_p
from pathlib import Path

PICK_SENTINEL = "GRW-PICKED:"
DIALOG_TITLE = "Choose a Git repository folder"

# --- Win32 / COM constants -------------------------------------------------
_S_OK = 0
_COINIT_APARTMENTTHREADED = 0x2
_RPC_E_CHANGED_MODE = -2147417850  # COM already initialised on this thread with another model
_CLSID_FILEOPENDIALOG = "{DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7}"
_IID_IFILEOPENDIALOG = "{D57C7288-D4AD-4768-BE02-9D969532D960}"
_IID_ISHELLITEM = "{43826D1E-E718-42EE-BC55-A1E261C37BFE}"
_CLSCTX_INPROC_SERVER = 0x1
_FOS_PICKFOLDERS = 0x20
_FOS_FORCEFILESYSTEM = 0x40
_FOS_PATHMUSTEXIST = 0x800
_SIGDN_FILESYSPATH = 0x80058000
# IFileOpenDialog vtable slots: IUnknown(0-2), IModalWindow(3), IFileDialog(4-26).
_VT_RELEASE = 2
_VT_SHOW = 3
_VT_SET_OPTIONS = 9
_VT_GET_OPTIONS = 10
_VT_SET_FOLDER = 12
_VT_SET_TITLE = 17
_VT_GET_RESULT = 20
# IShellItem vtable: IUnknown(0-2), BindToHandler(3), GetParent(4), GetDisplayName(5).
_VT_GET_DISPLAY_NAME = 5


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(text: str) -> _GUID:
    value = _GUID()
    if ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), byref(value)) != _S_OK:
        raise OSError(f"bad GUID: {text}")
    return value


def _method(interface: c_void_p, slot: int, restype, *argtypes):
    """Bind vtable slot `slot` of a COM interface pointer to a callable."""
    vtable = ctypes.cast(interface, POINTER(POINTER(c_void_p)))[0]
    prototype = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    return prototype(vtable[slot])


def _release(interface: c_void_p | None) -> None:
    if not interface:
        return
    try:
        _method(interface, _VT_RELEASE, ctypes.c_ulong)(interface)
    except Exception:
        pass


def pick_folder_native(initial: str = "", *, owner_hwnd: int = 0) -> str:
    """Open the Windows shell folder picker. "" when cancelled or unavailable.

    Runs on whichever thread calls it (COM is initialised apartment-threaded
    here), so an HTTP worker can drive it without a helper process. Raises
    `OSError` if the shell dialog cannot be used at all, which is the caller's
    signal to fall back to the portable Tk dialog.
    """
    if os.name != "nt":
        raise OSError("the shell folder picker is Windows-only")
    ole32 = ctypes.windll.ole32
    initialised = ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
    # S_FALSE (1) means "already initialised on this thread" — still ours to
    # balance. RPC_E_CHANGED_MODE means someone else owns the apartment: use
    # it without uninitialising it underneath them.
    must_uninitialise = initialised in (_S_OK, 1)
    if initialised not in (_S_OK, 1, _RPC_E_CHANGED_MODE):
        raise OSError(f"CoInitializeEx failed: 0x{initialised & 0xFFFFFFFF:08X}")
    dialog = c_void_p()
    item = c_void_p()
    try:
        hr = ole32.CoCreateInstance(
            byref(_guid(_CLSID_FILEOPENDIALOG)), None, _CLSCTX_INPROC_SERVER,
            byref(_guid(_IID_IFILEOPENDIALOG)), byref(dialog),
        )
        if hr != _S_OK or not dialog:
            raise OSError(f"CoCreateInstance(FileOpenDialog) failed: 0x{hr & 0xFFFFFFFF:08X}")

        options = ctypes.c_uint32()
        _method(dialog, _VT_GET_OPTIONS, ctypes.c_long, POINTER(ctypes.c_uint32))(dialog, byref(options))
        _method(dialog, _VT_SET_OPTIONS, ctypes.c_long, ctypes.c_uint32)(
            dialog, options.value | _FOS_PICKFOLDERS | _FOS_FORCEFILESYSTEM | _FOS_PATHMUSTEXIST
        )
        _method(dialog, _VT_SET_TITLE, ctypes.c_long, ctypes.c_wchar_p)(dialog, DIALOG_TITLE)

        start = Path(initial).expanduser() if initial else None
        if start is not None and start.is_dir():
            folder = c_void_p()
            hr = ctypes.windll.shell32.SHCreateItemFromParsingName(
                ctypes.c_wchar_p(str(start.resolve())), None, byref(_guid(_IID_ISHELLITEM)), byref(folder)
            )
            if hr == _S_OK and folder:
                _method(dialog, _VT_SET_FOLDER, ctypes.c_long, c_void_p)(dialog, folder)
                _release(folder)

        hr = _method(dialog, _VT_SHOW, ctypes.c_long, ctypes.c_void_p)(dialog, owner_hwnd or None)
        if hr != _S_OK:
            return ""  # cancelled (HRESULT_FROM_WIN32(ERROR_CANCELLED)) or closed

        hr = _method(dialog, _VT_GET_RESULT, ctypes.c_long, POINTER(c_void_p))(dialog, byref(item))
        if hr != _S_OK or not item:
            return ""
        name = ctypes.c_wchar_p()
        hr = _method(item, _VT_GET_DISPLAY_NAME, ctypes.c_long, ctypes.c_uint32, POINTER(ctypes.c_wchar_p))(
            item, _SIGDN_FILESYSPATH, byref(name)
        )
        if hr != _S_OK or not name.value:
            return ""
        chosen = str(name.value)
        ole32.CoTaskMemFree(name)
        return chosen
    finally:
        _release(item)
        _release(dialog)
        if must_uninitialise:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


def pick_folder_dialog(initial: str = "") -> str:
    """Open a folder picker on this process's main thread ("" if cancelled).

    Used by `app.py --pick-folder`, the child-process path. Tk is not safe to
    drive from a server worker thread, which is why the web layer shells out
    instead of calling this in-process.
    """
    try:
        import tkinter
        from tkinter import filedialog
    except Exception:
        return ""
    root = tkinter.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    try:
        start = initial if initial and Path(initial).is_dir() else None
        chosen = filedialog.askdirectory(title=DIALOG_TITLE, mustexist=True, initialdir=start)
    except Exception:
        chosen = ""
    finally:
        try:
            root.destroy()
        except Exception:
            pass
    return str(chosen or "")


def picker_command() -> list[str]:
    """Command that runs this app in folder-picker mode, frozen or from source."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--pick-folder"]
    return [sys.executable, str(Path(__file__).resolve().parents[1] / "app.py"), "--pick-folder"]


def pick_folder_via_subprocess(initial: str = "", *, timeout: float = 600.0) -> str:
    """Run the Tk picker in a short-lived child process and return the choice.

    Fallback for platforms without the Windows shell dialog, and for the case
    where COM refuses. Returns "" when cancelled or unavailable.
    """
    cmd = picker_command()
    if initial:
        cmd.append(initial)
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kwargs)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    for line in (proc.stdout or "").splitlines():
        if line.startswith(PICK_SENTINEL):
            return line[len(PICK_SENTINEL):].strip()
    return ""


def pick_folder(initial: str = "") -> str:
    """Ask the user for a folder, by whatever means this machine supports."""
    if os.name == "nt":
        try:
            from backend.core.runtime import find_app_window

            return pick_folder_native(initial, owner_hwnd=find_app_window())
        except Exception:
            pass  # shell dialog unavailable — fall through to the portable one
    return pick_folder_via_subprocess(initial)
