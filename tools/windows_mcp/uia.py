"""Windows backend: Win32 (ctypes) for windows/screenshots, UI Automation for controls.

Windows only. All functions run on the thread that imported this module
(FastMCP calls sync tools on its event-loop thread), which is where
``uiautomation``/comtypes initialised COM.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import os
import re
import shutil
import subprocess
import time
from ctypes import wintypes

import uiautomation as auto
from uiautomation import uiautomation as _uia_impl

try:
    from .core import (
        NodeInfo,
        Snapshot,
        WindowInfo,
        WinMcpError,
        clean_document_text,
        clean_text,
        encode_png,
        ensure_fresh,
        escape_for_typing,
        find_window,
        free_area,
        interpolate,
        intersect,
        looks_like_path,
        lookup_id,
        match_selector,
        normalize_type,
        page,
        parse_element,
        parse_points,
        pick_start_app,
        render_tree,
        resolve_program,
        to_pixels,
    )
except ImportError:  # executed as a plain script
    from core import (  # type: ignore[no-redef]
        NodeInfo,
        Snapshot,
        WindowInfo,
        WinMcpError,
        clean_document_text,
        clean_text,
        encode_png,
        ensure_fresh,
        escape_for_typing,
        find_window,
        free_area,
        interpolate,
        intersect,
        looks_like_path,
        lookup_id,
        match_selector,
        normalize_type,
        page,
        parse_element,
        parse_points,
        pick_start_app,
        render_tree,
        resolve_program,
        to_pixels,
    )

# Physical pixels everywhere: UIA rectangles, SendInput and screenshots must agree
# on scaled monitors (a DPI-unaware process gets virtualised coordinates).
with contextlib.suppress(AttributeError, OSError):
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2

auto.Logger.SetLogFile("")  # no @AutomationLog.txt next to the server
auto.SetGlobalSearchTimeout(1)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
for _fn in (
    "IsWindow",
    "IsWindowVisible",
    "IsIconic",
    "SetForegroundWindow",
    "GetWindowTextLengthW",
):
    getattr(user32, _fn).argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.BringWindowToTop.argtypes = [wintypes.HWND]
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.WindowFromPoint.argtypes = [wintypes.POINT]
user32.WindowFromPoint.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.GetProcessId.argtypes = [wintypes.HANDLE]
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
gdi32.StretchBlt.argtypes = (
    [wintypes.HDC] + [ctypes.c_int] * 4 + [wintypes.HDC] + [ctypes.c_int] * 4 + [wintypes.DWORD]
)
gdi32.BitBlt.argtypes = (
    [wintypes.HDC] + [ctypes.c_int] * 4 + [wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
)
gdi32.GetDIBits.argtypes = [
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.UINT,
]

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x80
DWMWA_CLOAKED = 14
WM_CLOSE = 0x0010
SW_RESTORE = 9
GA_ROOT = 2
GA_ROOTOWNER = 3
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SKIP_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}

# Latest get_ui_tree result per window handle.
_snapshots: dict[int, Snapshot] = {}
_walker = None


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------


def _text(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _process_name(pid: int) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


def _cloaked(hwnd: int) -> bool:
    val = ctypes.c_int(0)
    dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val)
    )
    return bool(val.value)


def list_windows() -> list[WindowInfo]:
    handles: list[int] = []

    def cb(hwnd, _lparam):
        handles.append(hwnd)
        return True

    user32.EnumWindows(_ENUM_PROC(cb), 0)
    names: dict[int, str] = {}
    result = []
    for hwnd in handles:
        if not user32.IsWindowVisible(hwnd) or not user32.GetWindowTextLengthW(hwnd):
            continue
        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
            continue
        if _class(hwnd) in _SKIP_CLASSES or _cloaked(hwnd):
            continue
        pid = _pid(hwnd)
        if pid == os.getpid():
            continue
        if pid not in names:
            names[pid] = _process_name(pid)
        result.append(WindowInfo(hwnd, _text(hwnd), names[pid], pid, bool(user32.IsIconic(hwnd))))
    return result


def window(query: str) -> WindowInfo:
    return find_window(list_windows(), query)


def _is_foreground(hwnd: int) -> bool:
    fg = user32.GetForegroundWindow()
    return bool(fg) and (fg == hwnd or user32.GetAncestor(fg, GA_ROOT) == hwnd)


def _attach_and_activate(hwnd: int) -> None:
    """Share input state with the foreground thread so Windows allows the switch."""
    fg = user32.GetForegroundWindow()
    ours = kernel32.GetCurrentThreadId()
    theirs = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = bool(theirs and theirs != ours and user32.AttachThreadInput(ours, theirs, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(ours, theirs, False)


def focus(hwnd: int) -> bool:
    """Restore and activate *hwnd*; return whether it really is in the foreground."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    for attempt in range(4):
        if attempt == 1:
            # Windows only lets the process with the last input steal focus;
            # a synthetic Alt tap usually satisfies that rule.
            auto.PressKey(auto.Keys.VK_MENU, 0)
            auto.ReleaseKey(auto.Keys.VK_MENU, 0)
        elif attempt == 2:
            _attach_and_activate(hwnd)
        elif attempt == 3:
            auto.SwitchToThisWindow(hwnd)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.15)
        if _is_foreground(hwnd):
            return True
    return False


def _describe_window(hwnd: int) -> str:
    pid = _pid(hwnd)
    return f'"{_text(hwnd)}" ({_process_name(pid) or "?"}, handle {hwnd})'


def _require_foreground(hwnd: int, what: str) -> None:
    if focus(hwnd):
        return
    fg = user32.GetForegroundWindow()
    if fg and user32.GetAncestor(fg, GA_ROOTOWNER) == hwnd:
        raise WinMcpError(
            f"The window has a dialog open in front of it: {_describe_window(fg)}. "
            "Nothing was sent; look at the dialog with get_ui_tree first."
        )
    front = f" ({_describe_window(fg)} is in front)" if fg else ""
    raise WinMcpError(
        f"Could not bring the window to the foreground{front}. Nothing was sent ({what} "
        "would have reached the wrong window). Ask the user to click the window, then retry."
    )


def close(hwnd: int, wait: float = 2.0) -> str:
    title = _text(hwnd)
    _snapshots.pop(hwnd, None)
    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
            return f'Closed "{title}".'
        time.sleep(0.1)
    dialogs = [w for w in list_windows() if w.pid == _pid(hwnd) and w.handle != hwnd]
    hint = "".join(f"\n{w.line()}" for w in dialogs)
    return (
        f'"{title}" is still open; it is probably asking something (e.g. to save). '
        f"Inspect it with get_ui_tree.{hint}"
    )


# ---------------------------------------------------------------------------
# Launching
# ---------------------------------------------------------------------------


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
SEE_MASK_NOCLOSEPROCESS = 0x40
SEE_MASK_FLAG_NO_UI = 0x400


def _shell_execute(target: str, args: str) -> tuple[int | None, int]:
    """ShellExecute like Win+R does (documents, URLs, ``shell:`` links).

    Returns ``(pid, 0)`` on success (pid 0 when Windows does not hand out a
    process, e.g. for Store apps) and ``(None, win32_error)`` on failure.
    """
    info = _SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_FLAG_NO_UI
    info.lpVerb = "open"
    info.lpFile = target
    info.lpParameters = args or None
    info.nShow = 1
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        return None, ctypes.get_last_error()
    pid = 0
    if info.hProcess:
        pid = kernel32.GetProcessId(info.hProcess)
        kernel32.CloseHandle(info.hProcess)
    return pid, 0


# Explorer's desktop view: ShellWindows.FindWindowSW(desktop) -> IShellBrowser ->
# IShellView -> its background object -> IShellDispatch2.ShellExecute.
_CLSID_SHELL_WINDOWS = "{9BA05972-F6A8-11CF-A442-00A0C90A8F39}"
_SID_TOP_LEVEL_BROWSER = "{4C96BE40-915C-11CF-99D3-00AA004AE837}"


def _shell_execute_by_explorer(target: str, args: str) -> bool:
    """ShellExecute in Explorer's process instead of this one.

    MCP clients run this server in a Windows job object that kills every
    process of the job when the server stops (the MCP Python SDK sets
    ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``): a program started from here would
    close - with the user's unsaved work - when the conversation ends or the
    agent restarts. Started by Explorer it belongs to the user's session like
    one started from the Start menu. ``False`` when Explorer cannot be asked
    (no shell running, COM refused); the caller then starts it itself.
    Explorer shows its own message when the target does not exist, so only
    targets known to exist come here.
    """
    try:
        import pythoncom
        import pywintypes
        import win32com.client
        from win32com.shell import shell, shellcon
    except ImportError:
        return False
    try:
        with contextlib.suppress(pythoncom.com_error):
            pythoncom.CoInitialize()
        windows = win32com.client.Dispatch(
            pythoncom.CoCreateInstance(
                pywintypes.IID(_CLSID_SHELL_WINDOWS),
                None,
                pythoncom.CLSCTX_LOCAL_SERVER,
                pythoncom.IID_IDispatch,
            )
        )
        desktop = windows.FindWindowSW(
            shellcon.CSIDL_DESKTOP, None, shellcon.SWC_DESKTOP, 0, shellcon.SWFO_NEEDDISPATCH
        )
        provider = desktop._oleobj_.QueryInterface(pythoncom.IID_IServiceProvider)
        browser = provider.QueryService(
            pywintypes.IID(_SID_TOP_LEVEL_BROWSER), shell.IID_IShellBrowser
        )
        background = browser.QueryActiveShellView().GetItemObject(
            shellcon.SVGIO_BACKGROUND, pythoncom.IID_IDispatch
        )
        win32com.client.Dispatch(background).Application.ShellExecute(target, args, "", "open", 1)
        return True
    except Exception:  # noqa: BLE001 - any COM failure: start it ourselves
        return False


# A web address or protocol link (https:, ms-settings:, mailto:), not a drive ("C:").
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]+:", re.IGNORECASE)
_DRIVE = re.compile(r"^[a-z]:", re.IGNORECASE)


def _shell_execute_detached(target: str, args: str) -> tuple[int | None, int]:
    """Start *target*, which is known to exist (a file, a URL or protocol link,
    a Start menu app), so that it outlives this server - see
    :func:`_shell_execute_by_explorer`. Same result as :func:`_shell_execute`
    (pid 0: Explorer does not tell)."""
    if _shell_execute_by_explorer(target, args):
        return 0, 0
    return _shell_execute(target, args)


def _app_path(exe: str) -> str | None:
    """Executable registered under ``App Paths`` (how Win+R finds excel.exe)."""
    import winreg

    key = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}"
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, key) as k:
                value, _ = winreg.QueryValueEx(k, None)
        except OSError:
            continue
        path = os.path.expandvars(str(value).strip().strip('"'))
        if path and os.path.isfile(path):
            return path
    return None


def _powershell() -> str:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    path = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return path if os.path.isfile(path) else "powershell"


# PowerShell writes to a pipe in the console's OEM code page by default;
# force UTF-8 and decode the bytes ourselves so app names like "Übersetzer"
# survive (and a stray byte can never crash a reader thread).
_START_APPS_PS = (
    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
    "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"
)
_start_apps_cache: tuple[float, list[tuple[str, str]]] | None = None


def _start_apps() -> list[tuple[str, str]]:
    """Start-menu apps as ``(name, app_id)``; ``[]`` if they cannot be listed."""
    global _start_apps_cache
    if _start_apps_cache and time.monotonic() - _start_apps_cache[0] < 300:
        return _start_apps_cache[1]
    try:
        out = subprocess.run(
            [_powershell(), "-NoProfile", "-NonInteractive", "-Command", _START_APPS_PS],
            stdin=subprocess.DEVNULL,  # never let a child read the MCP channel
            capture_output=True,
            timeout=30,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        text = out.stdout.decode("utf-8", errors="replace").strip().lstrip("\ufeff")
        data = json.loads(text) if text else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    data = [data] if isinstance(data, dict) else data
    apps = [
        (str(d.get("Name") or ""), str(d.get("AppID") or ""))
        for d in data
        if isinstance(d, dict) and d.get("AppID")
    ]
    _start_apps_cache = (time.monotonic(), apps)
    return apps


def _win_error(code: int) -> str:
    text = ctypes.FormatError(code).strip() if code else ""
    return text or f"error {code}"


def _not_found(name: str) -> WinMcpError:
    return WinMcpError(
        f"Could not find a program called {name!r} (searched PATH, App Paths and the "
        "Start menu). Use the name shown in the Start menu (e.g. 'Excel', 'Calculator'), "
        "the .exe name (e.g. 'winword') or a full path."
    )


def _start(name_or_path: str, args: str, guard=None) -> tuple[str, int]:
    """Start *name_or_path*; return ``(label, pid)`` or raise a readable error.

    Tries, in order: the executable found on PATH / App Paths, the text as
    given (documents, folders, URLs, ``ms-settings:``/``shell:`` links), and
    the Start menu (Store apps such as the Windows 11 Notepad or Calculator).
    """
    failed: str | None = None  # first real launch failure, reported if nothing works
    target = resolve_program(
        name_or_path, which=shutil.which, app_path=_app_path, isfile=os.path.isfile
    )
    if target:
        if guard is not None:
            guard.program(target)  # a name like "edge" resolved to msedge.exe
        # A WindowsApps alias may point to a Store app that is not installed
        # (only a direct start can tell); Store apps never run in our job anyway.
        alias = "\\windowsapps\\" in target.lower()
        pid, err = (_shell_execute if alias else _shell_execute_detached)(target, args)
        if pid is not None:
            return os.path.basename(target), pid
        failed = f"Windows could not start {target!r}: {_win_error(err)}"

    plain = name_or_path.strip().strip('"')
    # Web addresses and protocol links exist by their scheme; for anything else
    # only a direct ShellExecute can say whether it exists.
    known = bool(_SCHEME.match(plain)) and not _DRIVE.match(plain)
    pid, err = (_shell_execute_detached if known else _shell_execute)(plain, args)
    if pid is not None:
        return plain, pid
    if looks_like_path(plain):
        raise WinMcpError(failed or f"Cannot open {plain!r}: {_win_error(err)}")

    app = pick_start_app(_start_apps(), plain)
    if app is not None:
        pid, err = _shell_execute_detached(f"shell:AppsFolder\\{app[1]}", args)
        if pid is not None:
            return app[0], pid
        failed = failed or f"Windows could not start {app[0]!r}: {_win_error(err)}"
    if failed:
        raise WinMcpError(failed)
    raise _not_found(name_or_path)


def launch(name_or_path: str, args: str = "", wait_seconds: float = 10.0, guard=None) -> str:
    """Start a program and report its new windows. *guard* (a ``core.Gate``) may
    refuse the resolved program, and windows of an off-limits program are not
    handed out (a Start menu name or a document can open one after all)."""
    if not name_or_path.strip():
        raise WinMcpError("Say which program to start, e.g. 'notepad' or 'Excel'.")
    before = {w.handle for w in list_windows()}
    label, pid = _start(name_or_path, args, guard)

    wait_seconds = min(max(0.0, wait_seconds), 60.0)
    deadline = time.monotonic() + wait_seconds
    new: list[WindowInfo] = []
    while True:
        new = [w for w in list_windows() if w.handle not in before]
        if new or time.monotonic() >= deadline:
            break
        time.sleep(0.25)
    if new:
        time.sleep(0.5)  # let the title settle and late siblings (splash -> main) appear
        new = [w for w in list_windows() if w.handle not in before] or new
    else:
        return (
            f"Started {label!r} but no new window appeared within {wait_seconds:g}s. "
            "It may have reused an existing window; call list_windows."
        )
    if guard is not None:
        for w in new:
            guard.window(w)
    new.sort(key=lambda w: w.pid != pid)  # the launched process first
    lines = "\n".join(w.line() for w in new)
    return f"Started {label!r}. New window(s):\n{lines}"


# ---------------------------------------------------------------------------
# UI tree and elements
# ---------------------------------------------------------------------------

# UIA calls fail with COMError (element gone, access denied) or, depending on
# the provider, ctypes/OS errors. Below, a failing read just means "this
# property/control is not available", hence the broad ``except Exception``.


def _children(control: auto.Control):
    global _walker
    if _walker is None:
        _walker = _uia_impl._AutomationClient.instance().IUIAutomation.ControlViewWalker
    try:
        elem = _walker.GetFirstChildElement(control.Element)
    except Exception:  # noqa: BLE001
        return
    while elem:
        child = auto.Control.CreateControlFromElement(elem)
        if child is not None:
            yield child
        try:
            elem = _walker.GetNextSiblingElement(elem)
        except Exception:  # noqa: BLE001
            return


def _pattern(control: auto.Control, pid: int):
    try:
        return control.GetPattern(pid)
    except Exception:  # noqa: BLE001
        return None


def describe(control: auto.Control) -> NodeInfo:
    try:
        info = NodeInfo(
            control_type=normalize_type(control.ControlTypeName),
            name=clean_text(control.Name),
            automation_id=clean_text(control.AutomationId, 60),
        )
    except Exception:  # noqa: BLE001
        return NodeInfo(control_type="Unavailable")
    states = info.states
    with contextlib.suppress(Exception):
        if not control.IsEnabled:
            states.append("disabled")
        if control.HasKeyboardFocus:
            states.append("focused")
        value = _pattern(control, auto.PatternId.ValuePattern)
        if value is not None and not control.IsPassword:
            info.value = clean_text(value.Value)
        toggle = _pattern(control, auto.PatternId.TogglePattern)
        if toggle is not None:
            states.append({0: "off", 1: "on"}.get(toggle.ToggleState, "mixed"))
        expand = _pattern(control, auto.PatternId.ExpandCollapsePattern)
        if expand is not None and expand.ExpandCollapseState in (0, 1):
            states.append("collapsed" if expand.ExpandCollapseState == 0 else "expanded")
        sel = _pattern(control, auto.PatternId.SelectionItemPattern)
        if sel is not None and sel.IsSelected:
            states.append("selected")
    return info


def _root(hwnd: int) -> auto.Control:
    if not user32.IsWindow(hwnd):
        _snapshots.pop(hwnd, None)
        raise WinMcpError("That window no longer exists. Call list_windows.")
    control = auto.ControlFromHandle(hwnd)
    if control is None:
        raise WinMcpError("UI Automation cannot access this window.")
    return control


def ui_tree(hwnd: int, max_depth: int, max_nodes: int) -> str:
    text, snap = render_tree(
        _root(hwnd), describe, _children, max_depth=max_depth, max_nodes=max_nodes
    )
    _snapshots[hwnd] = snap
    return text


def element(hwnd: int, ref: str) -> tuple[str, NodeInfo, auto.Control]:
    """Resolve an element id or selector to a live control of window *hwnd*."""
    kind, value = parse_element(ref)
    if kind == "id":
        info, control = lookup_id(_snapshots.get(hwnd), value)
        ensure_fresh(value, info, describe(control))
        return value, info, control
    _, snap = render_tree(_root(hwnd), describe, _children, max_depth=40, max_nodes=3000)
    info, control = match_selector(snap.elements.values(), value)
    return ref, info, control


def _label(info: NodeInfo) -> str:
    return f'{info.control_type} "{info.name}"' if info.name else info.control_type


def _real_click(hwnd: int, control: auto.Control, action: str) -> None:
    rect = control.BoundingRectangle
    if rect.width() <= 0 or rect.height() <= 0:
        raise WinMcpError("The element is not visible on screen, so it cannot be clicked.")
    _require_foreground(hwnd, "the click")
    x, y = rect.xcenter(), rect.ycenter()
    hit = user32.WindowFromPoint(wintypes.POINT(x, y))
    if not hit or user32.GetAncestor(hit, GA_ROOT) != hwnd:
        raise WinMcpError("Another window covers the element; the click was NOT sent.")
    if action == "double_click":
        auto.Click(x, y, 0.05)
        auto.Click(x, y)
    elif action == "right_click":
        auto.RightClick(x, y)
    else:
        auto.Click(x, y)


def click(hwnd: int, ref: str, action: str = "auto") -> str:
    _, info, control = element(hwnd, ref)
    label = _label(info)
    if action == "auto":
        if (p := _pattern(control, auto.PatternId.InvokePattern)) is not None:
            p.Invoke()
            return f"Invoked {label}."
        if (p := _pattern(control, auto.PatternId.TogglePattern)) is not None:
            p.Toggle()
            return f"Toggled {label}."
        if (p := _pattern(control, auto.PatternId.SelectionItemPattern)) is not None:
            p.Select()
            return f"Selected {label}."
        if (p := _pattern(control, auto.PatternId.ExpandCollapsePattern)) is not None:
            if p.ExpandCollapseState == 0:
                p.Expand()
                return f"Expanded {label}."
            p.Collapse()
            return f"Collapsed {label}."
        action = "click"
    if action not in ("click", "double_click", "right_click"):
        raise WinMcpError("action must be auto, click, double_click or right_click.")
    _real_click(hwnd, control, action)
    return f"{action.replace('_', ' ').capitalize()} on {label}."


def _same_text(a: str, b: str) -> bool:
    def norm(s: str) -> str:
        return s.replace("\r\n", "\n").replace("\r", "\n")

    return norm(a) == norm(b)


def _set_value(control: auto.Control, text: str) -> bool:
    """Set *text* through ValuePattern; ``False`` if unsupported or it did not stick."""
    value = _pattern(control, auto.PatternId.ValuePattern)
    if value is None:
        return False
    try:
        if value.IsReadOnly:
            return False
        value.SetValue(text)
        return _same_text(value.Value or "", text)
    except Exception:  # noqa: BLE001 - some controls expose ValuePattern but reject SetValue
        return False


def set_text(hwnd: int, ref: str, text: str, press_enter: bool = False) -> str:
    _, info, control = element(hwnd, ref)
    if _set_value(control, text):
        done = f"Set text of {_label(info)} ({len(text)} characters)"
        if not press_enter:
            # Focus the field so a following send_keys('{Enter}') reaches it
            # (a browser address bar ignores Enter elsewhere).
            with contextlib.suppress(Exception):
                control.SetFocus()
            return done + "."
        _require_foreground(hwnd, "Enter")
        control.SetFocus()
        auto.SendKeys("{Enter}", interval=0.02)
        return done + " and pressed Enter."
    # No (writable) ValuePattern, or the control ignored it: type instead.
    _require_foreground(hwnd, "the text")
    control.SetFocus()
    keys = "{Ctrl}a{Delete}" + escape_for_typing(text) + ("{Enter}" if press_enter else "")
    auto.SendKeys(keys, interval=0.005)
    return f"Typed {len(text)} characters into {_label(info)}" + (
        " and pressed Enter." if press_enter else "."
    )


def send_keys(hwnd: int, keys: str, ref: str | None = None) -> str:
    target = "the window"
    if ref:
        _, info, control = element(hwnd, ref)
        target = _label(info)
    _require_foreground(hwnd, "the keys")
    if ref:
        control.SetFocus()
    auto.SendKeys(keys, interval=0.02)
    return f"Sent keys to {target}."


_MAX_DOCUMENT = 500_000  # characters fetched from one document


def _document_text(hwnd: int, max_visits: int = 600) -> str | None:
    """Text of the window's main document (web page, Word document) in reading order.

    Browsers expose the page as a Document with a TextPattern; reading it gives
    the article instead of a list of control names led by the browser's own
    toolbar. ``None`` when there is no such document.
    """
    queue, visits, best = [_root(hwnd)], 0, ""
    while queue and visits < max_visits:
        control = queue.pop(0)
        visits += 1
        is_doc = False
        with contextlib.suppress(Exception):
            is_doc = control.ControlTypeName == "DocumentControl"
        if is_doc and (tp := _pattern(control, auto.PatternId.TextPattern)) is not None:
            with contextlib.suppress(Exception):
                text = clean_document_text(tp.DocumentRange.GetText(_MAX_DOCUMENT) or "")
                if len(text) > len(best):
                    best = text
            continue  # nested documents (iframes) are part of this text
        queue.extend(_children(control))
    return best or None


def read_text(hwnd: int, ref: str | None, max_chars: int, offset: int = 0) -> str:
    if ref:
        _, _, control = element(hwnd, ref)
        text_pat = _pattern(control, auto.PatternId.TextPattern)
        if text_pat is not None:
            text = clean_document_text(text_pat.DocumentRange.GetText(_MAX_DOCUMENT) or "")
        elif (value := _pattern(control, auto.PatternId.ValuePattern)) is not None:
            text = "" if control.IsPassword else value.Value
        else:
            text = control.Name
    elif (doc := _document_text(hwnd)) is not None:
        return f"[{_text(hwnd)}]\n" + page(doc, offset, max_chars)
    else:
        _, snap = render_tree(_root(hwnd), describe, _children, max_depth=40, max_nodes=1000)
        seen: list[str] = []
        for node, _ in snap.elements.values():
            for part in (node.name, node.value):
                if part and part not in seen:
                    seen.append(part)
        text = "\n".join(seen)
    return page(text, offset, max_chars) if text else "(empty)"


# ---------------------------------------------------------------------------
# Pointer (click_at / drag): real mouse input at positions inside an element
# ---------------------------------------------------------------------------


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("mi", _MOUSEINPUT)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
_MOVE, _ABSOLUTE, _VIRTUALDESK = 0x0001, 0x8000, 0x4000
_BUTTONS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}


def _mouse(flags: int, x: int = 0, y: int = 0) -> None:
    if flags & _MOVE:
        vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
        vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
        x = (x - vx) * 65535 // max(1, vw - 1)
        y = (y - vy) * 65535 // max(1, vh - 1)
        flags |= _ABSOLUTE | _VIRTUALDESK
    inp = _INPUT(0, _MOUSEINPUT(x, y, 0, flags, 0, 0))  # INPUT_MOUSE
    if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT)) != 1:
        raise WinMcpError(
            "Windows blocked the mouse input (is a higher-privileged window in front?)."
        )


def _visible_rect(control: auto.Control) -> tuple[int, int, int, int] | None:
    """The part of *control* its scroll viewers and containers actually show.

    A canvas larger than its view (Paint at 100 %, a long page) reports its full
    size; mapping fractions onto that would put points on the toolbars or the
    status bar of the window instead.
    """
    global _walker
    r = control.BoundingRectangle
    rect: tuple[int, int, int, int] | None = (r.left, r.top, r.right, r.bottom)
    if _walker is None:
        _walker = _uia_impl._AutomationClient.instance().IUIAutomation.ControlViewWalker
    with contextlib.suppress(Exception):  # at worst only the window clips
        elem = _walker.GetParentElement(control.Element)
        for _ in range(40):
            if not elem or rect is None:
                break
            p = auto.Control.CreateControlFromElement(elem).BoundingRectangle
            if p.width() > 0 and p.height() > 0:  # skip zero-size wrappers
                rect = intersect(rect, (p.left, p.top, p.right, p.bottom))
            elem = _walker.GetParentElement(elem)
    return rect


def _area(hwnd: int, ref: str | None) -> tuple[tuple[int, int, int, int], str]:
    """Screen rectangle (left, top, right, bottom) of the visible part of an element,
    or of the window's client area."""
    win = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(win))
    note = ""
    if ref:
        _, info, control = element(hwnd, ref)
        r = control.BoundingRectangle
        full = (r.left, r.top, r.right, r.bottom)
        rect, label = _visible_rect(control), _label(info)
        if rect is not None and rect != full:
            note = " (only its visible part; zoom out or scroll to reach the rest)"
    else:
        client = wintypes.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(client))
        origin = wintypes.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(origin))
        rect = (origin.x, origin.y, origin.x + client.right, origin.y + client.bottom)
        label = "the window"
    # Only the part inside the window can receive input.
    clipped = intersect(rect, (win.left, win.top, win.right, win.bottom)) if rect else None
    if clipped is None:
        raise WinMcpError(f"{label} is not visible inside the window (scrolled away?).")
    return clipped, label + note


def _size(rect: tuple[int, int, int, int]) -> str:
    return f"{rect[2] - rect[0]}x{rect[3] - rect[1]} px"


def _pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def covering_windows(hwnd: int, rect: tuple[int, int, int, int]) -> list[tuple[int, int, int, int]]:
    """Rectangles of other programs' windows lying over *rect* of window *hwnd*
    (sampled on a grid; the window's own popups do not count)."""
    x0, y0, x1, y1 = rect
    own = _pid(hwnd)
    found: dict[int, tuple[int, int, int, int]] = {}
    for fx in range(1, 10):
        for fy in range(1, 10):
            x, y = x0 + (x1 - x0) * fx // 10, y0 + (y1 - y0) * fy // 10
            hit = user32.WindowFromPoint(wintypes.POINT(x, y))
            root = user32.GetAncestor(hit, GA_ROOT) if hit else 0
            if not root or root == hwnd or root in found or _pid(root) == own:
                continue
            r = wintypes.RECT()
            user32.GetWindowRect(root, ctypes.byref(r))
            found[root] = (r.left, r.top, r.right, r.bottom)
    return list(found.values())


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def move_beside(hwnd: int, blockers: list[tuple[int, int, int, int]]) -> bool:
    """Restore window *hwnd* and place it in the largest free part of its monitor's
    work area beside *blockers* (e.g. an always-on-top chat window). False if there
    is no room of at least 640 x 480 px."""
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    mon = user32.MonitorFromWindow(wintypes.HWND(hwnd), 2)  # MONITOR_DEFAULTTONEAREST
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    if not mon or not user32.GetMonitorInfoW(mon, ctypes.byref(info)):
        return False
    w = info.rcWork
    best = free_area((w.left, w.top, w.right, w.bottom), blockers)
    if best is None:
        return False
    user32.ShowWindow(hwnd, SW_RESTORE)
    time.sleep(0.3)
    user32.SetWindowPos(
        wintypes.HWND(hwnd), None, best[0], best[1], best[2] - best[0], best[3] - best[1], 0x0004
    )  # SWP_NOZORDER
    time.sleep(0.6)
    return True


def _check_hits(hwnd: int, path: list[tuple[int, int]]) -> None:
    def covered() -> bool:
        for x, y in path:
            hit = user32.WindowFromPoint(wintypes.POINT(x, y))
            if not hit or user32.GetAncestor(hit, GA_ROOT) != hwnd:
                return True
        return False

    # A menu or tooltip that is just closing covers the spot for a moment. A
    # tooltip stays as long as the mouse rests on its button (Paint: "Colour 1"),
    # so move the pointer off it - to the bottom middle of the window (status
    # bar), not onto the target, which the tooltip may cover itself. Moving
    # sends no click.
    for attempt in range(8):
        if not covered():
            return
        if attempt == 0:
            win = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(win))
            user32.SetCursorPos((win.left + win.right) // 2, max(win.top, win.bottom - 8))
        time.sleep(0.25)
    raise WinMcpError(
        "Another window covers that position; nothing was sent. "
        "Use focus_window or close the window in front."
    )


def _button(name: str) -> tuple[int, int]:
    try:
        return _BUTTONS[name]
    except KeyError:
        raise WinMcpError("button must be left, right or middle.") from None


def click_pixels(hwnd: int, px: int, py: int, action: str = "click") -> None:
    """Real mouse click at screen position (px, py) inside window *hwnd*."""
    _require_foreground(hwnd, "the click")
    _check_hits(hwnd, [(px, py)])
    down, up = _button("right" if action == "right_click" else "left")
    _mouse(_MOVE, px, py)
    time.sleep(0.03)
    for _ in range(2 if action == "double_click" else 1):
        _mouse(down)
        _mouse(up)
        time.sleep(0.03)
    time.sleep(0.1)


def click_at(hwnd: int, x: float, y: float, ref: str | None, action: str = "click") -> str:
    if action not in ("click", "double_click", "right_click"):
        raise WinMcpError("action must be click, double_click or right_click.")
    rect, label = _area(hwnd, ref)
    (px, py) = to_pixels(rect, parse_points([[x, y]]))[0]
    click_pixels(hwnd, px, py, action)
    return f"{action.replace('_', ' ').capitalize()} at [{x:g}, {y:g}] of {label} ({_size(rect)})."


def drag(hwnd: int, points, ref: str | None, button: str = "left") -> str:
    rect, label = _area(hwnd, ref)
    fractions = parse_points(points)
    if len(fractions) < 2:
        raise WinMcpError("drag needs at least two points; use click_at for a single position.")
    drag_pixels(hwnd, interpolate(to_pixels(rect, fractions)), button)
    (x0, y0), (x1, y1) = fractions[0], fractions[-1]
    return (
        f"Dragged ({button} button) from [{x0:g}, {y0:g}] to [{x1:g}, {y1:g}] "
        f"through {len(fractions)} point(s) on {label} ({_size(rect)})."
    )


def drag_pixels(hwnd: int, steps: list[tuple[int, int]], button: str = "left") -> None:
    """Press *button* at the first screen position, move through the others, release."""
    down, up = _button(button)
    _require_foreground(hwnd, "the drag")
    _check_hits(hwnd, steps)
    _mouse(_MOVE, *steps[0])
    time.sleep(0.05)
    _mouse(down)
    time.sleep(0.05)
    try:
        for px, py in steps[1:]:
            _mouse(_MOVE, px, py)
            time.sleep(0.003)
        time.sleep(0.05)
    finally:
        _mouse(up)
    time.sleep(0.1)


# ---------------------------------------------------------------------------
# Screenshots
# ---------------------------------------------------------------------------


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


def screenshot(
    hwnd: int | None, max_width: int, crop: tuple[int, int, int, int] | None = None
) -> tuple[bytes, int, int]:
    """PNG of a window (PrintWindow, works when covered) or of the primary screen;
    *crop* = screen rectangle inside it (an element)."""
    ow, oh, bgra = capture(hwnd, max_width, crop)
    return encode_png(ow, oh, bgra), ow, oh


def element_rect(hwnd: int, ref: str) -> tuple[tuple[int, int, int, int], str]:
    """Visible screen rectangle of an element, for screenshots and colour maps."""
    return _area(hwnd, ref)


def capture(
    hwnd: int | None, max_width: int, crop: tuple[int, int, int, int] | None = None
) -> tuple[int, int, bytes]:
    """Top-down BGRA pixels ``(width, height, bytes)`` of a window or the screen."""
    if hwnd is not None:
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w, h = rect.right - rect.left, rect.bottom - rect.top
        origin = (rect.left, rect.top)
    else:
        w, h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        origin = (0, 0)
    if w <= 0 or h <= 0:
        raise WinMcpError("The window has no visible area (is it minimized?).")
    cx, cy, cw, ch = 0, 0, w, h
    if crop is not None:
        part = intersect(
            (crop[0] - origin[0], crop[1] - origin[1], crop[2] - origin[0], crop[3] - origin[1]),
            (0, 0, w, h),
        )
        if part is None:
            raise WinMcpError("The element is outside the window.")
        cx, cy, cw, ch = part[0], part[1], part[2] - part[0], part[3] - part[1]
    scale = min(1.0, max_width / cw) if max_width > 0 else 1.0
    ow, oh = max(1, int(cw * scale)), max(1, int(ch * scale))

    screen = user32.GetDC(None)
    src, dst = gdi32.CreateCompatibleDC(screen), gdi32.CreateCompatibleDC(screen)
    src_bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
    dst_bmp = gdi32.CreateCompatibleBitmap(screen, ow, oh)
    old_src, old_dst = gdi32.SelectObject(src, src_bmp), gdi32.SelectObject(dst, dst_bmp)
    try:
        if hwnd is not None:
            user32.PrintWindow(hwnd, src, 2)  # PW_RENDERFULLCONTENT
        else:
            gdi32.BitBlt(src, 0, 0, w, h, screen, 0, 0, 0x00CC0020)  # SRCCOPY
        gdi32.SetStretchBltMode(dst, 4)  # HALFTONE
        gdi32.StretchBlt(dst, 0, 0, ow, oh, src, cx, cy, cw, ch, 0x00CC0020)
        header = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), ow, -oh, 1, 32, 0)
        buf = ctypes.create_string_buffer(ow * oh * 4)
        gdi32.SelectObject(dst, old_dst)
        if not gdi32.GetDIBits(dst, dst_bmp, 0, oh, buf, ctypes.byref(header), 0):
            raise WinMcpError("Capturing the screenshot failed.")
        return ow, oh, buf.raw
    finally:
        gdi32.SelectObject(src, old_src)
        for obj in (src_bmp, dst_bmp):
            gdi32.DeleteObject(obj)
        gdi32.DeleteDC(src)
        gdi32.DeleteDC(dst)
        user32.ReleaseDC(None, screen)
