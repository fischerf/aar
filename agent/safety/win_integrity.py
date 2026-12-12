"""Windows integrity labels for the ``windows`` sandbox workspace.

The ``windows`` sandbox runs commands at Low integrity. Low-integrity processes
can only write to folders carrying a Low mandatory label, so the workspace is
stamped with ``icacls <dir> /setintegritylevel (OI)(CI)Low``. Windows hands
that label down to everything below the folder. Stamped on the user's home
folder (the default working directory of many launchers), every file in the
profile became writable for *any* Low-integrity process and installers broke.

So the stamp is only ever applied to a folder aar may safely change:

* never a system or personal folder (drive roots, Windows, Program Files,
  ProgramData, the profile and its known folders, AppData, Temp, OneDrive), nor
  any parent of one — compared after resolving junctions, links, ``subst``
  drives and 8.3 short names, so another name for such a folder does not pass;
* never an existing folder with files inside Windows, Program Files,
  ProgramData or AppData (below ``%TEMP%`` is fine);
* a folder that does not exist yet or is empty (aar creates it), a folder aar
  stamped before (recorded in ``~/.aar/windows_sandbox_folders.json``), or, if
  the user opted in with ``allow_existing_workspace``, an existing folder;
* a folder that already carries its own Low label (the workspace of an older
  aar) is used as it is — nothing changes — and recorded.

The record lives in ``~/.aar`` on purpose: that folder stays at Medium
integrity, so sandboxed commands cannot add entries to it.

:func:`repair_labels` removes a Low label from a folder that should not carry
one (``aar sandbox repair``).
"""

from __future__ import annotations

import json
import logging
import ntpath
import os
import subprocess
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

logger = logging.getLogger(__name__)

RECORD_NAME = "windows_sandbox_folders.json"

# Known folders below the profile (and below OneDrive, which can redirect them).
_PROFILE_FOLDERS = (
    "Desktop",
    "Documents",
    "Downloads",
    "Pictures",
    "Music",
    "Videos",
    "Favorites",
    "Contacts",
    "Links",
    "Saved Games",
    "Searches",
    "3D Objects",
    "AppData",
    "OneDrive",
)
_ONEDRIVE_FOLDERS = ("Desktop", "Documents", "Pictures")

# Environment variables naming system or personal folders.
_ENV_FOLDERS = (
    "SystemRoot",
    "windir",
    "ProgramFiles",
    "ProgramFiles(x86)",
    "ProgramW6432",
    "ProgramData",
    "ALLUSERSPROFILE",
    "PUBLIC",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "TEMP",
    "TMP",
    "OneDrive",
    "OneDriveConsumer",
    "OneDriveCommercial",
)

# FOLDERID_* of known folders that can be redirected away from the profile.
_KNOWN_FOLDER_IDS = (
    "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",  # Desktop
    "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",  # Documents
    "{374DE290-123F-4565-9164-39C4925E467B}",  # Downloads
    "{33E28130-4E1E-4676-835A-98395C3BC3BB}",  # Pictures
    "{4BD8D571-6D19-48D3-BE97-422220080E43}",  # Music
    "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",  # Videos
)


def _norm(path: str) -> str:
    """Case-folded absolute Windows form without a trailing separator (except a root)."""
    p = ntpath.normcase(ntpath.normpath(path))
    drive, rest = ntpath.splitdrive(p)
    if rest in ("", "\\"):
        return drive + "\\"
    return p.rstrip("\\")


def _is_root(norm: str) -> bool:
    drive, rest = ntpath.splitdrive(norm)
    return rest in ("", "\\")


def protected_folders(env: Mapping[str, str] | None = None, known: Iterable[str] = ()) -> list[str]:
    """System and personal folders that must never get a Low label."""
    env = os.environ if env is None else env
    lower = {k.lower(): v for k, v in env.items()}
    found: list[str] = []

    def add(p: str | None) -> None:
        if p and p.strip():
            found.append(p.strip())

    for name in _ENV_FOLDERS:
        add(lower.get(name.lower()))
    home_drive, home_path = lower.get("homedrive"), lower.get("homepath")
    if home_drive and home_path:
        add(home_drive + home_path)
    profile = lower.get("userprofile")
    if profile:
        for sub in _PROFILE_FOLDERS:
            add(ntpath.join(profile, sub))
    for od in ("onedrive", "onedriveconsumer", "onedrivecommercial"):
        if lower.get(od):
            for sub in _ONEDRIVE_FOLDERS:
                add(ntpath.join(lower[od], sub))
    for p in known:
        add(p)
    out: list[str] = []
    for p in found:
        n = _norm(p)
        if n not in out:
            out.append(n)
    return out


def protected_hit(path: str, protected: Iterable[str]) -> str | None:
    """Why *path* must not be stamped, or ``None``.

    A folder is protected if it is a drive/share root, a protected folder, or a
    parent of one (stamping ``C:\\Users`` would reach every profile).
    """
    p = _norm(path)
    if _is_root(p):  # C:\ and \\server\share
        return "a drive root"
    for q in protected:
        qn = _norm(q)
        if p == qn:
            return "a system or personal folder"
        if qn.startswith(p + "\\"):
            return f"a parent of the system or personal folder {q}"
    return None


# Folders whose existing sub-folders hold programs and program data.
_SYSTEM_ENV = (
    "SystemRoot",
    "windir",
    "ProgramFiles",
    "ProgramFiles(x86)",
    "ProgramW6432",
    "ProgramData",
    "ALLUSERSPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
)
_TEMP_ENV = ("TEMP", "TMP")


def _env_folders(names: Iterable[str], env: Mapping[str, str] | None) -> list[str]:
    env = os.environ if env is None else env
    lower = {k.lower(): v for k, v in env.items()}
    out: list[str] = []
    for name in names:
        value = (lower.get(name.lower()) or "").strip()
        if value and _norm(value) not in out:
            out.append(_norm(value))
    return out


def system_folders(env: Mapping[str, str] | None = None) -> list[str]:
    """Windows, Program Files, ProgramData and AppData (see :func:`inside_hit`)."""
    out = _env_folders(_SYSTEM_ENV, env)
    for profile in _env_folders(("USERPROFILE",), env):
        appdata = _norm(ntpath.join(profile, "AppData"))
        if appdata not in out:
            out.append(appdata)
    return out


def temp_folders(env: Mapping[str, str] | None = None) -> list[str]:
    return _env_folders(_TEMP_ENV, env)


def inside_hit(path: str, folders: Iterable[str]) -> str | None:
    """The folder of *folders* that *path* lies inside (not the folder itself), or None."""
    p = _norm(path)
    for q in folders:
        if p.startswith(_norm(q).rstrip("\\") + "\\"):
            return q
    return None


def resolve(path: str) -> str:
    """Absolute *path* with junctions, links, ``subst`` drives and 8.3 names resolved.

    The label is set on the folder a path leads to, so that is what has to be
    checked: ``C:\\Users\\JOHNDO~1`` or a junction to the profile is the profile.
    """
    path = os.path.abspath(path)
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return path


def _with_resolved(folders: Iterable[str]) -> list[str]:
    """*folders* plus their resolved forms (shares are not contacted)."""
    out: list[str] = []
    for f in folders:
        forms = [f] if f.startswith(("\\\\", "//")) else [f, resolve(f)]
        for form in forms:
            if form not in out:
                out.append(form)
    return out


# ---------------------------------------------------------------------------
# Record of folders aar stamped itself
# ---------------------------------------------------------------------------


def default_record_file() -> Path:
    return Path.home() / ".aar" / RECORD_NAME


def recorded_folders(record_file: Path | None = None) -> list[str]:
    f = record_file or default_record_file()
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    folders = data.get("folders") if isinstance(data, dict) else None
    return [str(x) for x in folders if isinstance(x, str)] if isinstance(folders, list) else []


def _record(path: str, record_file: Path | None = None) -> None:
    f = record_file or default_record_file()
    folders = recorded_folders(f)
    if any(_norm(x) == _norm(path) for x in folders):
        return
    folders.append(path)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({"folders": folders}, indent=2), encoding="utf-8")
    os.replace(tmp, f)


# ---------------------------------------------------------------------------
# Labels (Windows only)
# ---------------------------------------------------------------------------

_SE_FILE_OBJECT = 1
_LABEL_SECURITY_INFORMATION = 0x10


def _advapi():  # pragma: no cover - Windows only
    import ctypes
    import ctypes.wintypes as wt

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    pvoid = ctypes.c_void_p
    advapi.GetNamedSecurityInfoW.argtypes = [
        wt.LPCWSTR,
        ctypes.c_int,
        wt.DWORD,
        ctypes.POINTER(pvoid),
        ctypes.POINTER(pvoid),
        ctypes.POINTER(pvoid),
        ctypes.POINTER(pvoid),
        ctypes.POINTER(pvoid),
    ]
    advapi.GetNamedSecurityInfoW.restype = wt.DWORD
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        pvoid,
        wt.DWORD,
        wt.DWORD,
        ctypes.POINTER(wt.LPWSTR),
        ctypes.POINTER(wt.ULONG),
    ]
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wt.BOOL
    advapi.SetNamedSecurityInfoW.argtypes = [
        wt.LPWSTR,
        ctypes.c_int,
        wt.DWORD,
        pvoid,
        pvoid,
        pvoid,
        pvoid,
    ]
    advapi.SetNamedSecurityInfoW.restype = wt.DWORD
    advapi.InitializeAcl.argtypes = [pvoid, wt.DWORD, wt.DWORD]
    advapi.InitializeAcl.restype = wt.BOOL
    return advapi


def label_sddl(path: str) -> str | None:  # pragma: no cover - Windows only
    """The mandatory-label part of *path*'s security descriptor (``S:…``), or None."""
    if os.name != "nt":
        return None
    import ctypes
    import ctypes.wintypes as wt

    advapi = _advapi()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    sd = ctypes.c_void_p()
    sacl = ctypes.c_void_p()
    err = advapi.GetNamedSecurityInfoW(
        path,
        _SE_FILE_OBJECT,
        _LABEL_SECURITY_INFORMATION,
        None,
        None,
        None,
        ctypes.byref(sacl),
        ctypes.byref(sd),
    )
    if err:
        return None
    try:
        text = wt.LPWSTR()
        if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            sd, 1, _LABEL_SECURITY_INFORMATION, ctypes.byref(text), None
        ):
            return None
        try:
            return text.value or ""
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.LocalFree(sd)


def low_label(sddl: str | None) -> str | None:
    """``"explicit"`` / ``"inherited"`` if the SDDL carries a Low label, else None."""
    if not sddl:
        return None
    for ace in sddl.split("(")[1:]:
        fields = ace.rstrip(")").split(";")
        if len(fields) >= 6 and fields[0] == "ML" and fields[5].upper() == "LW":
            return "inherited" if "ID" in fields[1].upper() else "explicit"
    return None


def stamp_low(path: str) -> str | None:  # pragma: no cover - Windows only
    """Give *path* an inheritable Low label. Returns an error text or None."""
    try:
        r = subprocess.run(
            ["icacls", path, "/setintegritylevel", "(OI)(CI)Low"],
            check=False,
            capture_output=True,
        )
    except OSError as exc:
        return str(exc)
    if r.returncode != 0:
        out = (r.stdout or b"") + (r.stderr or b"")
        return out.decode("utf-8", errors="replace").strip() or f"icacls exit code {r.returncode}"
    return None


def remove_label(path: str) -> str | None:  # pragma: no cover - Windows only
    """Remove the explicit mandatory label of *path*. Returns an error text or None.

    Windows then recomputes the inherited labels of everything below it, so a
    Low label that spread from *path* disappears from the whole tree.
    """
    if os.name != "nt":
        return "only supported on Windows"
    import ctypes

    advapi = _advapi()
    acl = ctypes.create_string_buffer(64)
    if not advapi.InitializeAcl(acl, len(acl), 2):  # ACL_REVISION
        return f"InitializeAcl failed ({ctypes.get_last_error()})"
    err = advapi.SetNamedSecurityInfoW(
        path, _SE_FILE_OBJECT, _LABEL_SECURITY_INFORMATION, None, None, None, acl
    )
    if err:
        return ctypes.FormatError(err).strip() + f" ({err})"
    return None


def known_folder_paths() -> list[str]:  # pragma: no cover - Windows only
    """Real locations of redirectable known folders (Documents on D:, …)."""
    if os.name != "nt":
        return []
    import ctypes
    import uuid

    try:
        shell32 = ctypes.WinDLL("shell32")
        ole32 = ctypes.WinDLL("ole32")
    except OSError:
        return []
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    out: list[str] = []
    for fid in _KNOWN_FOLDER_IDS:
        guid = uuid.UUID(fid).bytes_le
        p = ctypes.c_wchar_p()
        if shell32.SHGetKnownFolderPath(guid, 0, None, ctypes.byref(p)) == 0 and p.value:
            out.append(p.value)
        if p:
            ole32.CoTaskMemFree(p)
    return out


# ---------------------------------------------------------------------------
# Preparing the workspace
# ---------------------------------------------------------------------------


def _refusal(path: str, reason: str, *, opt_in: bool = False) -> str:
    text = (
        f"Windows sandbox: not changing the permissions of {path} ({reason}). "
        "Commands run at Low integrity and can only write to a folder that is "
        "marked for it, and that mark spreads to everything inside the folder. "
        "Set safety.sandbox.windows.workspace to a new, empty folder (aar creates it), "
        'or use sandbox mode "local" or "wsl".'
    )
    if opt_in:
        text += (
            " To use this folder with the files in it, set "
            "safety.sandbox.windows.allow_existing_workspace to true."
        )
    return text


#: Shown when aar asks before marking a folder (``windows_sandbox_folder`` approval).
LABEL_EFFECT = (
    "Windows permission change: sandboxed commands may write to this folder and "
    "everything inside it (Low integrity label). It stays after aar exits; undo it "
    "with `aar sandbox repair <folder>`."
)


def plan_workspace(
    path: str,
    *,
    allow_existing: bool = False,
    protected: Iterable[str] | None = None,
    record_file: Path | None = None,
    current_label: Callable[[str], str | None] = lambda p: low_label(label_sddl(p)),
    system: Iterable[str] | None = None,
    temp: Iterable[str] | None = None,
) -> tuple[str, str | None]:
    """What :func:`prepare_workspace` would do, without changing anything.

    ``("ready", None)`` — aar's own folder, still marked;
    ``("adopt", None)`` — already carries its own Low label (older aar): only recorded;
    ``("label", None)`` — the folder would be created/marked;
    ``("refuse", message)`` — it must not be marked.
    """
    given = os.path.abspath(path)
    path = resolve(given)
    forms = [path] if _norm(given) == _norm(path) else [path, given]
    if protected is None:
        protected = protected_folders(known=known_folder_paths())
    protected = _with_resolved(protected)
    for form in forms:
        hit = protected_hit(form, protected)
        if hit:
            return "refuse", _refusal(form, f"it is {hit}")
    names = {_norm(form) for form in forms}
    recorded = any(_norm(x) in names for x in recorded_folders(record_file))
    if not os.path.exists(path):
        return "label", None
    if not os.path.isdir(path):
        return "refuse", _refusal(path, "it is not a folder")
    if recorded:
        # Ours and still marked: do not touch the tree again.
        return ("ready", None) if current_label(path) == "explicit" else ("label", None)
    has_files = bool(os.listdir(path))
    if has_files:
        # Programs and their data: never, whatever the user allowed.
        system = _with_resolved(system_folders() if system is None else system)
        temp = _with_resolved(temp_folders() if temp is None else temp)
        hit = inside_hit(path, system)
        if hit and not inside_hit(path, temp):
            return "refuse", _refusal(
                path, f"it is an existing folder inside the system folder {hit}"
            )
    if current_label(path) == "explicit":
        return "adopt", None  # marked before (older aar): nothing to change
    if has_files and not allow_existing:
        return "refuse", _refusal(
            path, "it already contains files and was not created by aar", opt_in=True
        )
    return "label", None


def prepare_workspace(
    path: str,
    *,
    allow_existing: bool = False,
    protected: Iterable[str] | None = None,
    record_file: Path | None = None,
    stamp: Callable[[str], str | None] = stamp_low,
    current_label: Callable[[str], str | None] = lambda p: low_label(label_sddl(p)),
    system: Iterable[str] | None = None,
    temp: Iterable[str] | None = None,
) -> str | None:
    """Make *path* writable for Low-integrity commands if that is safe.

    Returns ``None`` when the workspace is ready, otherwise a message for the
    model/user explaining why commands do not run.
    """
    path = resolve(path)
    action, message = plan_workspace(
        path,
        allow_existing=allow_existing,
        protected=protected,
        record_file=record_file,
        current_label=current_label,
        system=system,
        temp=temp,
    )
    if action == "refuse":
        return message
    if action == "ready":
        return None
    if action == "adopt":
        try:
            _record(path, record_file)
        except OSError as exc:
            logger.warning("Windows sandbox: could not record %s: %s", path, exc)
        logger.info("Windows sandbox: %s is already marked for Low integrity", path)
        return None
    if not os.path.exists(path):
        try:
            os.makedirs(path)
        except OSError as exc:
            return _refusal(path, f"it could not be created: {exc}")

    err = stamp(path)
    if err:
        return f"Windows sandbox: could not mark {path} for Low integrity: {err}"
    try:
        _record(path, record_file)
    except OSError as exc:
        logger.warning("Windows sandbox: could not record %s: %s", path, exc)
    logger.info("Windows sandbox: %s is writable for Low-integrity commands", path)
    return None


def repair_targets(env: Mapping[str, str] | None = None, known: Iterable[str] = ()) -> list[str]:
    """Folders ``aar sandbox repair`` checks by default, parents first.

    The protected folders plus the folder holding all profiles and the system
    drive root — places an older aar may have marked as a workspace.
    """
    env = os.environ if env is None else env
    lower = {k.lower(): v for k, v in env.items()}
    targets = protected_folders(env, known)
    profile = lower.get("userprofile")
    if profile:
        targets.append(_norm(ntpath.dirname(_norm(profile))))
    if lower.get("systemdrive"):
        targets.append(_norm(lower["systemdrive"] + "\\"))
    out: list[str] = []
    for t in targets:
        if t not in out:
            out.append(t)
    return sorted(out, key=lambda p: (p.count("\\"), p))


def repair_labels(
    paths: Iterable[str],
    *,
    read: Callable[[str], str | None] = lambda p: low_label(label_sddl(p)),
    remove: Callable[[str], str | None] = remove_label,
) -> list[tuple[str, str]]:
    """Remove explicit Low labels from *paths*. Returns ``(path, outcome)`` rows.

    Outcomes: ``removed``, ``ok`` (no Low label), ``inherited`` (the label comes
    from a parent folder), ``missing``, or ``error: …``.
    """
    rows: list[tuple[str, str]] = []
    seen: set[str] = set()
    for p in paths:
        n = _norm(p)
        if n in seen:
            continue
        seen.add(n)
        if not os.path.exists(p):
            rows.append((p, "missing"))
            continue
        state = read(p)
        if state is None:
            rows.append((p, "ok"))
        elif state == "inherited":
            rows.append((p, "inherited"))
        else:
            err = remove(p)
            rows.append((p, f"error: {err}" if err else "removed"))
    return rows
